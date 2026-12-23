"""Read device lists from the first worksheet without Excel or formula evaluation."""

import csv
import io
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib

from .operations import _ops_targets

IP_HEADERS = {"ip", "ip地址", "终端ip", "设备ip", "设备ip地址", "终端ip地址"}


def _xml(archive, path):
    text = archive.read(path).decode("utf-8-sig")
    if "<!DOCTYPE" in text or "\x00" in text:
        raise ValueError("XLSX 包含不支持的 XML 声明或编码。")
    return ET.fromstring(text)


def _first_sheet(archive):
    # Workbook order is authoritative, even if the first sheet is sheet2.xml.
    book = _xml(archive, "xl/workbook.xml")
    sheet = book.find("{*}sheets/{*}sheet")
    if sheet is None:
        raise ValueError("XLSX 没有工作表。")
    key = next((v for k, v in sheet.attrib.items() if k.endswith("}id")), None)
    rels = _xml(archive, "xl/_rels/workbook.xml.rels")
    links = [r for r in rels if key and r.get("Id") == key]
    if len(links) != 1 or links[0].get("TargetMode", "Internal") != "Internal":
        raise ValueError("XLSX 第一个工作表的引用无效，不支持外部链接。")
    target = links[0].get("Target", "").removeprefix("/xl/")
    if not re.fullmatch(r"worksheets/[\w.-]+\.xml", target):
        raise ValueError("XLSX 第一个工作表的位置无效。")
    root = _xml(archive, "xl/" + target)
    rows = root.find("{*}sheetData")
    if rows is None:
        raise ValueError("XLSX 第一张工作表缺少数据区域。")
    return rows


def _string(node):
    # Include rich-text runs, excluding phonetic annotations.
    return "".join(
        t.text or "" for t in node.findall("{*}t") + node.findall("{*}r/{*}t")
    )


def _cell(cell, strings, number):
    if cell.find("{*}f") is not None:
        raise ValueError(f"XLSX 第 {number} 行含公式，请先粘贴为值。")
    if cell.get("t") == "inlineStr":
        value = cell.find("{*}is")
        return _string(value).strip() if value is not None else ""
    value = cell.findtext("{*}v", "").strip()
    if cell.get("t") == "s":
        if not re.fullmatch(r"[0-9]{1,9}", value) or int(value) >= len(strings):
            raise ValueError(f"XLSX 第 {number} 行共享文本索引无效。")
        value = strings[int(value)].strip()
    return value


def _rows(archive):
    strings = []
    if "xl/sharedStrings.xml" in archive.namelist():
        shared = _xml(archive, "xl/sharedStrings.xml")
        strings = [_string(node) for node in shared.findall("{*}si")]
    for index, row in enumerate(_first_sheet(archive).findall("{*}row"), 1):
        number = row.get("r", str(index))
        values = {}
        for cell in row.findall("{*}c"):
            ref = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", cell.get("r", ""))
            if not ref or ref[2] != number or ref[1] in values:
                raise ValueError(f"XLSX 第 {number} 行单元格位置无效或重复。")
            values[ref[1]] = _cell(cell, strings, number)
        if any(values.values()):
            yield number, values


def _list(rows):
    first = True
    column, name, group = "C", None, None
    devices = {}
    for number, row in rows:
        if first:
            first = False
            ips = [key for key, v in row.items() if v.lower() in IP_HEADERS]
            if ips:
                names = [key for key, v in row.items() if v == "名称"]
                groups = [key for key, v in row.items() if v == "分组"]
                if max(len(ips), len(names), len(groups)) > 1:
                    raise ValueError("XLSX 地址、名称或分组表头重复。")
                column = ips[0]
                name = names[0] if names else None
                group = groups[0] if groups else None
                continue
        try:
            ip = _ops_targets([row.get(column, "")])[0]
        except ValueError as exc:
            raise ValueError(
                f"XLSX 第 {number} 行 {column} 列缺少有效的 IPv4 地址。"
            ) from exc
        label, section = row.get(name, ""), row.get(group, "")
        if any(len(s) > 80 or any(ord(c) < 32 for c in s) for s in (label, section)):
            raise ValueError(f"XLSX 第 {number} 行名称或分组过长或含无效字符。")
        devices[ip] = (label, section)
        if len(devices) > 1000:
            raise ValueError("工作区最多保存 1000 台设备，请分批整理名单。")
    if not devices:
        raise ValueError(
            "XLSX 第一张表没有可用设备，请提供 IP 表头或在第三列填写地址。"
        )
    if not (name or group):
        return "\n".join(devices)
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["IP", "名称", "分组"])
    for ip, pair in devices.items():
        writer.writerow([ip, *pair])
    return output.getvalue().rstrip("\n")


def read_xlsx(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            items = archive.infolist()
            if (
                len(items) > 256
                or sum(item.file_size for item in items) > 8 * 1024 * 1024
            ):
                raise ValueError("XLSX 最多支持 256 个文件，展开后合计不超过 8 MiB。")
            if len(set(archive.namelist())) != len(items):
                raise ValueError("XLSX 包含重复文件。")
            return _list(_rows(archive))
    except (
        KeyError,
        OSError,
        EOFError,
        UnicodeError,
        RuntimeError,
        ET.ParseError,
        zipfile.BadZipFile,
        zlib.error,
    ) as exc:
        raise ValueError(
            "无法读取 XLSX，请检查文件是否完整、未加密且格式正确。"
        ) from exc
