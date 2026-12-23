"""Temporary, opt-in ADB status checks for a fixed list of registered devices."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import threading
import time

from .install_core import (
    Installation,
    _Failure,
    _Stopped,
    _adb_message,
    _auth,
    _summary,
    _transport,
)
from .operations import _ops_targets


def _probe(service, ip):
    serial = ip + ":5555"
    for args in (["connect", serial], ["-s", serial, "get-state"]):
        service.check()
        try:
            rc, output = service.command(args, 6)
        except (OSError, _Failure) as exc:
            return "error", None, "本机 ADB 调用失败 " + _summary(str(exc))
        text = _adb_message(output)
        try:
            _auth(text)
        except _Failure as exc:
            return "unauthorized", None, str(exc)
        if (
            not rc
            and args[0] == "connect"
            and text.lower()
            in ("connected to " + serial, "already connected to " + serial)
        ):
            continue
        if not rc and args[0] == "-s" and text == "device":
            return "online", True, "ADB 在线"
        detail = _summary(text) or f"退出码 {rc}"
        if _transport(text) and "daemon" not in text.lower():
            return "offline", False, "ADB 未连接 " + detail
        return "error", None, "无法确认 ADB 状态 " + detail


class Monitor:
    """Pause and stop drain all owned ADB clients before returning to the caller."""

    def __init__(self, send):
        self._send = send
        self._lock = threading.RLock()
        self._ips = []
        self._interval = 60
        self._generation = 0
        self._adb = ""
        self._thread = None
        self._cancel = threading.Event()

    def snapshot(self):
        with self._lock:
            return dict(
                active=bool(self._ips),
                paused=bool(self._ips) and self._thread is None,
                ips=list(self._ips),
                interval=self._interval,
                generation=self._generation,
            )

    def start(self, ips, adb, interval=60):
        if type(interval) is not int or interval not in (30, 60, 120):
            raise ValueError("自动刷新间隔应为 30、60 或 120 秒。")
        if not isinstance(ips, (list, tuple)):
            raise ValueError("请勾选需要自动刷新的设备。")
        targets = _ops_targets(ips)
        path = Path(adb) if isinstance(adb, (str, Path)) else None
        if (
            path is None
            or not path.is_absolute()
            or str(path).startswith("\\\\")
            or path.name.lower() != "adb.exe"
            or not path.is_file()
        ):
            raise ValueError("请先在系统设置中选择本机 adb.exe。")
        with self._lock:
            if self._ips:
                raise ValueError("请先停止自动刷新，再更换设备或刷新间隔。")
            self._generation += 1
            self._ips, self._adb, self._interval = targets, str(path), interval
            return self.resume()

    def resume(self):
        with self._lock:
            if self._ips and self._thread is None:
                self._cancel = threading.Event()
                self._thread = threading.Thread(target=self._run, daemon=True)
                try:
                    self._thread.start()
                except (OSError, RuntimeError):
                    self._thread = None
                    self._ips = []
                    raise
            return self.snapshot()

    def pause(self):
        with self._lock:
            if self._thread is not None:
                self._cancel.set()
                self._thread.join()
                self._thread = None
            return self.snapshot()

    def stop(self):
        with self._lock:
            if self._ips:
                self.pause()
                self._ips = []
                self._generation += 1
            return self.snapshot()

    def _readings(self, client):
        with ThreadPoolExecutor(max_workers=3) as pool:
            try:
                tasks = {pool.submit(_probe, client, ip): ip for ip in self._ips}
            except (RuntimeError, OSError) as exc:
                # A partial launch must not leave a dead monitor marked active.
                pool.shutdown(wait=True, cancel_futures=True)
                for ip in self._ips:
                    yield ip, "error", None, "本轮刷新无法启动 " + _summary(str(exc))
                return
            for done in as_completed(tasks):
                if self._cancel.is_set():
                    return
                try:
                    status, online, message = done.result()
                except _Stopped:
                    return
                except Exception as exc:
                    status, online = "error", None
                    message = f"刷新失败 {type(exc).__name__} " + _summary(str(exc))
                yield tasks[done], status, online, message

    def _run(self):
        # Only the controller takes _lock. The callback writes directly to the UI.
        client = Installation(self._adb, lambda *_: None, self._cancel)
        client.check_only = True
        while not self._cancel.is_set():
            for ip, status, online, message in self._readings(client):
                if self._cancel.is_set():
                    return
                try:
                    self._send(
                        dict(
                            event="monitor",
                            generation=self._generation,
                            ip=ip,
                            online=online,
                            status=status,
                            message=message,
                            seen=time.time(),
                        )
                    )
                except OSError:
                    self._cancel.set()
                    return
            if self._cancel.wait(self._interval):
                return
