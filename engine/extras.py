"""Explicit third-party app actions and transfers inside shared storage."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import time
import uuid

from .install_core import Installation, _Failure, _Stopped, _adb_message, _summary
from .operations import _ops_targets


_PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
_NO_VERSION_FLAG = re.compile(
    r"(?:Error:\s*)?(?:unknown|unsupported|unrecognized) option:?\s+--show-versioncode", re.I
)
_NAME = re.compile(r"[\w .()（）【】+，、,-]{1,220}")
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])(?:\..*)?", re.I)


def _component(name):
    if (
        not _NAME.fullmatch(name)
        or name.startswith((".", " "))
        or name.endswith((".", " "))
        or _RESERVED.fullmatch(name)
    ):
        raise ValueError("只支持常规文件名，请排除隐藏文件、保留名和特殊字符。")


def _shared(path):
    """Refuse traversal, hidden paths and Android app storage before contacting ADB."""
    if path == "/sdcard":
        return "/sdcard/"
    if not isinstance(path, str) or not path.startswith("/sdcard/") or len(path) > 2048:
        raise ValueError("仅支持 /sdcard/ 下的共享目录。")
    components = path.removesuffix("/").split("/")[2:]
    for name in components:
        _component(name)
    if components and components[0].casefold() == "android":
        raise ValueError("不支持访问 Android 应用数据目录。")
    return "/sdcard/" + "/".join(components)


def _guard(path):
    """Check each component without rejecting Android's own /sdcard alias."""
    conditions = ["test -d /sdcard/"]
    current = "/sdcard"
    for part in path.rstrip("/").split("/")[2:]:
        current += "/" + part
        conditions.append("test ! -L " + shlex.quote(current))
    return " && ".join(conditions)


def _stream(service, ip, command, *, source=None, destination=None):
    """Stream bytes through a non-PTY ADB channel. Never buffer the file in RAM."""
    service.check()
    args = [service.adb_path, "-s", ip + ":5555", "shell", "-T", command]
    deadline = time.monotonic() + 600
    with (
        tempfile.TemporaryFile() as err,
        subprocess.Popen(
            args,
            stdin=source or subprocess.DEVNULL,
            stdout=destination or subprocess.DEVNULL,
            stderr=err,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as child,
    ):
        while child.poll() is None:
            if service.cancel.wait(0.15) or time.monotonic() >= deadline:
                if child.poll() is None:
                    child.kill()
                child.wait()
                service.check()
                raise _Failure("文件传输超时。")
        if child.returncode:
            err.seek(0)
            reason = _summary(err.read(2048).decode("utf-8", "replace"))
            raise _Failure("传输失败，目标可能已存在或无权限。" + reason)


def _operation(service, ip, action, options):
    def shell(*args, timeout=18):
        rc, output = service.command(["-s", ip + ":5555", "shell", *args], timeout)
        output = _adb_message(output) if "\0" not in output else output
        if action == "apps":
            service.check()
            # Some Android releases print the unsupported option with exit code 0.
            # Retry just this read, retaining both the user and third-party filters.
            if "--show-versioncode" in args and _NO_VERSION_FLAG.fullmatch(output):
                return shell("pm", "list", "packages", "-3", "--user", "current")
        if rc or re.search(r"(?im)^(?:error|exception|securityexception)\b", output):
            if action == "apps":
                # Diagnostics are persisted in history, but the inventory is session-only.
                output = "\n".join(s for s in output.splitlines() if not s.startswith("package:"))
            raise _Failure(_summary(output) or f"设备命令返回 {rc}，请检查路径和设备权限。")
        return output

    if action in ("apps", "launch", "stopApp"):
        text = shell("pm", "list", "packages", "-3", "--show-versioncode", "--user", "current")
        packages = {}
        for row in text.splitlines():
            result = re.fullmatch(r"package:([^\s]+)(?:\s+versionCode:(\d+))?", row)
            if not result or not _PACKAGE.fullmatch(result[1]):
                raise _Failure("无法识别第三方应用列表，请确认系统支持版本码查询。")
            name, code = result[1], result[2] or ""
            if action == "apps" and name in packages and packages[name] != code:
                raise _Failure("同一包名的版本码不一致，请重新读取第三方应用列表。")
            packages[name] = code
        if action == "apps":
            apps = [dict(name=name, version=packages[name]) for name in sorted(packages)]
            unknown = sum(not code for code in packages.values())
            note = f"，其中 {unknown} 个版本码未知" if unknown else ""
            return f"读取到 {len(apps)} 个第三方应用{note}。", {"apps": apps}
        name = options["package"]
        if name not in packages:
            raise _Failure("设备的第三方应用列表中没有此包名。")
        if action == "launch":
            info = shell(
                "am",
                "start",
                "--user",
                "current",
                "-W",
                "-a",
                "android.intent.action.MAIN",
                "-c",
                "android.intent.category.LAUNCHER",
                "-p",
                name,
                timeout=35,
            )
            if not re.search(r"(?im)^Status:\s*ok\s*$", info):
                raise _Failure("未确认应用启动。" + _summary(info))
            return f"系统确认已启动 {name}。", {}
        shell("am", "force-stop", "--user", "current", name)
        return f"已发送停止应用请求 {name}。", {}

    remote = options["remote"]
    q = shlex.quote(remote)
    guard = _guard(remote)
    if action == "files":
        files = []
        prefix = remote.rstrip("/") + "/"
        for kind in ("d", "f"):
            # NUL separators keep file names with newlines from becoming other rows.
            listing = shell(
                f"{guard} && find {shlex.quote(prefix)} -mindepth 1 "
                f"-maxdepth 1 -type {kind} -print0"
            )
            if listing and not listing.endswith("\0"):
                raise _Failure("设备未返回完整目录列表，请核对权限和系统版本。")
            for item in listing.split("\0"):
                if not item.startswith(prefix):
                    continue
                name = item[len(prefix) :]
                try:
                    _component(name)
                    _shared(item)
                except ValueError:
                    continue
                files.append(dict(name=name, dir=kind == "d"))
        files.sort(key=lambda f: (not f["dir"], f["name"].casefold()))
        return f"列出 {len(files)} 项可用文件和目录。", {"files": files}

    stat = f"{guard} && test -f {q} && stat -c %s {q}"
    if action == "push":
        # Noclobber is enforced inside the same shell that opens the target.
        command = f"{guard} && test ! -e {q} && set -C && cat > {q}"
        with Path(options["local"]).open("rb") as source:
            length = os.fstat(source.fileno()).st_size
            _stream(service, ip, command, source=source)
        if shell(stat) != str(length):
            raise _Failure("上传后的大小与原文件不一致，请检查终端文件。")
        return f"已上传并核对大小 {remote}", {}

    length = shell(stat)
    if not re.fullmatch("[0-9]+", length):
        raise _Failure("无法读取文件长度，请选择普通文件。")
    folder = Path(options["output"]) / time.strftime("%Y-%m-%d") / "下载" / ip
    folder.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:10]
    target = folder / (token + "_" + remote.rsplit("/", 1)[-1])
    part = folder / (token + ".part")
    output = part.open("xb")
    try:
        with output:
            _stream(service, ip, f"{guard} && test -f {q} && cat {q}", destination=output)
            service.check()
            output.flush()
            if os.fstat(output.fileno()).st_size != int(length):
                raise _Failure("下载大小与设备文件不一致，未保留残缺文件。")
        if target.exists():
            raise FileExistsError("输出文件已存在，未覆盖。")
        part.rename(target)
    finally:
        part.unlink(missing_ok=True)
    return f"下载完成 {target}", {"path": str(target)}


def run_extra(action, ips, options, emit, cancel):
    """Validate the entire request before dispatching any per-device work."""
    if action not in ("apps", "launch", "stopApp", "files", "push", "pull"):
        raise ValueError("不支持的操作。")
    targets = _ops_targets(ips)
    opts = dict(options)
    adb = Path(opts.get("adb", ""))
    if not adb.is_absolute() or adb.name.lower() != "adb.exe" or not adb.is_file():
        raise ValueError("请在设置中选择 adb.exe。")
    if action in ("launch", "stopApp") and not _PACKAGE.fullmatch(opts.get("package", "")):
        raise ValueError("请先选择第三方应用。")
    if action in ("files", "push", "pull"):
        path = _shared(opts.get("remote", "/sdcard/" if action == "files" else ""))
        if action == "push":
            source = Path(opts.get("local", ""))
            if (
                not source.is_absolute()
                or str(source).startswith("\\\\")
                or not source.is_file()
                or source.is_symlink()
            ):
                raise ValueError("请选择要发送的普通文件。")
            path = _shared(path.rstrip("/") + "/" + source.name)
        elif action == "pull" and (
            path == "/sdcard/" or not Path(opts.get("output", "")).is_absolute()
        ):
            raise ValueError("请选择单个共享文件并设置输出目录。")
        opts["remote"] = path

    def worker(ip):
        def report(*args):
            emit(ip, "running", args[-1], {})

        service = Installation(str(adb), report, cancel, interval=3, ready_timeout=18)
        try:
            service.check()
            report("正在确认设备状态。")
            for seconds in service.wait_ready(ip):
                cancel.wait(seconds)
                service.check()
            service.check()
            msg, data = _operation(service, ip, action, opts)
            emit(ip, "ok", msg, data)
        except _Stopped:
            emit(ip, "cancel", "已停止。已提交的操作或部分上传文件请在终端核实。", {})
        except (_Failure, OSError, ValueError) as exc:
            emit(ip, "fail", str(exc), {})

    count = max(1, min(3, len(targets), int(opts.get("parallel", 2))))
    with ThreadPoolExecutor(count) as pool:
        list(pool.map(worker, targets))
