"""Per-device progress, failure and report retention without invoking ADB."""

import csv
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.console import Console
from test_jobs_support import scratch

A, B = "192.0.2.21", "192.0.2.22"


class Reporting(unittest.TestCase):
    def setUp(self):
        self.root = scratch(self)
        self.events = []
        self.panel = Console(self.root, self.events.append)
        self.addCleanup(self.panel.shutdown)
        self.panel.handle(dict(cmd="add", text=A + "," + B))

    def batch(self, fake):
        with patch("engine.console.jobs.run", side_effect=fake):
            self.panel.handle(dict(cmd="run", action="ping", ips=[A, B]))
            self.panel.thread.join(5)
        self.assertFalse(self.panel.thread.is_alive())
        self.assertEqual(self.events[-1]["event"], "done")
        return self.events[-1]["job"]

    def test_progress_preserves_independent_bounded_log_snapshots(self):
        def fake(action, ips, options, emit, cancel):
            emit(A, "running", "等待", {})
            emit(B, "running", "网络检测", {})
            emit(B, "running", "网络检测", {})
            for i in range(45):
                emit(A, "running", f"第 {i} 步", {})
            emit(A, "running", "详情" * 5000, {})
            emit(A, "ok", "检测完成", {})
            emit(A, "fail", "过期响应", {})
            emit(B, "cancel", "已取消", {})

        job = self.batch(fake)
        first = self.events[0]["row"]["logs"]
        self.assertEqual([entry["message"] for entry in first], ["等待"])
        retained = job["rows"][A]["logs"]
        self.assertEqual(len(retained), 40)
        self.assertEqual(retained[-1]["message"], "检测完成")
        self.assertLessEqual(len(retained[-2]["message"]), 512)
        self.assertTrue(all(job["start"] <= row["time"] <= job["end"] for row in retained))
        other = job["rows"][B]["logs"]
        self.assertEqual([row["message"] for row in other], ["网络检测", "已取消"])
        saved = Console(self.root, self.events.append).handle({"cmd": "init"})
        self.assertEqual(saved["history"][0]["rows"][A]["logs"], retained)

    def test_failure_export_and_unfinished_device_include_outcome(self):
        def fake(action, ips, options, emit, cancel):
            emit(A, "fail", "=formula", {})
            emit(B, "running", "等待", {})
            raise OSError("设备未响应")

        job = self.batch(fake)
        with Path(job["csv"]).open(encoding="utf-8-sig", newline="") as stream:
            records = {row["IP"]: row for row in csv.DictReader(stream)}
        self.assertEqual(records[A]["失败详情"], "'=formula")
        self.assertEqual(records[A]["详情"], "'=formula")
        self.assertEqual(records[A]["安装尝试次数"], "")
        self.assertIn("设备未响应", records[B]["失败详情"])
        self.assertEqual(job["rows"][B]["logs"][-1]["message"], records[B]["失败详情"])

    def test_partial_panel_export_matches_selection_and_retry_file(self):
        ips = [A, B, "192.0.2.23", "192.0.2.24"]
        rows = {
            ip: dict(state=state, data=dict(partial=ip == B), message=ip, start=1, end=2)
            for ip, state in zip(ips, ["ok", "ok", "fail", "cancel"])
        }
        job = dict(id="panel", title="班牌状态", target="读取班牌状态", action="panelStatus", start=1, rows=rows)
        Console.export(job, self.root)
        path = Path(job["csv"])
        with path.open(encoding="utf-8-sig", newline="") as stream:
            results = [row["结果"] for row in csv.DictReader(stream)]
        self.assertEqual(results, ["成功", "部分未知", "失败", "已停止"])
        retry = path.with_name(path.stem + "_retry.txt")
        self.assertEqual(retry.read_text(encoding="utf-8-sig").splitlines(), ips[1:])
        report = self.panel.handle(dict(cmd="readReport", path=str(path)))
        self.assertEqual(report["failed"], ips[1:])
        self.assertEqual([row["result"] for row in report["rows"]], results)
