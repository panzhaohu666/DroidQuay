"""Read an Android log buffer snapshot for one unambiguous application UID."""

import io
import re
import struct
import time

from .app_actions import third_party, validate_package
from .install_core import _Failure, _adb_message, _auth, _transport


MODES = {"all": "运行及崩溃", "crash": "仅崩溃"}
# Android logger_entry_v4. Earlier headers cannot prove the writer's UID.
_HEADER = struct.Struct("<HHiIIIII")
_BUFFERS = {0: "main", 3: "system", 4: "crash"}


def validate(package, mode):
    validate_package(package)
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError("请选择应用日志范围。")


def _identity(service, serial, package):
    def shell(*args):
        service.check()
        rc, raw = service.command(["-s", serial, "shell", *args], 15)
        result = _adb_message(raw)
        if rc or re.search(r"(?im)^(?:error|exception|securityexception|adb:)\b", result):
            _auth(result)
            if _transport(result):
                raise _Failure("核对应用时设备连接中断，请重新连接。")
            raise _Failure("无法查询应用 UID，请检查设备权限和系统对包管理命令的支持。")
        return result

    user = shell("am", "get-current-user")
    if not re.fullmatch(r"0|[1-9][0-9]{0,4}", user):
        raise _Failure("无法确认 Android 当前用户。")
    # A package filter alone would hide a second package sharing the UID.
    listing = shell("pm", "list", "packages", "-U", "--user", user)
    packages = {}
    for line in listing.splitlines():
        match = re.fullmatch(r"package:(\S+)\s+uid:\s*([0-9]{1,10})", line)
        if not match or match[1] in packages:
            raise _Failure("无法核实应用 UID，设备返回的包清单格式异常。")
        packages[match[1]] = int(match[2])
    if not packages:
        raise _Failure("未读到应用 UID 清单，请检查设备权限。")
    if package not in packages:
        raise _Failure("当前用户未安装该应用，请核对包名。")
    uid = packages[package]
    owner, app_id = divmod(uid, 100000)
    if owner != int(user) or not 10000 <= app_id <= 19999 or uid > 2**31 - 1:
        raise _Failure("目标 UID 不属于当前用户的普通应用，未采集。")
    if list(packages.values()).count(uid) != 1:
        raise _Failure("该应用与其他包共享 UID，无法单独获取日志。")
    filtered = shell("pm", "list", "packages", "-3", "--user", user, package)
    if package not in third_party(filtered):
        raise _Failure("当前用户未安装此第三方应用，或该包属于系统应用。")
    if shell("am", "get-current-user") != user:
        raise _Failure("Android 用户已变化，请重新获取。")
    return uid


def _format(data, package, uid, mode, check, limit):
    """Verify each binary record before decoding any message as display text."""
    result = io.BytesIO()
    result.write(f"{package} · {MODES[mode]} · UID {uid} · UTC\n".encode("utf-8-sig"))
    count = pos = 0
    while pos < len(data):
        check()
        if len(data) - pos < _HEADER.size:
            raise _Failure("日志格式不支持或记录不完整，未保存。")
        size, header, pid, tid, sec, ns, buffer, writer = _HEADER.unpack_from(data, pos)
        if header != _HEADER.size or ns >= 1000000000:
            raise _Failure("设备日志格式不支持，无法核实每条记录的 UID。")
        pos += header
        end = pos + size
        if end > len(data) or size < 2:
            raise _Failure("日志记录不完整，未保存。")
        payload = data[pos:end]
        pos = end
        if writer != uid or buffer not in _BUFFERS or (mode == "crash" and buffer != 4):
            continue
        tag, sep, message = payload[1:].partition(b"\0")
        if not sep or not 2 <= payload[0] <= 7:
            raise _Failure("应用日志格式异常，未保存。")
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(sec))
        level = "VDIWEF"[payload[0] - 2]
        body = message.rstrip(b"\0").decode("utf-8", "replace")
        prefix = f"{when}.{ns // 1000000:03d}Z [{_BUFFERS[buffer]}] {pid} {tid} {level} "
        result.write((prefix + tag.decode("utf-8", "replace") + ": " + body + "\n").encode())
        if result.tell() > limit:
            raise _Failure("应用日志超过 64 MiB，未保存不完整的文件。")
        count += 1
    if not count:
        kind = "崩溃" if mode == "crash" else "运行或崩溃"
        raise _Failure(f"该应用没有可读取的{kind}日志，请在复现问题后尽快获取。")
    return result.getvalue(), count


def capture(service, ip, package, mode):
    validate(package, mode)
    serial = ip + ":5555"
    service.stage(ip, "核对应用", "核对当前用户、第三方包名和独立 UID")
    uid = _identity(service, serial, package)
    service.stage(ip, "读取应用日志", "读取" + MODES[mode] + "日志")
    # No terminal conversion, PID lookup, buffer clear, or whole-device fallback.
    args = [service.adb_path, "-s", serial, "shell", "-T", "logcat", "-B", "-d", f"--uid={uid}"]
    for name in (("crash",) if mode == "crash" else _BUFFERS.values()):
        args.extend(["-b", name])
    rc, data, err = service._read_output(args, 45)
    service.check()
    error = _adb_message(err.decode("utf-8", "replace"))
    if rc or error:
        _auth(error)
        if _transport(error):
            raise _Failure("读取日志时设备连接中断，未保存。")
        if re.search(r"denied|not permitted|permission|securityexception", error, re.I):
            raise _Failure("设备不允许读取应用日志，请核对 ADB 授权和日志权限。")
        raise _Failure("设备不支持按 UID 读取日志或命令执行失败，未改采整机日志。")
    text, count = _format(data, package, uid, mode, service.check, service._max_output)
    if _identity(service, serial, package) != uid:
        raise _Failure("读取期间应用 UID 已变化，未保存，请重新获取。")
    path = service._save("应用日志", ip, ".txt", text)
    service.details[ip].update(path=path, logCount=count)
    return f"已保存 {count} 条应用日志 · {path}"
