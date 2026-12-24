"""Read or change one display setting on an explicitly selected Android device."""

import re

from .install_core import _Failure, _Stopped, _adb_message, _auth


ACTIONS = ("panelStatus", "volume", "brightness", "timeout", "wake", "sleep")
_LABELS = {"volume": "媒体音量", "brightness": "亮度", "timeout": "休眠", "power": "屏幕"}
_TARGETS = {"panelStatus": "读取班牌状态", "wake": "亮屏", "sleep": "熄屏"}
_MEDIA = ("cmd", "media_session", "volume", "--stream", "3")
_LEGACY = ("media", "volume", "--stream", "3")


class _Transition(_Failure):
    """A changing power state cannot confirm or authorize a screen command."""


def validate(action, value):
    if action not in ACTIONS:
        raise ValueError("不支持的班牌操作。")
    if action in _TARGETS:
        if value is not None:
            raise ValueError("此操作不接受设置值。")
        return _TARGETS[action]
    if action == "timeout":
        if type(value) is not int or value not in (30, 60, 120, 300, 600, 1800, 3600):
            raise ValueError("请选择支持的休眠时间。")
        return f"休眠 {value} 秒"
    low = 1 if action == "brightness" else 0
    if type(value) is not int or not low <= value <= 100:
        raise ValueError(f"请设置 {low}–100 之间的整数百分比。")
    return f"{_LABELS[action]} {value}%"


def _number(text, minimum=0, maximum=2**31 - 1):
    if not re.fullmatch(r"0|[1-9][0-9]{0,9}", text) or not minimum <= int(text) <= maximum:
        raise _Failure("设备返回的数值不在支持范围内。")
    return int(text)


def _display(field, raw):
    if field == "power":
        return "亮屏" if raw == "Awake" else "熄屏"
    if field == "timeout":
        return f"{raw // 1000} 秒" if raw % 1000 == 0 else f"{raw} 毫秒"
    if field == "brightness":
        mode, level = raw
        return ("自动" if mode else "手动") + f" {(level * 100 + 127) // 255}%"
    level, low, high = raw
    return f"{((level - low) * 100 + (high - low) // 2) // (high - low)}%"


class _Panel:
    def __init__(self, service, ip):
        self.service = service
        self.prefix = ["-s", ip + ":5555", "shell"]
        self.media = _MEDIA
        self.user = self.current_user()

    def shell(self, *args):
        self.service.check()
        rc, output = self.service.command([*self.prefix, *args], 10)
        self.service.check()
        text = _adb_message(output)
        # An unsupported read can select the legacy client. Writes never fall back.
        if args == (*_MEDIA, "--get") and text in (
            "cmd: Can't find service: media_session",
            "Unknown command: volume",
        ):
            self.media = _LEGACY
            return self.shell(*_LEGACY, "--get")
        if rc or re.search(
            r"(?im)^(?:error|exception|securityexception|failure|permission deni|\[e\])", text
        ):
            _auth(text)
            raise _Failure("设备命令失败，请检查连接、系统支持和操作权限。")
        return text

    def current_user(self):
        return str(_number(self.shell("am", "get-current-user")))

    def check_user(self):
        if self.current_user() != self.user:
            raise _Failure("操作期间 Android 用户已变化。")

    def read(self, field, *, manual=False):
        def setting(key):
            return self.shell("settings", "--user", self.user, "get", "system", key)

        if field == "timeout":
            return _number(setting("screen_off_timeout"), minimum=1)
        if field == "brightness":
            mode = _number(setting("screen_brightness_mode"), maximum=1)
            if mode and manual:
                raise _Failure("设备处于自动亮度模式，不修改亮度。")
            return mode, _number(setting("screen_brightness"), maximum=255)
        if field == "power":
            # Wake locks, display groups and diagnostics are never sent to history.
            power = self.shell("dumpsys", "power")
            states = re.findall(r"^mWakefulness=(.*)$", power, re.M)
            changing = re.findall(r"^mWakefulnessChanging=(.*)$", power, re.M)
            if changing == ["true"]:
                raise _Transition("屏幕状态正在切换，请稍后再试。")
            if changing and changing != ["false"]:
                raise _Failure("屏幕状态不明确。")
            if states not in (["Awake"], ["Asleep"]):
                raise _Failure("无法确认屏幕亮熄状态。")
            return states[0]
        reply = self.shell(*self.media, "--get")
        readings = re.findall(
            r"^(?:\[v\]\s*)?volume is ([0-9]+) in range \[([0-9]+)\.\.([0-9]+)\]$",
            reply,
            re.M | re.I,
        )
        if len(readings) != 1:
            raise _Failure("无法确认媒体音量档位。")
        level, low, high = map(_number, readings[0])
        if not low <= level <= high or low == high:
            raise _Failure("媒体音量范围异常。")
        return level, low, high

    def status(self):
        panel = {}
        for field in _LABELS:
            try:
                panel[field] = _display(field, self.read(field))
            except _Failure:
                panel[field] = "未知"
        self.check_user()
        if set(panel.values()) == {"未知"}:
            raise _Failure("无法读取班牌状态，请检查设备权限和系统支持。")
        partial = "未知" in panel.values()
        note = "、".join(f"{label} {panel[key]}" for key, label in _LABELS.items())
        return f"用户 {self.user} · {note}", dict(userId=self.user, panel=panel, partial=partial)

    def request(self, action, value, before):
        if action in ("sleep", "wake"):
            wake = action == "wake"
            return ("Awake" if wake else "Asleep"), (
                "input",
                "keyevent",
                "KEYCODE_WAKEUP" if wake else "KEYCODE_SLEEP",
            )
        if action == "volume":
            _, low, high = before
            level = low + ((high - low) * value + 50) // 100
            return (level, low, high), (*self.media, "--set", str(level))
        put = ("settings", "--user", self.user, "put", "system")
        if action == "brightness":
            level = (255 * value + 50) // 100
            return (0, level), (*put, "screen_brightness", str(level))
        return value * 1000, (*put, "screen_off_timeout", str(value * 1000))

    def change(self, field, args, target):
        self.service.check()
        try:
            receipt = self.shell(*args)
            if receipt and not (
                field == "volume"
                and all(line.lower().startswith("[v] ") for line in receipt.splitlines())
            ):
                raise _Failure("设备返回了异常的设置回执。")
            # Power transitions can lag behind the key event. Poll only the read.
            for attempt in range(3 if field == "power" else 1):
                if attempt:
                    self.service.cancel.wait(0.4)
                try:
                    actual = self.read(field, manual=True)
                except _Transition:
                    if attempt == 2:
                        raise
                    continue
                if actual == target:
                    break
            self.check_user()
            if actual != target:
                raise _Failure(f"{_LABELS[field]}回读为 {_display(field, actual)}，与目标不符。")
        except _Stopped as exc:
            raise _Stopped("已停止等待，设置可能已提交，结果待核实。") from exc
        except (_Failure, OSError) as exc:
            raise _Failure(f"结果待核实，未重复提交。{exc}") from exc


def run_panel(service, ip, action, options):
    value = options.get("value")
    validate(action, value)
    panel = _Panel(service, ip)
    if action == "panelStatus":
        return panel.status()
    field = "power" if action in ("wake", "sleep") else action
    before = panel.read(field, manual=True)
    target, command = panel.request(action, value, before)
    panel.check_user()
    changed = before != target
    if changed:
        service.emit("log", ip, f"正在设置{_LABELS[field]}并回读结果。")
        panel.change(field, command, target)
    result = _display(field, target)
    detail = f"用户 {panel.user} · {_LABELS[field]} {result}"
    if field == "volume":
        detail += f"（档位 {target[0]}，范围 {target[1]}–{target[2]}）"
    note = "已回读确认" if changed else "已达目标，无需修改"
    return f"{note} · {detail}", dict(userId=panel.user, panel={field: result}, changed=changed)
