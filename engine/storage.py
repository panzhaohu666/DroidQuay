"""Device registry and local preferences. No connections on startup."""

import csv
import io
import json
import os
import re
import time
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

from .operations import _ops_targets
from .xlsx import IP_HEADERS, read_xlsx

# is_private also covers special-purpose addresses outside RFC 1918.
_DEVICE_NETWORKS = (
    IPv4Network("10.0.0.0/8"),
    IPv4Network("172.16.0.0/12"),
    IPv4Network("192.168.0.0/16"),
)


def line(value, limit=80):
    if (
        not isinstance(value, str)
        or len(value) > limit
        or any(ord(c) < 32 for c in value)
    ):
        raise ValueError("名称过长或含有无效字符。")
    return value.strip()


def device_rows(text, group):
    if not isinstance(text, str) or len(text) > 512000:
        raise ValueError("请分批导入，单次文本不超过 500 KB。")
    text = text.strip().lstrip("\ufeff").strip()
    entries = {}
    if text.lower().startswith("ip,"):
        items = csv.DictReader(io.StringIO(text), strict=True)
        if items.fieldnames[1:] not in (["名称"], ["名称", "分组"]):
            raise ValueError("CSV 首行应为 IP,名称,分组。")
        for row in items:
            if None in row or None in row.values():
                raise ValueError(f"CSV 第 {items.line_num} 行列数与表头不一致。")
            ip = _ops_targets([row[items.fieldnames[0]]])[0]
            entries[ip] = (
                line(row.get("名称", "")),
                line(row.get("分组", "") or group),
            )
    else:
        for ip in _ops_targets(re.split(r"[\s,，;；、]+", text)):
            entries[ip] = ("", group)
    if not entries:
        raise ValueError("请输入设备 IP。")
    for ip in entries:
        address = IPv4Address(ip)
        if not any(address in network for network in _DEVICE_NETWORKS):
            raise ValueError(
                f"{ip} 不在允许的私网范围内，本批未添加。"
                "仅支持 10.0.0.0/8、172.16.0.0/12 和 192.168.0.0/16。"
            )
    return [{"ip": ip, "name": n, "group": g} for ip, (n, g) in entries.items()]


def read_list(path):
    file = Path(path)
    suffix = file.suffix.lower()
    if suffix not in (".csv", ".txt", ".xls", ".xlsx"):
        raise ValueError("请选择 500 KB 以内的 TXT、CSV、XLS 或 XLSX 名单。")
    with file.open("rb") as source:
        data = source.read(512001)
    if len(data) > 512000:
        raise ValueError("设备名单不能超过 500 KB。")
    if suffix == ".xlsx":
        return read_xlsx(data)
    if suffix == ".xls":
        import xlrd

        book = xlrd.open_workbook(
            file_contents=data, logfile=io.StringIO(), on_demand=True
        )
        try:
            sheet = book.sheet_by_index(0)
            if sheet.ncols < 3:
                raise ValueError("XLS 的第一张表需要在第三列填写设备地址。")
            addresses = [str(v).strip() for v in sheet.col_values(2) if str(v).strip()]
            if addresses and addresses[0].lower() in IP_HEADERS:
                addresses.pop(0)
            return "\n".join(_ops_targets(addresses))
        finally:
            book.release_resources()
    return data.decode(
        "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    )


def settings(values):
    s = {}
    for key, allowed, default in (
        ("parallel", (1, 2, 3), 2),
        ("quality", ("low", "standard", "high"), "standard"),
        ("theme", ("light", "dark"), "light"),
        ("rememberApks", (True, False), False),
    ):
        value = values.get(key, default)
        if value not in allowed or type(value) is not type(default):
            raise ValueError("不支持的设置值。")
        s[key] = value
    for k in ("output", "adb", "scrcpy"):
        name = line(values.get(k, ""), 2048)
        if name:
            p = Path(name)
            if not p.is_absolute() or str(p).startswith("\\\\"):
                raise ValueError("请选择本机的绝对路径。")
            if k == "output":
                if p.exists() and not p.is_dir():
                    raise ValueError("输出路径不是文件夹。")
            elif not p.is_file() or p.name.lower() != k + ".exe":
                raise ValueError("请选择正确的 " + k + ".exe 文件。")
        s[k] = name
    return s


class Registry:
    def __init__(self, root, demo):
        self.root = Path(root)
        self.file = self.root / "workspace.json"
        self.demo = demo
        self.prefs = settings({"output": str(self.root / "Exports")})
        self.devices = {}
        self.history = []
        self.recent = []
        if demo:
            groups = ["一号楼", "二号楼", "公共区域"]
            for i in range(1, 13):
                ip = f"192.0.2.{i + 10}"
                self.devices[ip] = dict(
                    ip=ip,
                    name=f"{['东侧', '西侧', '北侧'][(i - 1) // 4]}展示屏 {i:02}",
                    group=groups[(i - 1) // 4],
                    model="A12 Panel" if i % 3 else "Tab S",
                    android="12" if i % 3 else "13",
                    space=f"{10 + i}.2 GiB",
                    seen=time.time() - i * 13,
                    online=i not in (4, 9),
                    version="2.3.0 (23)",
                )
        elif self.file.exists():
            data = json.loads(self.file.read_text("utf8"))
            self.prefs.update(data["settings"])
            self.devices = {r["ip"]: r for r in data["devices"]}
            self.history = data["history"][:30]
            if self.prefs["rememberApks"]:
                self.recent = data.get("recent", [])[:12]

    def save(self):
        if self.demo:
            raise ValueError("演示模式不会写入本机数据。")
        self.root.mkdir(exist_ok=True, parents=True)
        data = dict(
            devices=list(self.devices.values()),
            settings=self.prefs,
            history=self.history[:30],
            recent=self.recent if self.prefs["rememberApks"] else [],
        )
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
        os.replace(tmp, self.file)
