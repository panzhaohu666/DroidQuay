"""One local, append-only journal for interrupted installations. No device access."""

import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import time

from .archives import _local
from .operations import _ops_targets


_FORMAT = "DroidQuay.install/1"
_TEXT = ("stage", "beforeVersion", "afterVersion", "version", "preflight")
_COUNTS = ("installAttempts", "packageIndex", "packageTotal", "reconnects")
_UNKNOWN = "程序异常退出，结果待核实。请先使用「只查版本与空间」，再决定是否重试。"


def _stamp(value):
    if type(value) not in (int, float) or not 0 <= value < 253402214400 or not math.isfinite(value):
        raise ValueError("安装恢复记录时间无效。")
    return value


def _text(value):
    if not isinstance(value, str):
        raise ValueError("安装恢复记录字段错误。")
    # ADB diagnostics and file errors can contain the full local APK path.
    if re.search(r"\.apk\b", value, re.I) or "\\" in value:
        return "记录含文件路径，详情已省略。"
    return value[:1024]


def _terminal(row):
    if not isinstance(row, dict) or row.get("state") not in ("ok", "fail", "skip", "cancel"):
        raise ValueError("仅记录已结束的设备任务。")
    data = row.get("data", {})
    if not isinstance(data, dict):
        raise ValueError("安装恢复记录内容无效。")
    fields = {k: _text(data[k]) for k in _TEXT if k in data}
    for key in _COUNTS:
        if key in data:
            if type(data[key]) is not int or data[key] < 0:
                raise ValueError("安装恢复记录计数无效。")
            fields[key] = data[key]
    return dict(
        state=row["state"],
        message=_text(row.get("message", "")),
        start=_stamp(row.get("start")),
        end=_stamp(row.get("end")),
        data=fields,
    )


def _header(record):
    if not isinstance(record, dict) or record.get("format") != _FORMAT:
        raise ValueError("无法识别安装恢复记录。")
    key, ips = record.get("id"), record.get("ips")
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key):
        raise ValueError("安装恢复记录任务编号无效。")
    if not isinstance(ips, list) or len(ips) > 1000 or _ops_targets(ips) != ips:
        raise ValueError("安装恢复记录设备清单无效。")
    return dict(
        format=_FORMAT,
        id=key,
        start=_stamp(record.get("start")),
        ips=ips,
        target=_text(record.get("target", "")),
    )


def _write(stream, record):
    data = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf8") + b"\n"
    stream.write(data)
    stream.flush()
    os.fsync(stream.fileno())


def _identity(stream):
    info = os.fstat(stream.fileno())
    return info.st_dev, info.st_ino, info.st_size


class InstallJournal:
    def __init__(self, root):
        self.path = Path(root) / "active-install.jsonl"
        self._owned = None
        self._modified = None
        self._pending = set()

    def begin(self, job):
        if job.get("action") != "install":
            raise ValueError("仅支持恢复安装任务。")
        record = _header(
            dict(
                format=_FORMAT,
                id=job["id"],
                start=job["start"],
                target=job.get("target", ""),
                ips=list(job["rows"]),
            )
        )
        root = self.path.parent
        try:
            _local(root)
        except FileNotFoundError:
            root.mkdir(parents=True, exist_ok=True)
            _local(root)
        # Publish a complete header without ever replacing another batch's record.
        fd, tmp = tempfile.mkstemp(prefix=".install-", dir=root)
        try:
            with os.fdopen(fd, "wb") as stream:
                _write(stream, record)
                identity = _identity(stream)
            if os.name == "nt":
                os.rename(tmp, self.path)
            else:
                os.link(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)
        self._modified = self.path.stat().st_mtime_ns
        self._owned = identity
        self._pending = set(record["ips"])

    def _open(self, mode):
        info = _local(self.path).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("安装恢复记录必须是普通文件。")
        return self.path.open(mode)

    def _verify(self, stream):
        if (
            self._owned != _identity(stream)
            or self._modified != os.fstat(stream.fileno()).st_mtime_ns
        ):
            raise ValueError("安装恢复记录已被替换或修改，已保留原文件。")

    def append(self, ip, row):
        if ip not in self._pending:
            raise ValueError("设备不在本批待记录的名单中。")
        record = dict(ip=ip, row=_terminal(row))
        with self._open("r+b") as stream:
            self._verify(stream)
            stream.seek(0, os.SEEK_END)
            _write(stream, record)
            self._owned = _identity(stream)
        # On Windows the last-write time may only settle when the writer closes.
        self._modified = self.path.stat().st_mtime_ns
        self._pending.remove(ip)

    def recover(self):
        self._owned = None
        self._pending.clear()
        try:
            stream = self._open("rb")
        except FileNotFoundError:
            return None
        with stream:
            identity = _identity(stream)
            modified = os.fstat(stream.fileno()).st_mtime_ns
            if identity[2] > 32 * 1024 * 1024:
                raise ValueError("安装恢复记录过大。")
            line = stream.readline()
            if not line.endswith(b"\n"):
                raise ValueError("安装恢复记录表头不完整。")
            header = _header(json.loads(line))
            rows = dict.fromkeys(header["ips"])
            for line in stream:
                if not line.endswith(b"\n"):
                    break  # A crash can leave the final UTF-8 character incomplete.
                item = json.loads(line)
                ip = item.get("ip") if isinstance(item, dict) else None
                if not isinstance(ip, str) or ip not in rows or rows[ip] is not None:
                    raise ValueError("安装恢复记录含未知或重复的设备。")
                rows[ip] = _terminal(item.get("row"))
            if _identity(stream) != identity or os.fstat(stream.fileno()).st_mtime_ns != modified:
                raise ValueError("读取期间安装恢复记录发生变更。")
        start = header["start"]
        end = max(time.time(), start)
        for ip, row in rows.items():
            if row is None:
                rows[ip] = dict(
                    state="fail", start=start, end=end, message=_UNKNOWN, data=dict(stage="待核实")
                )
        self._owned = identity
        self._modified = modified
        return dict(
            id=header["id"],
            action="install",
            title="安装应用",
            target=header["target"],
            start=start,
            end=end,
            rows=rows,
            recovered=True,
        )

    def finish(self):
        if self._owned is None:
            return
        with self._open("rb") as stream:
            self._verify(stream)
        self.path.unlink()
        self._owned = None
        self._pending.clear()
