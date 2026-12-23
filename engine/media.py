"""One scrcpy window per selected terminal. No shared-server shutdown."""

import ctypes
from dataclasses import dataclass, field
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import threading
import time
import uuid

from .install_core import Installation, _Failure, _Stopped
from .operations import _ops_targets


_PROFILES = {"low": (1024, "3M", 24), "standard": (1600, "6M", 30), "high": (1920, "10M", 60)}


def _close_window(pid):
    """Let the owned SDL window close normally, so scrcpy finalizes its MP4."""
    if os.name != "nt":
        return
    from ctypes import wintypes as w

    user = ctypes.WinDLL("user32", use_last_error=True)
    enum_proc = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.EnumWindows.argtypes = (enum_proc, w.LPARAM)
    user.GetWindowThreadProcessId.argtypes = (w.HWND, ctypes.POINTER(w.DWORD))
    user.PostMessageW.argtypes = (w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    user.IsWindowVisible.argtypes = (w.HWND,)

    @enum_proc
    def visit(hwnd, _):
        owner = w.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(hwnd):
            user.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        return True

    user.EnumWindows(visit, 0)


def _complete(path):
    """Validate top-level MP4 box bounds. Playback still requires a decoder."""
    tags = set()
    with path.open("rb") as stream:
        end = os.fstat(stream.fileno()).st_size
        offset = 0
        while offset < end:
            stream.seek(offset)
            raw = stream.read(8)
            if len(raw) != 8:
                return False
            size, tag = struct.unpack(">I4s", raw)
            head = 8
            if size == 1:
                head = 16
                raw = stream.read(8)
                if len(raw) != 8:
                    return False
                size = int.from_bytes(raw, "big")
            elif size == 0:
                size = end - offset
            if size < head or offset + size > end:
                return False
            if size > head + 4:
                tags.add(tag)
            offset += size
    return {b"ftyp", b"moov", b"mdat"} <= tags


@dataclass
class _Session:
    ip: str
    mode: str
    status: str = "starting"
    cancel: threading.Event = field(default_factory=threading.Event)


class Sessions:
    def __init__(self, notify):
        self._notify = notify
        self._lock = threading.RLock()
        self._live = {}

    def snapshot(self):
        with self._lock:
            return {ip: dict(mode=s.mode, status=s.status) for ip, s in self._live.items()}

    def _publish(self, session, status, message):
        # A closed desktop pipe must not unwind the worker while scrcpy is alive.
        try:
            self._notify(session.ip, session.mode, status, message)
        except OSError:
            session.cancel.set()
            session.status = "stopping"

    def start(self, ip, mode, options):
        ip = _ops_targets([ip])[0]
        if mode not in ("mirror", "record") or options.get("quality", "standard") not in _PROFILES:
            raise ValueError("请选择有效的投屏模式和画质。")
        for name in ("adb", "scrcpy"):
            path = Path(options.get(name, ""))
            if not path.is_absolute() or path.name.lower() != name + ".exe" or not path.is_file():
                raise ValueError(f"请在设置中选择 {name}.exe。")
        if not path.with_name("scrcpy-server").is_file():
            raise ValueError("scrcpy 目录缺少 scrcpy-server。请使用完整的 Windows 发行包。")
        if mode == "record" and not Path(options.get("output", "")).is_absolute():
            raise ValueError("请设置录屏输出目录。")
        session = _Session(ip, mode)
        thread = threading.Thread(target=self._work, args=(session, dict(options)), daemon=True)
        with self._lock:
            if ip in self._live:
                raise ValueError(f"{ip} 已在投屏或录屏，请先停止当前会话。")
            self._live[ip] = session
            try:
                thread.start()
            except (OSError, RuntimeError):
                self._live.pop(ip)
                raise

    def stop(self, ip):
        with self._lock:
            session = self._live.get(ip)
            if not session or session.cancel.is_set():
                return
            session.status = "stopping"
            session.cancel.set()
            self._publish(session, "stopping", "正在结束窗口，请等待文件收尾。")

    def stop_all(self):
        for ip in self.snapshot():
            self.stop(ip)

    def _work(self, session, options):
        ip, mode = session.ip, session.mode
        status = "error"
        message = "投屏未完成。"
        part = None
        try:
            service = Installation(
                options["adb"], lambda *_: None, session.cancel, interval=3, ready_timeout=18
            )
            service.check_only = True
            for delay in service.wait_ready(ip):
                session.cancel.wait(delay)
                service.check()
            service.check()
            if mode == "record":
                folder = Path(options["output"]) / time.strftime("%Y-%m-%d") / "录屏"
                folder.mkdir(parents=True, exist_ok=True)
                candidate = (
                    folder / f"{ip}_{time.strftime('%H%M%S')}_{uuid.uuid4().hex[:10]}.part.mp4"
                )
                candidate.touch(exist_ok=False)
                part = candidate
            service.check()
            code, tail = self._launch(session, options, part)
            if code:
                reason = "设备连接断开" if code == 2 else f"scrcpy 退出码 {code}"
                message = reason + "。" + tail
                if part and part.stat().st_size:
                    message += f" 临时录屏保留在 {part}"
            elif part:
                if not _complete(part):
                    message = f"录屏文件未通过完整性检查。{part}"
                else:
                    final = part.with_name(part.name.removesuffix(".part.mp4") + ".mp4")
                    if final.exists():
                        raise FileExistsError(f"目标文件已存在，未覆盖。录屏保留在 {part}")
                    part.rename(final)
                    status, message = "ended", f"已保存无声录屏 {final}"
            else:
                status, message = "ended", "投屏已关闭。"
        except _Stopped:
            status, message = "ended", "已取消连接。"
        except (_Failure, OSError, ValueError) as exc:
            message = str(exc)
        finally:
            try:
                if part and part.exists() and not part.stat().st_size:
                    part.unlink()
            except OSError as exc:
                message += f" 清理空文件失败 {exc}"
            with self._lock:
                self._live.pop(ip, None)
                self._publish(session, status, message)

    def _launch(self, session, options, part):
        app = Path(options["scrcpy"])
        cwd = app.parent
        adb = Path(options["adb"])
        # scrcpy 2 on Windows can misread non-ASCII environment values.
        # Keep both tool paths relative to the private process directory when possible.
        if adb.parent == cwd:
            adb_env = r".\adb.exe"
        elif adb.drive == cwd.drive:
            adb_env = os.path.relpath(adb, cwd)
        else:
            adb_env = str(adb)
        env = dict(os.environ, ADB=adb_env, SCRCPY_SERVER_PATH=r".\scrcpy-server")
        size, rate, fps = _PROFILES[options.get("quality", "standard")]
        args = [
            str(app),
            "-s",
            session.ip + ":5555",
            "--no-audio",
            "--no-power-on",
            f"--window-title=DroidQuay | {session.ip} | {session.mode}",
            f"--max-size={size}",
            f"--video-bit-rate={rate}",
            f"--max-fps={fps}",
        ]
        if options.get("control") is not True:
            args.append("--no-control")
        if part:
            args.append(f"--record={part}")
        with tempfile.TemporaryFile() as log:
            with self._lock:
                if session.cancel.is_set():
                    raise _Stopped()
                proc = subprocess.Popen(
                    args,
                    cwd=cwd,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                session.status = "running"
                self._publish(session, "running", "已启动 scrcpy，请在画面窗口确认。")
            next_close = 0
            attempts = 0
            while True:
                try:
                    code = proc.wait(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    if session.cancel.is_set() and time.monotonic() >= next_close:
                        _close_window(proc.pid)
                        next_close = time.monotonic() + 1
                        attempts += 1
                        if attempts == 6:
                            self._publish(
                                session, "stopping", "窗口仍未响应，请手动关闭对应画面以完成录屏。"
                            )
            log.seek(max(0, log.tell() - 1024))
            tail = " ".join(log.read().decode("utf-8", "replace").split())[-480:]
            return code, tail
