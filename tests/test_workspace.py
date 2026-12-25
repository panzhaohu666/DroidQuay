"""Workspace upgrades, read-only reports and APK recall. No connected devices."""

import json
import unittest
from unittest.mock import patch

from engine.console import Console
from test_apkmeta import apk, manifest
from test_jobs_support import scratch

A, B = "10.0.2.15", "10.0.2.16"


class Workspace(unittest.TestCase):
    def setUp(self):
        self.root = scratch(self)
        self.panel = Console(self.root, lambda _: None)
        self.ask = self.panel.handle
        self.path = self.root / "demo.apk"
        self.path.write_bytes(apk(manifest()).getvalue())
        self.request = dict(cmd="inspect", withRecent=True, paths=[str(self.path)])
        self.ask(
            dict(cmd="add", text="IP,名称,分组\n" + A + ",东,东侧\n" + B + ",西,西侧")
        )

    def remember(self, enabled=True):
        return self.ask(dict(cmd="settings", settings={"rememberApks": enabled}))

    def test_default_and_legacy_do_not_remember_paths(self):
        file = self.root / "workspace.json"
        original = json.loads(file.read_text("utf8"))
        original.pop("recent", None)
        original["settings"].pop("rememberApks", None)
        file.write_text(json.dumps(original), encoding="utf8")
        panel = Console(self.root, lambda _: None)
        self.assertFalse(panel.handle(dict(cmd="init"))["settings"]["rememberApks"])
        self.assertEqual(panel.handle(self.request)["recent"], [])
        self.assertNotIn("demo.apk", file.read_text("utf8"))
        self.assertEqual(len(panel.handle(dict(cmd="init"))["devices"]), 2)

    def test_recent_paths_capped_dedup_and_clear(self):
        self.remember()
        for i in range(14):
            path = self.root / f"{i}.apk"
            path.write_bytes(self.path.read_bytes())
            reply = self.ask(dict(self.request, paths=[str(path)]))
        self.assertEqual(len(reply["recent"]), 12)
        self.assertEqual(reply["recent"][0]["path"], str(path))
        stamp = reply["packages"][0]["stamp"]
        self.assertEqual(
            self.ask(dict(self.request, paths=[str(path)], stamp=stamp)), reply
        )
        self.assertEqual(
            Console(self.root, print).handle(dict(cmd="init"))["recent"],
            reply["recent"],
        )
        self.assertEqual(self.ask(dict(cmd="clearRecent")), [])
        self.assertTrue(self.ask(dict(cmd="init"))["settings"]["rememberApks"])
        self.assertFalse(Console(self.root, print).handle(dict(cmd="init"))["recent"])

    def test_recent_modified_or_missing_apk_must_not_reuse(self):
        self.remember()
        reply = self.ask(self.request)
        req = dict(self.request, stamp=reply["packages"][0]["stamp"])
        self.path.write_bytes(apk(manifest(ver="2.1")).getvalue())
        with self.assertRaisesRegex(ValueError, "已改变"):
            self.ask(req)
        self.assertFalse(self.panel.packages)
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, "无法读取"):
            self.ask(req)
        self.assertFalse(self.panel.packages)
        self.assertEqual(self.remember(False)["recent"], [])
        self.assertNotIn("demo.apk", (self.root / "workspace.json").read_text("utf8"))

    def test_failed_save_restores_recent_and_groups(self):
        self.remember()
        recent = self.ask(self.request)["recent"]
        with patch.object(self.panel.db, "save", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                self.ask(dict(cmd="clearRecent"))
            with self.assertRaises(OSError):
                self.ask(dict(cmd="group", ips=[A, B], group="大厅"))
            with self.assertRaises(OSError):
                self.remember(False)
        current = self.ask(dict(cmd="init"))
        self.assertEqual(current["recent"], recent)
        self.assertEqual([r["group"] for r in current["devices"]], ["东侧", "西侧"])

    def test_group_changes_only_selected_devices(self):
        with self.assertRaises(ValueError):
            self.ask(dict(cmd="group", ips=[A, "192.0.2.17"], group="大厅"))
        with self.assertRaises(ValueError):
            self.ask(dict(cmd="group", ips=[A], group="多\n行"))
        both = self.ask(dict(cmd="group", ips=[A, B], group="大厅"))
        self.assertEqual([r["group"] for r in both], ["大厅", "大厅"])
        self.ask(dict(cmd="group", ips=[B], group=""))
        saved = Console(self.root, print).handle(dict(cmd="init"))
        self.assertEqual(
            [(r["group"], r["name"]) for r in saved["devices"]],
            [("大厅", "东"), ("", "西")],
        )

    def test_report_access_does_not_dispatch(self):
        job = dict(
            start=1,
            id="abc",
            title="网络检测",
            action="ping",
            target="",
            rows={A: dict(state="fail", start=1, end=3, data={}, message="无响应")},
        )
        self.panel.export(job, self.root / "Exports")
        listing = self.ask(dict(cmd="reports"))
        self.assertEqual(len(listing), 1)
        report = self.ask(dict(cmd="readReport", path=listing[0]["path"]))
        self.assertEqual(report["failed"], [A])
        self.assertIsNone(self.panel.job)

    def log_fixture(self, text, category="设备日志", action="logs"):
        path = (
            self.root
            / "Exports"
            / "2026-01-01"
            / category
            / (A + "_121212_123456789.txt")
        )
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8-sig", newline="\n")
        request = dict(cmd="logPreview", jobId="abc", ip=A)
        row = dict(state="ok", data={"path": str(path)})
        self.panel.db.history = [dict(id="abc", action=action, rows={A: row})]
        return request, path

    def test_log_preview_is_bounded_and_bound_to_row(self):
        request, path = self.log_fixture("start" + "测" * 300000 + "end")
        value = self.ask(request)
        self.assertTrue(value.endswith("end"))
        self.assertNotIn("\ufffd", value)
        self.assertLess(len(value), 262200)
        for wrong in [dict(ip=B), dict(jobId="missing"), dict(path=str(path))]:
            with self.assertRaises(ValueError):
                self.ask(dict(request, **wrong))
        self.panel.db.history[0]["rows"][A]["data"]["path"] = str(self.path)
        with self.assertRaises(ValueError):
            self.ask(request)

    def test_preview_finished_device_while_other_devices_are_pending(self):
        request, _ = self.log_fixture("已采集")
        self.panel.job = self.panel.db.history.pop()
        self.panel.job["rows"][B] = dict(state="running", data={})
        self.assertEqual(self.ask(request), "已采集")
        with self.assertRaises(ValueError):
            self.ask(dict(request, ip=B))

    def test_preview_application_log_requires_matching_job_and_directory(self):
        request, path = self.log_fixture("应用事件", "应用日志", "appLogs")
        self.panel.job = dict(id="current", action="logs", rows={})
        self.assertEqual(self.ask(request), "应用事件")
        for wrong in [dict(ip=B), dict(jobId="current"), dict(path=str(path))]:
            with self.assertRaises(ValueError):
                self.ask(dict(request, query="事件", **wrong))
        for action in ("logs", "screenshot"):
            self.panel.db.history[0]["action"] = action
            with self.assertRaises(ValueError):
                self.ask(dict(request, query="事件"))

    def test_log_search_includes_older_lines_and_matches_literal_text(self):
        request, _ = self.log_fixture(
            "FATAL [abc].* 异常\n" + "普通记录\n" * 30000 + "fatal a\nFatal [ABC].* 结束"
        )
        self.assertNotIn("异常", self.ask(request))
        result = self.ask(dict(request, query="fatal [Abc].*"))
        self.assertEqual(result.splitlines(), ["FATAL [abc].* 异常", "Fatal [ABC].* 结束"])
        self.assertIn("没有匹配", self.ask(dict(request, query="缺少的内容")))
        for bad in (None, [], "a" * 129):
            with self.assertRaises(ValueError):
                self.ask(dict(request, query=bad))

    def test_log_search_preserves_bounded_utf8_tail_and_reports_truncation(self):
        request, _ = self.log_fixture("记录头\n" + "记录🎈\n" * 40000 + "记录尾\n无关内容")
        value = self.ask(dict(request, query="记录"))
        self.assertIn("256 KiB", value)
        self.assertNotIn("\ufffd", value)
        self.assertNotIn("记录头", value)
        self.assertTrue(value.rstrip().endswith("记录尾"))
        self.assertLess(len(value.encode("utf8")), 262300)

    def test_log_preview_rejects_oversize_files(self):
        request, path = self.log_fixture("设备")
        with path.open("r+b") as stream:
            stream.truncate(64 * 1024 * 1024 + 4)
        for query in ("", "设备"):
            with self.assertRaisesRegex(ValueError, "64 MiB"):
                self.ask(dict(request, query=query))
