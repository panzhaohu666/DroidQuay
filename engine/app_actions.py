"""Third-party app actions pinned to the user and version the operator reviewed."""

import re

from .install_core import _Failure, _Stopped, _adb_message, _auth, _transport


WRITES = ("launch", "stopApp", "uninstall", "clearCache")
_PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")


def validate_package(value):
    if not isinstance(value, str) or not _PACKAGE.fullmatch(value):
        raise ValueError("请填写完整的第三方应用包名。")
    return value


def _number(value, maximum):
    # Android uses negative numbers for special users and unpinned versions.
    return (
        isinstance(value, str)
        and bool(re.fullmatch(r"0|[1-9][0-9]{0,18}", value))
        and int(value) <= maximum
    )


def validate_plan(targets, expected):
    if not isinstance(expected, dict) or set(expected) != set(targets):
        raise ValueError("设备与预检名单不一致，请重新预检。")
    for item in expected.values():
        if not (
            isinstance(item, dict)
            and _number(item.get("userId"), 2**31 - 1)
            and _number(item.get("versionCode"), 2**63 - 1)
        ):
            raise ValueError("预检缺少有效的用户或版本信息，请重新预检。")
    return {ip: dict(item) for ip, item in expected.items()}


def third_party(text):
    packages = {}
    for row in text.splitlines():
        result = re.fullmatch(r"package:([^\s]+)(?:\s+versionCode:([0-9]+))?", row)
        if not result or not _PACKAGE.fullmatch(result[1]):
            raise _Failure("无法识别第三方应用列表，请确认系统支持版本码查询。")
        name, code = result[1], result[2] or ""
        if name in packages and packages[name] != code:
            raise _Failure("同一包名的版本码不一致，请重新读取第三方应用列表。")
        packages[name] = code
    return packages


def _probe(shell, name):
    user = shell("am", "get-current-user")
    if not _number(user, 2**31 - 1):
        raise _Failure("无法确认 Android 当前用户。")
    text = shell("pm", "list", "packages", "-3", "--show-versioncode", "--user", user)
    packages = third_party(text)
    if name not in packages:
        raise _Failure("当前用户未安装此第三方应用，或该包属于系统应用。")
    code = packages[name]
    if not _number(code, 2**63 - 1):
        raise _Failure("无法确认目标应用版本码，请检查系统是否支持版本码查询。")
    if shell("am", "get-current-user") != user:
        raise _Failure("核对期间 Android 用户已变化，请重新预检。")
    return dict(userId=user, versionCode=code)


def _stopped(text, name, user):
    # Multiple packages and users can occur in dumpsys. Bind both before
    # accepting the flags, and reject contradictory or duplicate entries.
    matched = False
    rows = []
    for line in text.splitlines():
        if line.startswith("Package ["):
            matched = line.startswith(f"Package [{name}]")
        elif matched and line.startswith("User " + user + ":"):
            rows.append(line.split())
    if len(rows) != 1:
        return False
    return all(
        [field for field in rows[0] if field.startswith(key + "=")] == [key + "=true"]
        for key in ("installed", "stopped")
    )


def _verify_action(shell, progress, action, name, user, code):
    if action == "clearCache":
        # Never substitute an ordinary clear. That would erase the user's app data.
        receipt = shell("cmd", "package", "clear", "--cache-only", "--user", user, name, timeout=60)
        if receipt != "Success":
            raise _Failure("系统未确认缓存清理。")
        return "系统回执确认已清理缓存"
    if action == "launch":
        result = shell(
            "am",
            "start",
            "--user",
            user,
            "-W",
            "-a",
            "android.intent.action.MAIN",
            "-c",
            "android.intent.category.LAUNCHER",
            "-p",
            name,
            timeout=35,
        )
        statuses = re.findall(r"^Status: *(.*)$", result, re.M | re.I)
        activities = re.findall(r"^Activity: *(.*)$", result, re.M | re.I)
        if (
            statuses != ["ok"]
            or len(activities) != 1
            or not re.fullmatch(re.escape(name) + r"/\.?[\w$]+(?:\.[\w$]+)*", activities[0])
        ):
            raise _Failure("启动回执未确认目标应用。")
        return "启动回执已确认目标应用"
    if action == "stopApp":
        if shell("am", "force-stop", "--user", user, name):
            raise _Failure("停止命令返回异常。")
        progress("正在回读目标用户的应用停止状态。")
        if not _stopped(shell("dumpsys", "package", name), name, user):
            raise _Failure("未能回读目标用户的已停止状态。")
        return "已回读确认停止"
    if action != "uninstall":
        raise _Failure("不支持的应用操作。")
    # No fallback: never drop the user or version restriction, even on old Android.
    receipt = shell("pm", "uninstall", "--user", user, "--versionCode", code, name, timeout=60)
    if receipt != "Success":
        raise _Failure("系统未确认按用户及版本卸载。")
    progress("正在回读目标用户的卸载结果。")
    lines = shell("pm", "list", "packages", "--user", user).splitlines()
    if "package:android" not in lines or not all(
        re.fullmatch(r"package:[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*", line) for line in lines
    ):
        raise _Failure("卸载后的应用列表不完整。")
    if "package:" + name in lines:
        raise _Failure("卸载后仍能查到目标应用。")
    return "已回读确认从指定用户卸载"


def run_app_action(service, ip, action, options):
    def progress(message):
        service.emit("log", ip, message)

    def shell(*args, timeout=18):
        service.check()
        rc, output = service.command(["-s", ip + ":5555", "shell", *args], timeout)
        service.check()
        output = _adb_message(output)
        # Both package lists and dumpsys can contain unrelated private data.
        # Never forward raw output to the persistent task log or CSV.
        unsupported = re.fullmatch(
            r"(?:Error:\s*)?(?:unknown|unsupported|unrecognized) option:?\s+"
            r"(--versionCode|--user|--show-versioncode)",
            output,
            re.I,
        )
        if unsupported:
            raise _Failure(f"设备不支持 {unsupported[1]} 参数，无法保证用户和版本限制。")
        if rc or re.search(r"(?im)^(?:error|exception|securityexception|failure)\b", output):
            _auth(output)
            if _transport(output):
                raise _Failure("设备连接中断或命令超时。")
            raise _Failure("设备命令失败，请核对 Android 版本和操作权限。")
        return output

    name = options["package"]
    if action == "clearCache" or (action == "appPlan" and options.get("operation") == "clearCache"):
        service.check()
        rc, usage = service.command(["-s", ip + ":5555", "shell", "cmd", "package", "help"], 12)
        service.check()
        # Some Android releases print the full help and return -1 for a help request.
        help_text = _adb_message(usage)
        syntax = [line for line in help_text.splitlines() if line.startswith("clear ")]
        if (
            rc not in (0, 255)
            or syntax != ["clear [--user USER_ID] [--cache-only] PACKAGE"]
            or re.search(r"(?im)^(?:error|exception|securityexception|failure|permission deni)", help_text)
        ):
            raise _Failure("设备未明确支持 --cache-only，仅清缓存不可用，未清理。")
    progress("正在核对 Android 用户、第三方应用包名和版本码。")
    current = _probe(shell, name)
    user, code = current["userId"], current["versionCode"]
    if action == "appPlan":
        return f"确认第三方应用 {name} · 用户 {user} · 版本码 {code}", current
    if current != options["expected"][ip]:
        raise _Failure("Android 用户或应用版本与预检不一致，未执行操作。")
    verb = {"launch": "启动", "stopApp": "停止", "uninstall": "卸载", "clearCache": "清理缓存"}[action]
    progress(f"正在提交{verb}请求 · {name} · 用户 {user} · 版本码 {code}")
    service.check()
    try:
        note = _verify_action(shell, progress, action, name, user, code)
    except _Stopped as exc:
        raise _Stopped("已停止等待，应用操作指令可能已送达，结果待核实。") from exc
    except (_Failure, OSError) as exc:
        raise _Failure(f"结果待核实，未重复提交。{exc}") from exc
    return f"{note} · {name} · 用户 {user} · 操作前版本码 {code}", current
