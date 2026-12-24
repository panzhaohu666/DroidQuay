"""Device-scoped APK delivery. No shell, root, remount or downgrade switches."""

import os
import re
import subprocess
import threading
import time
from collections import deque
from heapq import heappop, heappush


class _Stopped(Exception):
    pass


class _Retry(Exception):
    pass


class _Failure(Exception):
    pass


def _summary(text):
    return " ".join(text.strip().split())[-450:]


def _adb_message(text):
    """The ADB client may announce server startup on merged stderr."""
    return "\n".join(
        line.strip()
        for line in text.splitlines()
        if line.strip()
        and not line.lstrip().startswith(
            ("* daemon started successfully", "* daemon not running; starting now")
        )
    )


def _install_error(text):
    hints = (
        ("INSTALL_FAILED_UPDATE_INCOMPATIBLE", "应用签名可能不一致，请核对安装包来源。"),
        ("INSTALL_PARSE_FAILED_INCONSISTENT_CERTIFICATES", "应用签名不一致。"),
        ("INSTALL_FAILED_INSUFFICIENT_STORAGE", "设备存储空间不足。"),
        ("INSTALL_FAILED_USER_RESTRICTED", "设备策略或用户权限限制了安装。"),
        ("INSTALL_FAILED_OLDER_SDK", "Android 版本过低。"),
        ("INSTALL_FAILED_VERSION_DOWNGRADE", "禁止降级，请核对版本。"),
        ("INSTALL_FAILED_NO_MATCHING_ABIS", "设备处理器架构与应用不兼容。"),
        ("INSTALL_FAILED_MISSING_SPLIT", "缺少配套的拆分 APK。"),
    )
    for token, hint in hints:
        if token in text:
            summary = _summary(text)
            return hint + " " + (summary if token in summary else token + " " + summary)
    if re.search(r"SecurityException|permission denied|permission denial", text, re.I):
        return "设备权限不足。" + _summary(text)
    if re.search(r"INSTALL_(?:FAILED|PARSE_FAILED)_|Failure\s*\[", text, re.I):
        return "安装被拒绝 " + _summary(text)
    return ""


def _file_identity(path):
    item = os.stat(path)
    return item.st_size, item.st_mtime_ns, item.st_ino


_DF = ["shell", "df", "-k", "/data"]


def _available_kib(text):
    # Only trust the numeric /data row. Android may wrap the device name.
    units = re.search(r"(?im)^filesystem[ \t]+(\S+)", text)
    if units and units[1].lower() not in ("1k-blocks", "1024-blocks", "kbytes"):
        return None
    rows = re.findall(
        r"(?m)^(?:\S+[ \t]+)?[ \t]*([0-9]{1,18})[ \t]+([0-9]{1,18})"
        r"[ \t]+([0-9]{1,18})[ \t]+[0-9]{1,3}%[ \t]+/data/?[ \t]*\r?$",
        text,
    )
    if len(rows) != 1:
        return None
    total, used, free = map(int, rows[0])
    return free if total and used + free <= total else None


def _numeric_release(label):
    # Some vendors reuse versionCode. Only plain dotted numbers have a
    # predictable order. Equivalent spellings do not prove an upgrade.
    if not label or not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,18}){0,31}", label):
        return None
    parts = [int(part) for part in label.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _transport(text):
    return re.search(
        r"offline|(?:device .*|transport )not found|closed|reset by peer|connection "
        r"(?:reset|refused|aborted|lost)|timed out|timeout|broken pipe|"
        r"failed to (?:read|write|connect)|no devices|protocol fault|"
        r"cannot connect|cannot find service: package",
        text,
        re.I,
    )


def _install_retryable(text):
    # A write requires an explicit ADB failure before delivery. The broader
    # transport hints used by read-only probes can also occur in APK paths.
    return re.search(
        r"(?:^|: )[ \t]*(?:device (?:offline|(?:'[^'\r\n]+' )?not found)|"
        r"transport not found|no devices(?:/emulators)? found|cannot find service: package)\s*$",
        text,
        re.I | re.M,
    )


def _auth(text):
    if re.search("unauthorized|failed to authenticate|authentication failed", text, re.I):
        raise _Failure("ADB 未授权，请在设备端确认调试授权。")


class Installation:
    def __init__(self, adb_path, emit, cancel, *, interval=5, ready_timeout=180):
        self.adb_path = adb_path
        self.emit = emit
        self.cancel = cancel
        self.interval = interval
        self.ready_timeout = ready_timeout
        self.files = {}
        self.check_only = False
        self.on_version = None
        self.on_submit = None
        self.details = {}

    def stage(self, ip, label, message, **data):
        """Keep structured progress independent of translated log text."""
        self.details.setdefault(ip, {}).update(stage=label, **data)
        self.emit("log", ip, message)

    def check(self):
        if self.cancel.is_set():
            raise _Stopped()

    def command(self, args, timeout):
        self.check()
        if self.check_only:
            action = args[2:] if args[:1] == ["-s"] else []
            if not (
                (args[:1] == ["connect"] and len(args) == 2)
                or action == ["get-state"]
                or action == ["shell", "getprop", "sys.boot_completed"]
                or action == _DF
                or (
                    len(action) == 4
                    and action[:3] in (["shell", "pm", "path"], ["shell", "dumpsys", "package"])
                )
            ):
                raise _Failure("只读检查不允许执行此操作。")
        end = time.monotonic() + timeout
        with subprocess.Popen(
            [self.adb_path] + args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as proc:
            while True:
                left = end - time.monotonic()
                if self.cancel.is_set() or left <= 0:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()
                    self.check()
                    return -1, "timeout (%gs)" % timeout
                try:
                    data = proc.communicate(timeout=min(0.25, left))[0]
                    return proc.returncode, data.decode("utf-8", "replace").strip()
                except subprocess.TimeoutExpired:
                    continue

    def ready(self, ip, deadline):
        serial = ip + ":5555"

        def probe(args, label, valid):
            self.check()
            left = deadline - time.monotonic()
            if left <= 0:
                raise _Retry(label)
            rc, text = self.command(args, min(6, left))
            text = _adb_message(text)
            _auth(text)
            if rc or not valid(text):
                raise _Retry(label + " " + _summary(text))

        probe(
            ["connect", serial],
            "5555 连接未就绪",
            lambda t: t.lower() in ("connected to " + serial, "already connected to " + serial),
        )
        probe(["-s", serial, "get-state"], "设备未上线", lambda t: t == "device")
        probe(
            ["-s", serial, "shell", "getprop", "sys.boot_completed"],
            "等待开机完成",
            lambda t: t == "1",
        )
        probe(
            ["-s", serial, "shell", "pm", "path", "android"],
            "应用管理服务未就绪",
            lambda t: t.startswith("package:"),
        )

    def version(self, ip, name):
        prefix = ["-s", ip + ":5555", "shell"]
        self.check()
        rc, path = self.command(prefix + ["pm", "path", name], 10)
        path = _adb_message(path)
        if rc or not path.startswith("package:"):
            _auth(path)
            if _transport(path):
                raise _Retry(_summary(path))
            if (rc in (0, 1) and not path) or "unknown package" in path.lower():
                return None
            raise _Failure("无法确认当前安装状态 " + _summary(path))
        self.check()
        rc, details = self.command(prefix + ["dumpsys", "package", name], 20)
        code = re.search(r"(?m)^\s*versionCode=(\d+)\b", details)
        label = re.search(r"(?m)^[ \t]*versionName=([^\r\n]*)", details)
        if rc or not code:
            _auth(details)
            if _transport(details):
                raise _Retry(_summary(details))
            raise _Failure("无法读取已装版本，暂停覆盖。" + _summary(details[:150]))
        return int(code.group(1)), label.group(1).strip() if label else ""

    def wait_ready(self, ip):
        budget = self.ready_timeout
        last = ""
        details = self.details.setdefault(ip, {})
        while budget > 0:
            self.check()
            details["reconnects"] = details.get("reconnects", -1) + 1
            started = time.monotonic()
            try:
                self.ready(ip, started + budget)
                return
            except _Retry as err:
                reason = str(err)
                budget -= time.monotonic() - started
                if budget <= 0:
                    last = reason
                    break
                if reason != last:
                    self.stage(
                        ip, "等待就绪", "%s，将自动复查（最多 %g 秒）" % (reason, self.ready_timeout)
                    )
                    last = reason
                # Debit only time spent checking or deliberately waiting, never
                # time another device spent occupying all transfer slots.
                delay = min(self.interval, budget)
                budget -= delay
                yield delay
        raise _Failure("就绪超时（%gs） %s" % (self.ready_timeout, last))

    def read_current(self, ip, name):
        for attempt in range(4):
            self.check()
            try:
                return self.version(ip, name)
            except _Retry as err:
                if attempt == 3:
                    raise _Failure("版本核验连接失败 " + _summary(str(err)))
                self.stage(ip, "等待重连", "核验时断线，等待重连 " + _summary(str(err)))
                yield self.interval
                yield from self.wait_ready(ip)

    def check_space(self, ip, size, record_space):
        """A lower bound only. Android also needs room for extraction and updates."""
        self.stage(ip, "安装预检", "检查 /data 可用空间")
        rc, text = self.command(["-s", ip + ":5555", *_DF], 10)
        self.check()
        text = _adb_message(text)
        _auth(text)
        # An unsupported device-side df can also return 255 with a diagnostic.
        if rc == -1 or (rc == 255 and not text) or _transport(text):
            raise _Retry(_summary(text) or f"ADB 返回 {rc}")
        available = _available_kib(text) if not rc else None
        needed = (size + 1023) // 1024
        if available is None:
            message = "可用空间未知，设备未返回可识别的 /data 容量，将由 Android 在安装时判断。"
        else:
            message = f"/data 可用 {available:,} KiB，APK 至少需要 {needed:,} KiB。"
            if available < needed:
                message = "设备存储空间不足。" + message
                record_space(message, issue=True)
                raise _Failure(message)
        record_space(message, issue=available is None)
        self.stage(ip, "安装预检", message)

    def process_package(self, ip, package, record_space):
        path, name, code, label = package
        target = "%s %s (%d)" % (name, label, code)
        submitted = 0
        preflight_retries = 0
        settling = 0
        verify_only = False
        problem = ""
        while True:
            if submitted:
                self.stage(ip, "回读版本", "核验设备端版本 " + name)
            current = yield from self.read_current(ip, name)
            self.check()
            if self.on_version is not None:
                self.on_version(ip, name, current)
            if self.check_only:
                actual = "%s (%d)" % (current[1] or "名称未知", current[0]) if current else "未安装"
                self.emit("log", ip, "目标 %s，当前 %s" % (target, actual))
            if current and current[0] == code and (not label or current[1] == label):
                if submitted:
                    self.emit("log", ip, "版本核验通过 " + target)
                    return 1
                self.emit("log", ip, "已是目标版本，跳过 " + target)
                return 0
            if submitted and settling < 2:
                settling += 1
                self.emit("log", ip, "等待系统更新版本信息，正在复核 " + name)
                yield min(self.interval, 2)
                continue
            if current and current[0] > code:
                raise _Failure("现有版本码 %d 较高，已阻止降级至 %d。" % (current[0], code))
            if current and current[0] == code:
                installed = _numeric_release(current[1])
                wanted = _numeric_release(label)
                if installed is None or wanted is None or installed == wanted:
                    raise _Failure(
                        "版本码相同，版本名无法判定先后（设备 %s，目标 %s），请人工复核。"
                        % (current[1] or "未知", label)
                    )
                if installed > wanted:
                    raise _Failure(
                        "版本码同为 %d，设备版本 %s 高于目标 %s，已阻止降级。"
                        % (code, current[1], label)
                    )
                if not submitted:
                    self.emit(
                        "log", ip, "版本码同为 %d，按版本名升级 %s → %s。" % (code, current[1], label)
                    )
            if verify_only:
                raise _Failure(
                    "安装后版本核验未通过，目标 %s，读到 %s。请复核，未重复安装。%s"
                    % (target, current, problem)
                )
            if submitted >= 4:
                raise _Failure("安装重试 3 次仍失败 " + problem)
            if path in self.files:
                try:
                    self.check_space(ip, self.files[path][0], record_space)
                except _Retry as err:
                    # Discard only this package's old classification until the next read succeeds.
                    if self.check_only and "comparisons" in self.details[ip]:
                        previous = self.details[ip]["comparisons"]
                        self.details[ip]["comparisons"] = {k: v for k, v in previous.items() if k != name}
                    reason = "安装预检连接中断 " + str(err)
                    if preflight_retries >= 3:
                        record_space(reason, issue=True)
                        raise _Failure("预检重连 3 次后仍失败。" + reason)
                    preflight_retries += 1
                    self.stage(ip, "等待重连", reason + "，重连后重新核对版本。")
                    yield self.interval
                    yield from self.wait_ready(ip)
                    continue
            if self.check_only:
                self.emit("log", ip, "待安装 " + target)
                return 1
            submitted += 1
            settling = 0
            self.stage(
                ip, "正在安装", "正在安装 %s，第 %d 次" % (target, submitted), attempt=submitted
            )
            self.check()
            if path in self.files and self.files[path] != _file_identity(path):
                raise _Failure("排队期间 APK 文件已改变，请重新选择。" + os.path.basename(path))
            if self.on_submit is not None:
                self.on_submit(ip, name)
            rc, text = self.command(["-s", ip + ":5555", "install", "-r", path], 600)
            self.check()
            text = _adb_message(text.replace(str(path), "<APK>"))
            _auth(text)
            error = _install_error(text)
            if error:
                raise _Failure(error)
            problem = _summary(text) or "退出码 %d" % rc
            if re.search(r"(?im)^\s*Success\s*$", text):
                verify_only = True
                problem = ""
                continue
            # A timeout or lost reply can leave an installation running on Android.
            # Only retry definite transport failures after checking the version again.
            if (
                not text
                or rc in (-1, 255)
                or re.search(
                    r"\b(?:timeout|timed out|closed|broken pipe|reset by peer|protocol fault|"
                    r"connection (?:reset|aborted|lost)|failed to (?:read|write))\b",
                    text,
                    re.I,
                )
            ):
                verify_only = True
            elif not rc or not _install_retryable(text):
                raise _Failure("安装未成功 " + problem)
            self.emit("log", ip, "安装连接中断，将先核验版本 " + problem)
            yield self.interval
            yield from self.wait_ready(ip)

    def process(self, ip, packages):
        self.stage(ip, "连接设备", "检查 ADB 和系统就绪状态")
        yield from self.wait_ready(ip)
        changed = 0
        errors = []
        total = len(packages)
        reports = {}
        self.details[ip]["preflight"] = ""

        def record_space(message, *, issue):
            if total > 1:
                name = package[1]
                reports[name] = (issue, f"{name} {message}")
                # The recovery journal keeps only the first 1024 characters.
                ordered = sorted(reports.values(), key=lambda item: not item[0])
                message = "；".join(text for _, text in ordered)
            self.details[ip]["preflight"] = message

        for index, package in enumerate(packages):
            self.stage(
                ip, "读取版本", "检查 %d/%d %s" % (index + 1, total, package[1]),
                attempt=0, packageIndex=index + 1, packageTotal=total,
            )
            try:
                changed += yield from self.process_package(ip, package, record_space)
            except (_Failure, OSError) as err:
                detail = "%s  %s" % (package[1], err)
                if not self.check_only:
                    raise _Failure("已完成 %d/%d 个包，失败包 %s" % (index, total, detail))
                errors.append(detail)
                self.emit("log", ip, "检查未通过 " + detail)
        if errors:
            return "fail", "检查异常 %d 个包，待安装 %d 个包。%s" % (
                len(errors),
                changed,
                "；".join(errors),
            )
        if not changed:
            return "skip", "目标版本均已存在，跳过 %d 个包" % total
        if self.check_only:
            return "ok", "待安装 %d 个包，已达标 %d 个包" % (changed, total - changed)
        return "ok", "已核验 %d 个包，其中安装 %d 个、跳过 %d 个" % (total, changed, total - changed)

    def _run_workers(self, workers):
        started = []
        try:
            for thread in workers:
                thread.start()
                started.append(thread)
        except (RuntimeError, OSError):
            self.cancel.set()
            raise
        finally:
            for thread in started:
                thread.join()

    def run(self, ips, packages, parallel=2):
        if not packages or not ips:
            raise ValueError("请提供设备和 APK")
        # Each yield gives the slot to a different device instead of sleeping in the slot.
        fresh = deque(dict.fromkeys(ips))
        self.details = {ip: {} for ip in fresh}
        delayed = []
        prefer_delayed = True
        lock = threading.Lock()
        results = {}

        def worker():
            nonlocal prefer_delayed
            while True:
                with lock:
                    if not fresh and not delayed:
                        return
                    due = delayed and (delayed[0][0] <= time.monotonic() or self.cancel.is_set())
                    # Alternate due retries and untouched devices, even with a
                    # long batch or many offline terminals.
                    if due and (prefer_delayed or not fresh):
                        _, ip, job = heappop(delayed)
                        prefer_delayed = False
                        delay = 0
                    elif fresh:
                        ip = fresh.popleft()
                        job = self.process(ip, packages)
                        prefer_delayed = True
                        delay = 0
                    else:
                        delay = max(0.0001, delayed[0][0] - time.monotonic())
                if delay > 0:
                    self.cancel.wait(delay)
                    continue
                try:
                    self.check()
                    seconds = next(job)
                except StopIteration as done:
                    outcome = done.value
                except _Stopped:
                    outcome = (
                        "cancel",
                        "已停止只读检查" if self.check_only else "已停止，已提交的安装请复核设备版本",
                    )
                except (_Failure, OSError) as err:
                    outcome = ("fail", str(err))
                except Exception as err:
                    # Isolate an individual device error and retain the type and reason.
                    outcome = ("fail", "单台处理异常 %s: %s" % (type(err).__name__, err))
                else:
                    with lock:
                        heappush(delayed, (time.monotonic() + seconds, ip, job))
                    continue
                with lock:
                    results[ip] = outcome
                    self.emit(outcome[0], ip, outcome[1])

        workers = [
            threading.Thread(target=worker, daemon=True)
            for _ in range(max(1, min(3, int(parallel), len(fresh))))
        ]
        self._run_workers(workers)
        return results
