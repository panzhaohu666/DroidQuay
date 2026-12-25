"""Batch actions for an explicit list of managed devices."""

import os
import re
import struct
import subprocess
import tempfile
import threading
import time
import zlib
from collections import deque

from . import app_logs
from .app_actions import run_app_action
from .install_core import (
    Installation,
    _adb_message,
    _auth,
    _Failure,
    _Retry,
    _Stopped,
    _summary,
    _transport,
)


def _ops_png(data):
    """Reject incomplete screenshots before exposing them in the output folder."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    pos = 8
    length_read = 0
    decoder = zlib.decompressobj()
    while pos + 12 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + length
        if (
            end + 4 > len(data)
            or zlib.crc32(memoryview(data)[pos + 4 : end]) != struct.unpack_from(">I", data, end)[0]
        ):
            return False
        if pos == 8:
            if kind != b"IHDR" or length != 13:
                return False
            width, height, depth, color, compression, filter_mode, interlace = struct.unpack_from(
                ">IIBBBBB", data, pos + 8
            )
            channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
            if (
                not width
                or not height
                or not channels
                or depth not in (1, 2, 4, 8, 16)
                or compression
                or filter_mode
                or interlace
            ):
                return False
            # Android screencap writes non-interlaced data, one filter byte per row.
            row_size = 1 + (width * channels * depth + 7) // 8
            total = row_size * height
            if total > 256 * 1024 * 1024:
                return False
        elif kind == b"IHDR":
            return False
        elif kind == b"IDAT" and length:
            try:
                for offset in range(pos + 8, end, 65536):
                    block = memoryview(data)[offset : min(offset + 65536, end)]
                    while block:
                        decoded = decoder.decompress(block, 262144)
                        if any(b > 4 for b in decoded[(-length_read) % row_size :: row_size]):
                            return False
                        length_read += len(decoded)
                        if length_read > total or decoder.unused_data:
                            return False
                        block = decoder.unconsumed_tail
            except zlib.error:
                return False
        elif kind == b"IEND":
            return decoder.eof and length_read == total and not length and end + 4 == len(data)
        pos = end + 4
    return False


def _ops_targets(ips):
    targets = {}
    if isinstance(ips, str):
        ips = [ips]
    for address in ips:
        if not isinstance(address, str):
            raise ValueError("终端 IP 必须是文本。")
        ip = address.strip()
        if ip.endswith(":5555"):
            ip = ip[:-5]
        fields = ip.split(".")
        if (
            len(fields) != 4
            or any(not re.fullmatch(r"0|[1-9][0-9]{0,2}", s) or int(s) > 255 for s in fields)
            or not 1 <= int(fields[0]) < 224
        ):
            raise ValueError("请核对终端 IPv4 地址，未启动任务。")
        targets[ip] = None
    if not targets:
        raise ValueError("请先选择设备。")
    return list(targets)


class DeviceOps(Installation):
    """One action per device. Call reboot only after confirmation in the GUI."""

    limits = {"ping": 20, "health": 5, "screenshot": 5, "logs": 3, "appLogs": 3, "reboot": 3}
    _max_output = 64 * 1024 * 1024

    def __init__(self, adb, output_dir, emit, cancel):
        super().__init__(adb, emit, cancel, interval=3, ready_timeout=18)
        self.output_dir = os.path.abspath(output_dir)
        self.recovery_timeout = 180
        self.restart_package = None
        self.log_package = None
        self.log_mode = None

    def run(self, action, ips, parallel):
        if action not in self.limits:
            raise ValueError("未知设备任务")
        if action == "appLogs":
            app_logs.validate(self.log_package, self.log_mode)
        todo = deque(_ops_targets(ips))
        self.details = {ip: {} for ip in todo}
        count = max(1, min(int(parallel), len(todo), self.limits[action]))
        results = {}
        lock = threading.Lock()

        def worker():
            while True:
                with lock:
                    if not todo:
                        return
                    ip = todo.popleft()
                try:
                    self.check()
                    message = self._perform(action, ip)
                    status = "ok"
                except _Stopped:
                    status = "cancel"
                    message = (
                        "检查已停止。如已提交重启，请在终端核实，不要立即重复重启。"
                        if action == "reboot"
                        else "操作已停止。"
                    )
                except (_Failure, OSError, ValueError) as exc:
                    status, message = "fail", str(exc)
                except Exception as exc:
                    status, message = "fail", "单台处理异常 %s %s" % (type(exc).__name__, exc)
                with lock:
                    results[ip] = status, message
                    self.emit(status, ip, message)

        workers = [threading.Thread(target=worker, daemon=True) for _ in range(count)]
        self._run_workers(workers)
        return results

    def _perform(self, action, ip):
        if action == "ping":
            self.stage(ip, "网络检测", "等待目标设备回应")
            return self._ping(ip)
        self.stage(ip, "连接设备", "检查 ADB 和系统就绪状态")
        for delay in self.wait_ready(ip):
            self.cancel.wait(delay)
            self.check()
        self.check()
        if action == "reboot":
            if self.restart_package:
                return self._reboot_and_launch(ip)
            return self._reboot(ip)
        if action == "health":
            return self._health(ip)
        if action == "appLogs":
            return app_logs.capture(self, ip, self.log_package, self.log_mode)
        return self._capture(ip, action)

    def _read_output(self, args, timeout):
        """Separate stderr from binary data. Limit memory and cancel only our client."""
        self.check()
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            with subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ) as proc:
                deadline = time.monotonic() + timeout
                while proc.poll() is None:
                    left = deadline - time.monotonic()
                    if self.cancel.is_set() or left <= 0:
                        proc.kill()
                        proc.wait()
                        self.check()
                        raise _Failure("操作超时，已停止本次传输。")
                    self.cancel.wait(min(0.12, left))
                self.check()
                out.seek(0)
                err.seek(0)
                data = out.read(self._max_output + 1)
                if len(data) > self._max_output:
                    raise _Failure("输出超过 64 MiB，未保存不完整的文件。")
                return proc.returncode, data, err.read(2048)

    def _ping(self, ip):
        exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "PING.EXE")
        started = time.monotonic()
        rc, out, err = self._read_output([exe, "-4", "-n", "1", "-w", "1800", ip], 4)
        # Localized Windows ping may return code 0 for an ICMP unreachable error.
        reply = next(
            (
                s
                for s in out.decode("ascii", "ignore").splitlines()
                if re.search(r"(?<![\d.])" + re.escape(ip) + r"(?![\d.])", s)
                and re.search(r"\bTTL\s*=\s*\d+", s, re.I)
            ),
            None,
        )
        if rc or not reply:
            raise _Failure("未收到目标设备的 Ping 回应，设备也可能禁用了 ICMP。")
        latency = re.search(r"([=<])\s*(\d+)\s*ms\b", reply, re.I)
        if latency:
            return "Ping 可达，往返%s%s ms。" % latency.groups()
        return "Ping 可达，检查用时 %.2f 秒。" % (time.monotonic() - started)

    def _save(self, category, ip, suffix, data):
        self.check()
        folder = os.path.join(self.output_dir, time.strftime("%Y-%m-%d"), category)
        os.makedirs(folder, exist_ok=True)
        stem = "%s_%s_%09d" % (ip, time.strftime("%H%M%S"), time.time_ns() % 1000000000)
        fd, temp_path = tempfile.mkstemp(dir=folder, prefix="." + stem, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            self.check()
            for counter in range(1000):
                destination = os.path.join(
                    folder, stem + ("_%d" % counter if counter else "") + suffix
                )
                if os.path.exists(destination):
                    continue
                try:
                    # Windows rename fails on a destination collision.
                    os.rename(temp_path, destination)
                except FileExistsError:
                    continue
                return destination
            raise _Failure("文件重名，请选择其他输出目录。")
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)

    def _capture(self, ip, action):
        image = action == "screenshot"
        task = "截图" if image else "设备日志"
        self.stage(ip, "获取" + task, "正在获取" + task)
        tail = (
            ["exec-out", "screencap", "-p"]
            if image
            else ["logcat", "-d", "-t", "2000", "-v", "threadtime"]
        )
        rc, data, err = self._read_output([self.adb_path, "-s", ip + ":5555"] + tail, 45)
        detail = _adb_message(err.decode("utf-8", "replace"))
        if rc or (detail and _transport(detail)):
            _auth(detail)
            raise _Failure(task + "获取失败 " + (_summary(detail) or "退出码 %d" % rc))
        if image:
            if not _ops_png(data):
                raise _Failure("PNG 截图为空、不完整或校验失败，未保存。")
            suffix = ".png"
        else:
            text = data.decode("utf-8", "replace")
            if not re.search(r"(?m)^\s*(?:\d{4}-)?\d\d-\d\d\s+\d\d:\d\d:\d\d\.\d+", text):
                raise _Failure("未读到有效的 logcat 日志，请检查调试权限。")
            suffix = ".txt"
            data = text.encode("utf-8-sig")
        path = self._save(task, ip, suffix, data)
        self.details[ip]["path"] = path
        return task + "已保存 " + path

    def _health(self, ip):
        # ADB readiness was confirmed before querying properties or saving the report.
        self.stage(ip, "设备体检", "读取机型、系统与可用空间", reachable=True)
        details = ["ADB 在线，系统已启动"]
        errors = []
        serial = ip + ":5555"
        for field, label, key in [
            ("model", "型号", "ro.product.model"),
            ("android", "Android", "ro.build.version.release"),
            ("sdk", "SDK", "ro.build.version.sdk"),
            ("abi", "架构", "ro.product.cpu.abi"),
        ]:
            rc, value = self.command(["-s", serial, "shell", "getprop", key], 8)
            value = _adb_message(value)
            if rc or not value or "\n" in value or value.lower().startswith(("error:", "adb:")):
                errors.append(label)
            else:
                self.details[ip][field] = _summary(value)[:128]
                details.append(label + " " + self.details[ip][field])
        rc, df = self.command(["-s", serial, "shell", "df", "-k", "/data"], 10)
        # Android toybox commonly wraps a long filesystem name onto its own line.
        available = re.search(
            r"(?m)(?:^|[ \t])\d+[ \t]+\d+[ \t]+(\d+)[ \t]+\d+%[ \t]+/\S*[ \t]*\r?$", df
        )
        if rc or not available:
            errors.append("可用空间")
        else:
            self.details[ip]["space"] = "%.2f GiB" % (int(available.group(1)) / 1048576.0)
            details.append("数据分区可用空间 " + self.details[ip]["space"])
        if errors:
            details.append("无法读取 " + "、".join(errors))
        body = "设备 %s\r\n时间 %s\r\n%s\r\n" % (
            ip,
            time.strftime("%Y-%m-%d %H:%M:%S"),
            "\r\n".join(details),
        )
        path = self._save("设备体检", ip, ".txt", body.encode("utf-8-sig"))
        self.details[ip]["path"] = path
        summary = "，".join(details) + "。" + path
        if errors:
            raise _Failure("体检未完成。" + summary)
        return summary

    def _boot_marker(self, ip, deadline):
        prefix = ["-s", ip + ":5555", "shell", "cat"]

        def read(filename):
            left = deadline - time.monotonic()
            if left <= 0:
                return ""
            rc, value = self.command(prefix + [filename], min(5, left))
            return _adb_message(value).strip() if not rc else ""

        boot = read("/proc/sys/kernel/random/boot_id")
        if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", boot):
            boot = ""
        uptime = re.match(r"^([0-9]+(?:\.[0-9]+)?)(?:\s|$)", read("/proc/uptime"))
        return boot.lower(), float(uptime.group(1)) if uptime else None

    def _reboot_and_launch(self, ip):
        options = {"package": self.restart_package}
        self.stage(ip, "重启前检查", "正在核对第三方应用，未确认前不会重启。")
        try:
            _, expected = run_app_action(self, ip, "appPlan", options)
        except (_Failure, OSError) as exc:
            raise _Failure(f"应用预检失败，未重启。{exc}") from exc
        self._reboot(ip)
        self.stage(ip, "重启后启动", "已确认重启，正在复核应用和用户。")
        options["expected"] = {ip: expected}
        try:
            message, data = run_app_action(self, ip, "launch", options)
        except (_Failure, OSError) as exc:
            raise _Failure(f"已重启，未确认指定应用启动。{exc}") from exc
        self.details[ip].update(data)
        return "已重启，" + message

    def _reboot(self, ip):
        before, old_uptime = self._boot_marker(ip, time.monotonic() + 10)
        if not before and old_uptime is None:
            raise _Failure("无法读取启动标识和开机时长，不能确认重启结果，未发送重启。")
        self.check()
        self.stage(ip, "重启设备", "正在提交重启，仅提交一次。")
        rc, reply = self.command(["-s", ip + ":5555", "reboot"], 12)
        reply = _adb_message(reply)
        _auth(reply)
        if (rc or reply) and re.search(
            r"permission denied|not permitted|denied|not allowed|forbidden", reply, re.I
        ):
            raise _Failure("设备拒绝重启 " + _summary(reply))
        if rc and rc not in (-1, 255) and not _transport(reply):
            raise _Failure("重启指令未成功 " + (_summary(reply) or "退出码 %d" % rc))
        self.stage(ip, "等待恢复", "等待设备重新启动并核对启动标识。")
        deadline = time.monotonic() + self.recovery_timeout
        offline = False
        while time.monotonic() < deadline:
            self.cancel.wait(min(self.interval, max(0, deadline - time.monotonic())))
            self.check()
            if time.monotonic() >= deadline:
                break
            try:
                self.ready(ip, deadline)
            except _Retry:
                if not offline:
                    self.emit("log", ip, "设备暂时离线或系统启动中，等待恢复。")
                    offline = True
                continue
            after, new_uptime = self._boot_marker(ip, deadline)
            if before and after:
                if before != after:
                    return "已确认重启，ADB、系统与应用管理服务均已恢复。"
            elif old_uptime is not None and new_uptime is not None and new_uptime < old_uptime:
                return "已通过开机时长确认重启，系统与 ADB 均已恢复。"
        raise _Failure(
            "未在 %g 秒内确认重启及恢复，请核对设备状态，未重复提交。" % self.recovery_timeout
        )
