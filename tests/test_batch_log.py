"""Offline checks for the exported log, spreadsheet and retry list."""

import csv
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from test_jobs_support import scratch


class BatchReportTests(unittest.TestCase):
    def setUp(self):
        from engine import batch_log

        self.directory = scratch(self) / "测试 报告"
        self.warn = []
        self.ips = ["192.0.2.%d" % x for x in (7, 3, 8, 1)]
        self.factory = batch_log.BatchReport

    def make(self, check=False, ips=None):
        obj = self.factory(self.directory, self.ips if ips is None else ips, check, self.warn.append)
        self.addCleanup(obj.close)
        return obj

    def rows(self, paths):
        p = Path(paths["csv"])
        self.assertTrue(p.is_absolute())
        self.assertTrue(p.read_bytes().startswith(b"\xef\xbb\xbf"))
        with p.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f, strict=True))

    def test_install_input_order_and_retry(self):
        report = self.make(ips=self.ips + [self.ips[0]])
        report.set_packages(
            [
                ("test-data/one.apk", "com.example.one", 42, "2.3.10.79"),
                ("test-data/two.apk", "com.example.two", 6, ""),
            ]
        )
        for ip, kind in reversed(list(zip(self.ips, ["ok", "cancel", "skip", "fail"]))):
            report.log("log", ip, "传输中")
            report.log(kind, ip, '信息,引号"示例"\n下一行')
        paths = report.close()
        self.assertEqual(set(paths), {"csv", "log", "retry"})
        rows = self.rows(paths)
        self.assertEqual([r["IP"] for r in rows], self.ips)
        self.assertEqual([r["结果"] for r in rows], ["成功", "已停止", "已达标", "失败"])
        self.assertEqual(rows[0]["详情"], '信息,引号"示例" 下一行')
        self.assertEqual(rows[0]["任务"], "安装")
        self.assertRegex(rows[0]["开始时间"], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        self.assertGreaterEqual(float(rows[0]["批次耗时(秒)"]), 0)
        for value in ["com.example.one", "2.3.10.79", "42", "com.example.two", "6"]:
            self.assertIn(value, rows[0]["目标包及版本"])
        self.assertNotIn("test-data", rows[0]["目标包及版本"])
        self.assertEqual(
            Path(paths["retry"]).read_text(encoding="utf8").splitlines(), [self.ips[1], self.ips[3]]
        )
        self.assertEqual(Path(paths["log"]).read_text(encoding="utf8").count("传输中"), 4)
        self.assertEqual(self.warn, [])

    def test_check_only_and_no_failures(self):
        report = self.make(True, self.ips[:2])
        report.log("skip", self.ips[0], "版本相符")
        report.log("ok", self.ips[1], "待安装")
        paths = report.close()
        rows = self.rows(paths)
        self.assertEqual([r["结果"] for r in rows], ["已达标", "待安装"])
        self.assertEqual(rows[0]["任务"], "仅检查")
        self.assertEqual(paths["retry"], "")
        self.assertEqual(list(self.directory.glob("*.txt")), [])
        self.assertEqual(paths, report.close())

    def test_first_last_versions_include_multiple_packages(self):
        report = self.make()
        ip = self.ips[0]
        report.observed(ip, "org.example.first", None)
        report.observed(ip, "org.example.second", (42, "2.3.10.79"))
        report.observed(ip, "org.example.first", (4, "1.4"))
        report.log("ok", ip, "成功")
        rows = self.rows(report.close())
        self.assertIn("org.example.first 未安装", rows[0]["首次读取版本"])
        self.assertIn("org.example.first 1.4 (4)", rows[0]["末次读取版本"])
        self.assertIn("org.example.second 2.3.10.79 (42)", rows[0]["末次读取版本"])
        self.assertEqual(rows[1]["首次读取版本"], "")

    def test_formula_characters_are_quoted_as_text(self):
        report = self.make()
        for ip, text in zip(self.ips, ["=1+1", "  +SUM(1,2)", "\t-1", "\ufeff@A1"]):
            report.log("fail", ip, text)
        for row in self.rows(report.close()):
            self.assertTrue(row["详情"].startswith("'"), row)

    def test_incomplete_batch_and_abort(self):
        report = self.make()
        report.log("ok", self.ips[1], "成功")
        report.log("abort", "", "APK 文件无效")
        paths = report.close()
        rows = self.rows(paths)
        self.assertEqual([r["结果"] for r in rows], ["未完成", "成功", "未完成", "未完成"])
        self.assertIn("APK 文件无效", rows[2]["详情"])
        self.assertEqual(paths["retry"], "")

    def test_collisions_do_not_replace_previous_files(self):
        with (
            patch("engine.batch_log.time.strftime", return_value="same"),
            patch("engine.batch_log.time.time_ns", return_value=12),
        ):
            first = self.make()
            first.log("log", "", "第一批")
            second = self.make()
            second.log("log", "", "第二批")
            a, b = first.close(), second.close()
        self.assertNotEqual(a["log"], b["log"])
        self.assertNotEqual(a["csv"], b["csv"])
        self.assertNotIn("第二批", Path(a["log"]).read_text(encoding="utf8"))
        self.assertEqual(self.warn, [])

    def test_unavailable_directory_never_raises(self):
        self.directory.write_text("retain", encoding="utf8")
        report = self.make()
        report.log("fail", self.ips[0], "无法安装")
        self.assertEqual(report.close(), {"csv": "", "log": "", "retry": ""})
        self.assertEqual(self.directory.read_text(encoding="utf8"), "retain")
        self.assertTrue(self.warn)

    def test_partial_write_issue_does_not_hide_retry_list(self):
        report = self.make()
        conflict = Path(report.paths["log"]).with_suffix(".csv")
        conflict.write_text("retain", encoding="utf8")
        report.log("fail", self.ips[1], "权限不足")
        paths = report.close()
        self.assertTrue(paths["log"] and paths["retry"])
        self.assertEqual(paths["csv"], "")
        self.assertTrue(self.warn)
        self.assertEqual(conflict.read_text(encoding="utf8"), "retain")

    def test_live_log_disk_error_keeps_device_outcomes(self):
        report = self.make()
        with patch.object(report._stream, "write", side_effect=OSError("磁盘已满")):
            report.log("fail", self.ips[3], "连接丢失")
            report.log("ok", self.ips[0], "完成")
        paths = report.close()
        self.assertEqual(paths["log"], "")
        self.assertEqual(
            [row["结果"] for row in self.rows(paths)], ["成功", "未完成", "未完成", "失败"]
        )
        self.assertEqual(Path(paths["retry"]).read_text().strip(), self.ips[3])
        self.assertEqual(len(self.warn), 1)

    def test_concurrent_records_preserve_input_order(self):
        ips = ["192.0.2.%d" % i for i in range(1, 151)]
        report = self.make(ips=ips)
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(lambda ip: report.log("ok", ip, "已验证 " + ip), reversed(ips)))
        paths = report.close()
        self.assertEqual([r["IP"] for r in self.rows(paths)], ips)
        lines = Path(paths["log"]).read_text(encoding="utf8").splitlines()
        self.assertEqual(sum("已验证" in line for line in lines), len(ips))
        self.assertFalse(self.warn)


if __name__ == "__main__":
    unittest.main()
