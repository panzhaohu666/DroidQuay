"""Report history fixtures are generated locally and never reach devices."""

import csv
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from engine.batch_log import BatchReport
from engine.console import Console
from test_jobs_support import scratch


HEADER = ["任务", "开始时间", "IP", "结果", "目标", "读取版本", "耗时(秒)", "详情"]
DATE = "2026-01-02 17:05:00"
IP = "192.0.2.18"


def result(ip=IP, status="成功", date=DATE):
    return [
        "安装应用",
        date,
        ip,
        status,
        "org.example.demo",
        "1.2 (3)",
        "1.0",
        '设备,"东侧"',
    ]


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        from engine import archives

        self.api = archives
        self.root = scratch(self)
        self.default = self.root / "Exports" / "Reports"
        self.custom = self.root / "自定义 输出" / "Reports"

    def write(self, folder, filename, rows, header=HEADER):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / filename
        with path.open("w", encoding="utf-8-sig", newline="") as fp:
            writer = csv.writer(fp)
            writer.writerow(header)
            writer.writerows(rows)
        return path

    def test_default_and_custom_newest_first_and_no_duplicate_folders(self):
        newer = self.write(
            self.custom, "较新.CSV", [result(date="2026-02-01 01:02:03")]
        )
        older = self.write(self.default, "较旧.csv", [result()])
        self.write(self.default, "ignore.csv", [result()], ["IP"])
        self.write(self.default, "other.txt", [result()])
        self.write(self.custom / "child", "nested.csv", [result()])
        entries = self.api.list_reports(self.root, str(self.custom.parent))
        self.assertEqual([r["path"] for r in entries], [str(newer), str(older)])
        self.assertEqual(entries[1], dict(path=str(older), title="安装应用", date=DATE))
        self.assertEqual(
            self.api.list_reports(self.root, str(self.default.parent)), entries[1:]
        )
        self.assertEqual(self.api.list_reports(self.root, ""), entries[1:])

    def test_empty_or_missing_directories_create_nothing(self):
        self.assertEqual(self.api.list_reports(self.root, str(self.custom.parent)), [])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_newest_200_by_job_date_across_folders(self):
        for i in reversed(range(202)):
            date = str(datetime(2026, 1, 1) + timedelta(seconds=i))
            self.write(
                self.custom if i % 2 else self.default, f"{i}.csv", [result(date=date)]
            )
        reports = self.api.list_reports(self.root, str(self.custom.parent))
        self.assertEqual(len(reports), 200)
        self.assertEqual(
            [Path(r["path"]).stem for r in reports], list(map(str, range(201, 1, -1)))
        )

    def test_manually_selected_v1_csv_only_failed_and_stopped(self):
        statuses = ["已达标", "失败", "成功", "已停止", "待安装"]
        rows = [result(f"192.0.2.{i}", status) for i, status in enumerate(statuses, 1)]
        path = self.write(self.root, "手动.csv", rows)
        original = path.read_bytes()
        with (
            patch("subprocess.Popen", side_effect=AssertionError("external process")),
            patch(
                "socket.socket.connect", side_effect=AssertionError("network access")
            ),
        ):
            report = self.api.read_report(str(path))
        self.assertEqual(report["failed"], ["192.0.2.2", "192.0.2.4"])
        self.assertEqual(report["title"], "安装应用")
        self.assertEqual(report["date"], DATE)
        self.assertEqual(report["path"], str(path))
        self.assertEqual(len(report["rows"]), 5)
        row = report["rows"][0]
        self.assertEqual(
            (row["before"], row["after"], row["observed"]), ("", "", "1.2 (3)")
        )
        self.assertEqual(row["message"], '设备,"东侧"')
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_current_export_round_trip(self):
        row = dict(
            state="ok",
            start=1,
            end=3,
            message="已安装",
            data=dict(beforeVersion="1.1", afterVersion="2.1", version="2.1"),
        )
        job = dict(
            title="安装应用",
            start=1700000000,
            action="install",
            target="org.example.demo",
            id="f001",
            rows={IP: row},
        )
        Console.export(job, self.root)
        report = self.api.read_report(job["csv"])
        item = report["rows"][0]
        self.assertEqual((item["ip"], item["result"]), (IP, "成功"))
        self.assertEqual((item["before"], item["after"]), ("1.1", "2.1"))
        self.assertEqual(report["failed"], [])

    def test_batch_report_versions_and_unconfirmed_rows(self):
        other = "192.0.2.20"
        old = BatchReport(self.root, [IP, other], False, self.fail)
        self.addCleanup(old.close)
        old.observed(IP, "org.example.demo", None)
        old.observed(IP, "org.example.demo", (3, "1.2"))
        old.log("fail", IP, "连接失败")
        report = self.api.read_report(old.close()["csv"])
        self.assertEqual(report["failed"], [IP])
        self.assertEqual(report["rows"][0]["before"], "org.example.demo 未安装")
        self.assertEqual(report["rows"][0]["after"], "org.example.demo 1.2 (3)")
        self.assertEqual(report["rows"][1]["result"], "未完成")

    def test_bad_row_never_returns_partial_targets(self):
        for bad in [
            result("192.0.2.2", "部分未知"),
            result("192.0.2.900", "失败"),
            result("192.0.2.2", "无效状态"),
            result("192.0.2.2", "失败", "2026-01-03 01:02:03"),
            result("192.0.2.2", "失败")[:-1],
            result(IP, "失败"),
            result(IP + ":5555", "已停止"),
        ]:
            with self.subTest(bad=bad):
                path = self.write(self.root, "bad.csv", [result(), bad])
                with self.assertRaisesRegex(ValueError, "第 3 行"):
                    self.api.read_report(path)

    def test_legacy_panel_report_recovers_unknown_readings_without_rewriting(self):
        header = HEADER + ["安装前版本", "安装后回读版本", "安装尝试次数", "失败详情", "安装预检", "重连次数"]
        detail = "用户 0 · 媒体音量 0%、亮度 自动 33%、休眠 120 秒、屏幕 熄屏"
        old = ["班牌状态", DATE, IP, "成功", "读取班牌状态", "", "2", detail] + [""] * 6
        for field in ("0%", "自动 33%", "120 秒", "熄屏"):
            row = old.copy()
            row[7] = detail.replace(field, "未知")
            path = self.write(self.root, "panel.csv", [row], header)
            original = path.read_bytes()
            report = self.api.read_report(path)
            self.assertEqual(report["rows"][0]["result"], "部分未知")
            self.assertEqual(report["failed"], [IP])
            self.assertEqual(path.read_bytes(), original)
        self.assertFalse(self.api.read_report(self.write(self.root, "panel.csv", [old], header))["failed"])
        row[0] = "安装应用"
        self.assertFalse(self.api.read_report(self.write(self.root, "install.csv", [row], header))["failed"])

    def test_reject_wrong_header_empty_and_damaged_files(self):
        for data in [
            b"irrelevant,fields\n",
            (",".join(HEADER) + "\n").encode(),
            b"\xff\xff",
            b'"broken\n',
            b"",
            b"\x00",
        ]:
            path = self.root / "bad.csv"
            path.write_bytes(data)
            with self.assertRaises(ValueError):
                self.api.read_report(path)
        path = self.write(
            self.root, "bad-date.csv", [result(date="2026-02-31 18:88:01")]
        )
        with self.assertRaises(ValueError):
            self.api.read_report(path)

    def test_requires_absolute_local_csv(self):
        txt = self.write(self.root, "wrong.txt", [result()])
        for path in [
            txt,
            "report.csv",
            self.root / "missing.csv",
            None,
            r"\\host\share\test.csv",
        ]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.api.read_report(path)

    def test_reject_large_files_and_too_many_devices(self):
        path = self.root / "big.csv"
        with path.open("wb") as fp:
            fp.truncate(8 * 1024 * 1024 + 1)
        with self.assertRaisesRegex(ValueError, "8 MiB"):
            self.api.read_report(path)
        rows = [result(f"192.0.{i // 250}.{i % 250 + 1}") for i in range(1001)]
        with self.assertRaisesRegex(ValueError, "1000"):
            self.api.read_report(self.write(self.root, "many.csv", rows))
