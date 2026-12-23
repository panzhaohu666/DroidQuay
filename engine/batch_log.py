"""One execution log, device summary and optional re-import list per batch."""

import os
import threading
import time


def _report_line(text):
    return " ".join(str(text).replace("\0", "").splitlines()).strip()


def _report_row(fields):
    # Quote every column. Excel still interprets formulas in quoted values.
    cells = []
    for field in fields:
        value = _report_line(field).lstrip("\ufeff \t")
        if value.startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
            value = "'" + value
        cells.append('"' + value.replace('"', '""') + '"')
    return ",".join(cells) + "\r\n"


class BatchReport:
    def __init__(self, directory, ips, check_only, warn, task=""):
        self._warn = warn
        self._lock = threading.Lock()
        self._closed = False
        self._stream = None
        self._base = ""
        self.paths = {"log": "", "csv": "", "retry": ""}
        self._started = time.monotonic()
        self._start_text = time.strftime("%Y-%m-%d %H:%M:%S")
        self._mode = task or ("仅检查" if check_only else "安装")
        self._names = {
            "ok": "待安装" if check_only else "成功",
            "skip": "已达标",
            "fail": "失败",
            "cancel": "已停止",
            "abort": "未完成",
        }
        self._ips = tuple(dict.fromkeys(ips))
        self._results = {}
        self._first = {}
        self._latest = {}
        self._abort = "未记录最终结果，请核对设备。"
        self._packages = ""
        try:
            directory = os.path.abspath(directory)
            os.makedirs(directory, exist_ok=True)
            prefix = task or ("check" if check_only else "install")
            stem = "%s_%s_%d_%09d" % (
                prefix,
                time.strftime("%Y%m%d_%H%M%S"),
                os.getpid(),
                time.time_ns() % 1000000000,
            )
            for n in range(100):
                base = os.path.join(directory, stem + ("_%d" % n if n else ""))
                if os.path.exists(base + ".csv") or os.path.exists(base + "_retry.txt"):
                    continue
                try:
                    stream = open(base + ".log", "x", encoding="utf-8", errors="replace")
                except FileExistsError:
                    continue
                self._base = base
                self._stream = stream
                self.paths["log"] = base + ".log"
                break
            if not self._base:
                raise FileExistsError("批次文件重名")
        except (OSError, ValueError) as exc:
            self._warn("无法创建报告，请保留界面结果。" + str(exc))
        self.log("log", "", "%s，共 %d 台" % (self._mode, len(self._ips)))

    def set_packages(self, packages):
        with self._lock:
            self._packages = "；".join(
                "%s %s (%s)" % (name, label or "版本码", code) for path, name, code, label in packages
            )

    def observed(self, ip, package, version):
        entry = (
            package
            + " "
            + ("%s (%d)" % (version[1] or "名称未知", version[0]) if version else "未安装")
        )
        with self._lock:
            self._first.setdefault(ip, {}).setdefault(package, entry)
            self._latest.setdefault(ip, {})[package] = entry

    def _close_stream(self):
        stream, self._stream = self._stream, None
        if stream:
            try:
                stream.close()
            except OSError as exc:
                self.paths["log"] = ""
                self._warn("日志可能不完整。" + str(exc))

    def log(self, kind, ip, message):
        with self._lock:
            if self._closed:
                return
            message = _report_line(message)
            timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
            if ip and kind in self._names:
                self._results[ip] = (kind, message, timestamp)
            elif kind == "abort":
                self._abort = message
            if self._stream:
                try:
                    self._stream.write("%s %s %s %s\n" % (timestamp, ip, kind, message))
                    self._stream.flush()
                except OSError as exc:
                    self.paths["log"] = ""
                    self._close_stream()
                    self._warn("流水日志写入失败。" + str(exc))

    def _rows(self, duration):
        yield _report_row(
            (
                "开始时间",
                "任务",
                "IP",
                "结果",
                "首次读取版本",
                "目标包及版本",
                "末次读取版本",
                "记录时间",
                "批次耗时(秒)",
                "详情",
            )
        )
        for ip in self._ips:
            kind, message, at = self._results.get(ip, ("abort", self._abort, ""))
            yield _report_row(
                (
                    self._start_text,
                    self._mode,
                    ip,
                    self._names[kind],
                    "；".join(self._first.get(ip, {}).values()),
                    self._packages,
                    "；".join(self._latest.get(ip, {}).values()),
                    at,
                    duration,
                    message,
                )
            )

    def _export(self, key, suffix, encoding, lines):
        path = self._base + suffix
        try:
            with open(path, "x", encoding=encoding, errors="replace", newline="") as out:
                out.writelines(lines)
            self.paths[key] = path
        except OSError as exc:
            label = "结果表" if key == "csv" else "重试名单"
            self._warn(label + "保存失败，请以界面记录为准。" + str(exc))

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self._close_stream()
                if self._base:
                    elapsed = "%.2f" % (time.monotonic() - self._started)
                    self._export("csv", ".csv", "utf-8-sig", self._rows(elapsed))
                    retry = [
                        ip for ip in self._ips if self._results.get(ip, ("",))[0] in ("fail", "cancel")
                    ]
                    if retry:
                        self._export("retry", "_retry.txt", "utf-8", (ip + "\r\n" for ip in retry))
            return dict(self.paths)
