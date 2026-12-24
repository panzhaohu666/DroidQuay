"""Read-only access to local device reports. Never dispatch a task on import."""

import csv
from datetime import datetime
import heapq
import io
from pathlib import Path
import stat

from .operations import _ops_targets


_MAX_SIZE = 8 * 1024 * 1024
_V1 = ("任务", "开始时间", "IP", "结果", "目标", "读取版本", "耗时(秒)", "详情")
_V11 = _V1 + ("安装前版本", "安装后回读版本", "安装尝试次数", "失败详情")
_CURRENT = _V11 + ("安装预检", "重连次数")
_BATCH = (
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
_RESULTS = {"待安装", "已达标", "成功", "失败", "已停止"}
PARTIAL_PANEL = "部分未知"
NEEDS_REVIEW = {"失败", "已停止", PARTIAL_PANEL}


def _local(value):
    if not isinstance(value, (str, Path)):
        raise ValueError("请选择本机 CSV 报告。")
    path = Path(value)
    if (
        not path.is_absolute()
        or str(path).startswith(("\\", "//"))
        or ":" in str(path)[len(path.drive) :]
        or ".." in path.parts
    ):
        raise ValueError("请选择本机绝对路径，不支持网络路径。")
    # Check each component before descending through any symlink or junction.
    for current in (*reversed(path.parents), path):
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("不支持链接或重定向目录，请选择本机报告。")
    return path


def _parse(text, path):
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    header = tuple(next(reader, ()))
    if header not in (_V1, _V11, _CURRENT, _BATCH):
        raise ValueError("无法识别 CSV 表头，请选择本工具导出的原始报告。")
    rows, failed, seen = [], [], set()
    for values in reader:
        number = reader.line_num
        if len(rows) >= 1000:
            raise ValueError("单份报告最多支持 1000 台设备。")
        if len(values) != len(header) or any("\x00" in s for s in values):
            raise ValueError(f"CSV 第 {number} 行列数或内容无效。")
        row = dict(zip(header, values))
        if not rows:
            title, date = row["任务"], row["开始时间"]
            try:
                start = datetime.strptime(date, "%Y-%m-%d %H:%M:%S")
            except ValueError as exc:
                raise ValueError(f"CSV 第 {number} 行开始时间无效。") from exc
            if str(start) != date or not title.strip() or len(title) > 80:
                raise ValueError(f"CSV 第 {number} 行任务或日期格式错误。")
        if (row["任务"], row["开始时间"]) != (title, date):
            raise ValueError(f"CSV 第 {number} 行与首行任务不一致。")
        result = row["结果"]
        panel = header == _CURRENT and title == "班牌状态"
        if panel and result == "成功" and "未知" in row["详情"]:
            # v1.5.0 recorded partial reads as successful. Leave the file intact.
            result = PARTIAL_PANEL
        if not (
            result in _RESULTS
            or (panel and result == PARTIAL_PANEL)
            or (header == _BATCH and result == "未完成")
        ):
            raise ValueError(f"CSV 第 {number} 行结果无效。")
        try:
            ip = _ops_targets([row["IP"]])[0]
        except ValueError as exc:
            raise ValueError(f"CSV 第 {number} 行设备 IP 无效。") from exc
        if ip in seen:
            raise ValueError(f"CSV 第 {number} 行设备 IP 重复。")
        seen.add(ip)
        if result in NEEDS_REVIEW:
            failed.append(ip)
        rows.append(
            dict(
                ip=ip,
                result=result,
                before=row.get("安装前版本", row.get("首次读取版本", "")),
                after=row.get("安装后回读版本", row.get("末次读取版本", "")),
                observed=row.get("读取版本", ""),
                preflight=row.get("安装预检", ""),
                reconnects=row.get("重连次数", ""),
                message=row.get("失败详情") or row["详情"],
            )
        )
    if not rows:
        raise ValueError("CSV 报告缺少设备记录。")
    return dict(title=title, date=date, path=str(path), rows=rows, failed=failed)


def _load(path, preview=False):
    info = path.lstat()
    if (
        path.suffix.lower() != ".csv"
        or not stat.S_ISREG(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("请选择本机 CSV 报告文件。")
    if info.st_size > _MAX_SIZE:
        raise ValueError("报告文件不能超过 8 MiB。")
    with path.open("rb") as fp:
        # Exports use one physical line per device. Validate all rows when opening.
        if preview:
            data = fp.readline(1024) + fp.readline(_MAX_SIZE)
        else:
            data = fp.read(_MAX_SIZE + 1)
    if len(data) > _MAX_SIZE:
        raise ValueError("报告文件不能超过 8 MiB。")
    return _parse(data.decode("utf-8-sig"), path)


def read_report(path):
    """Read a selected report only if the entire device list validates."""
    try:
        return _load(_local(path))
    except (csv.Error, OSError, UnicodeError) as exc:
        raise ValueError("无法读取报告，请检查文件路径和 UTF-8 CSV 格式。") from exc


def _entries(root, output):
    folders = [Path(root) / "Exports" / "Reports"]
    if output:
        folders.append(Path(output) / "Reports")
    for folder in dict.fromkeys(folders):
        try:
            for path in _local(folder).iterdir():
                if path.suffix.lower() != ".csv":
                    continue
                try:
                    report = _load(path, preview=True)
                except (csv.Error, OSError, ValueError):
                    # An unrelated or incomplete file must not hide valid reports.
                    continue
                yield {key: report[key] for key in ("path", "title", "date")}
        except (OSError, ValueError):
            # The default directory may not exist or a custom drive may be offline.
            continue


def list_reports(root, output):
    """List recent reports from the default and configured output folders."""
    return heapq.nlargest(
        200, _entries(root, output), key=lambda item: (item["date"], item["path"])
    )
