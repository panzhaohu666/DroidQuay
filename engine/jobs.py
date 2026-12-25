"""Synchronous job API. Run on a worker, never on the GUI thread."""

import hashlib
import threading
import time
from pathlib import Path

from .apkmeta import read_apk
from .app_actions import validate_package
from .install_core import Installation, _file_identity, _numeric_release
from .operations import DeviceOps, _ops_targets


def _inspect(paths):
    if not isinstance(paths, (list, tuple)) or not paths:
        raise ValueError("请先选择 APK 文件。")
    packages, identities, names = [], {}, set()
    for item in paths:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("请核对 APK 路径。")
        try:
            path = Path(item).resolve(strict=True)
            if path.suffix.lower() != ".apk" or not path.is_file():
                raise ValueError("请选择独立的 APK 文件。")
            before = _file_identity(path)
            with path.open("rb") as stream:
                name, code, label = read_apk(stream)
                stream.seek(0)
                stamp = hashlib.file_digest(stream, "sha256").hexdigest()
            if before != _file_identity(path):
                raise ValueError("读取时 APK 文件已改变，请重新选择。")
        except (OSError, RuntimeError) as exc:
            raise ValueError("无法读取 APK，请检查路径和访问权限。") from exc
        if name in names:
            raise ValueError("同一包名请仅选择一个 APK。" + name)
        names.add(name)
        identities[str(path)] = before
        # JavaScript numbers cannot round-trip every Android longVersionCode.
        wire_code = str(code) if code >= 1 << 53 else code
        packages.append(dict(path=str(path), name=name, code=wire_code, label=label, stamp=stamp))
    return packages, identities


def inspect_apks(paths: list[str]) -> list[dict]:
    """Read manifests and content fingerprints without contacting a device."""
    return _inspect(paths)[0]


def _checked_packages(selected):
    if (
        not isinstance(selected, list)
        or not selected
        or not all(isinstance(p, dict) for p in selected)
    ):
        raise ValueError("请先选择 APK 文件。")
    # Never trust the displayed labels or use a client-provided package name
    # as an ADB argument. Re-read every manifest before starting any worker.
    current, identities = _inspect([p.get("path") for p in selected])
    for actual, expected in zip(current, selected):
        if any(expected.get(k) != value for k, value in actual.items()):
            raise ValueError("所选 APK 或版本信息已变化，请重新检查版本。")
    return [(p["path"], p["name"], int(p["code"]), p["label"]) for p in current], identities


def _relation(current, code, label):
    """Classify a successful read using the same rules as install preflight."""
    if current is None:
        return "missing"
    if current[0] != code:
        return "older" if current[0] < code else "newer"
    if not label or current[1] == label:
        return "current"
    installed, target = _numeric_release(current[1]), _numeric_release(label)
    if installed is None or target is None or installed == target:
        return "unknown"
    return "older" if installed < target else "newer"


def wait_for_reboot(due, deadline, cancel):
    """Wait for a single foreground task. Do not make up a missed maintenance window."""
    while not cancel.is_set():
        wall = due - time.time()
        elapsed = deadline - time.monotonic()
        if min(wall, elapsed) < -60 or abs(wall - elapsed) > 60:
            return False
        if max(wall, elapsed) <= 0:
            return True
        cancel.wait(min(2, max(wall, elapsed)))
    return False


def run(action, ips, options, emit, cancel):
    """Emit (ip, state, message, data) and return a per-device result map.

    Input errors raise ValueError before device access. Progress and terminal
    callbacks may originate on different workers, but are serialized here.
    """
    if not isinstance(action, str) or action not in (*DeviceOps.limits, "timedReboot", "check", "install"):
        raise ValueError("未知设备任务。")
    if not isinstance(ips, (list, tuple, str)) or not isinstance(options, dict):
        raise ValueError("请核对目标设备与任务选项。")
    targets = _ops_targets(ips)
    parallel = options.get("parallel", 2)
    if type(parallel) is not int or parallel < 1:
        raise ValueError("并发数必须为正整数。")
    adb = options.get("adb", "")
    if action != "ping" and (not isinstance(adb, str) or not Path(adb).is_absolute()):
        raise ValueError("请设置 ADB 绝对路径。")
    lock = threading.Lock()

    def notify(kind, ip, message):
        state = "running" if kind == "log" else kind
        with lock:
            data = tool.details[ip].copy()
            if action in ("check", "install"):
                data.setdefault("installAttempts", 0)
                data.setdefault("reconnects", 0)
            if state != "running":
                data["stage"] = {
                    "ok": "待安装" if action == "check" else "已完成",
                    "skip": "已达标",
                    "fail": "失败",
                    "cancel": "已停止",
                }[state]
            emit(ip, state, message, data)

    if action == "timedReboot":
        package = validate_package(options["restartPackage"]) if "restartPackage" in options else None
        if not wait_for_reboot(options["dueAt"], options["deadline"], cancel):
            state, message = (
                ("cancel", "已取消计划，未发送重启。")
                if cancel.is_set()
                else ("fail", "计划已过期或系统时间发生变化，未发送重启。")
            )
            for ip in targets:
                emit(ip, state, message, {})
            return {ip: (state, message) for ip in targets}
        tool = DeviceOps(adb, "", notify, cancel)
        tool.restart_package = package
        return tool.run("reboot", targets, parallel)

    if action in DeviceOps.limits:
        output = options.get("output", "")
        if action in ("health", "screenshot", "logs", "appLogs") and (
            not isinstance(output, str) or not Path(output).is_absolute()
        ):
            raise ValueError("请设置输出目录绝对路径。")
        tool = DeviceOps(adb, output, notify, cancel)
        if action == "appLogs":
            tool.log_package = options.get("package")
            tool.log_mode = options.get("logMode")
        return tool.run(action, targets, parallel)

    packages, identities = _checked_packages(options.get("packages"))
    tool = Installation(adb, notify, cancel)
    tool.check_only = action == "check"
    tool.files = identities
    before = {ip: {} for ip in targets}
    after = {ip: {} for ip in targets}
    latest = {ip: {} for ip in targets}
    wanted = {name: (code, label) for _, name, code, label in packages}

    def display(versions):
        if len(packages) == 1:
            return next(iter(versions.values()), "")
        return "、".join(f"{name} {value}" for name, value in versions.items())

    def submit(ip, name):
        data = tool.details[ip]
        data["installAttempts"] = data.get("installAttempts", 0) + 1
        # A retry needs a new readback. Preserve other packages' verified versions.
        after[ip].pop(name, None)
        data["afterVersion"] = display(after[ip])

    def version(ip, name, current):
        value = f"{current[1] or '名称未知'} ({current[0]})" if current else "未安装"
        data = tool.details[ip]
        if tool.check_only:
            data["comparisons"] = {
                **data.get("comparisons", {}),
                name: dict(version=value, relation=_relation(current, *wanted[name])),
            }
        # A reconnect during preflight can re-read the same package before submission.
        if name not in before[ip]:
            before[ip][name] = value
            data["beforeVersion"] = display(before[ip])
        elif data["attempt"]:
            after[ip][name] = value
            data["afterVersion"] = display(after[ip])
        latest[ip][name] = value
        data["version"] = display(latest[ip])

    tool.on_version = version
    tool.on_submit = submit
    return tool.run(targets, packages, parallel)
