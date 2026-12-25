"""Application log snapshots. All Android responses are offline fixtures."""

import json
import struct
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import jobs
from engine.console import Console
from engine.operations import DeviceOps
from test_jobs_support import scratch


IP = "10.0.2.12"
SECOND = "10.0.2.13"
APP = "org.example.app"


def entry(text, *, uid=10123, buffer=0, pid=138, tag="Renderer"):
    message = b"\x06" + tag.encode() + b"\0" + text.encode() + b"\0"
    return struct.pack("<HHiiIIII", len(message), 28, pid, 139, 1700000000, 123000000,
                       buffer, uid) + message


class AppLogs(unittest.TestCase):
    def setUp(self):
        self.root = scratch(self)
        self.adb = self.root / "adb.exe"
        self.adb.touch()
        self.events = []
        self.panel = Console(self.root, self.events.append)
        self.addCleanup(self.panel.shutdown)
        self.panel.db.prefs.update(adb=str(self.adb))
        self.panel.handle(dict(cmd="add", text=IP + "\n" + SECOND))
        self.req = dict(cmd="run", action="appLogs", ips=[IP], confirmed=True,
                        package=APP, logMode="all")
        self.commands = []
        self.captures = []
        self.users = {IP: "0", SECOND: "10"}
        self.listing = {IP: "package:android uid:1000\npackage:org.example.app uid:10123",
                        SECOND: "package:org.example.app uid:1010456"}
        self.third_party = "package:" + APP
        self.reply = {
            IP: (0, entry("第一条记录") + entry("FATAL EXCEPTION: main\n    at X",
                 pid=142, tag="AndroidRuntime", buffer=4), b""),
            SECOND: (0, entry("第二台", uid=1010456, buffer=3), b""),
        }
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("Unexpected process")))
        self.enterContext(patch.object(DeviceOps, "command", side_effect=self.command))
        self.enterContext(patch.object(DeviceOps, "_read_output", side_effect=self.output))

    def command(self, args, timeout):
        self.commands.append(args)
        if args[0] == "connect":
            return 0, "connected to " + args[1]
        ip = args[1].split(":")[0]
        user = self.users[ip]
        return 0, {
            "get-state": "device",
            "shell getprop sys.boot_completed": "1",
            "shell pm path android": "package:/system/framework/framework-res.apk",
            "shell am get-current-user": user,
            "shell pm list packages -U --user " + user: self.listing[ip],
            "shell pm list packages -3 --user " + user + " " + APP: self.third_party,
        }[" ".join(args[2:])]

    def output(self, args, timeout):
        self.captures.append(args)
        return self.reply[args[2].split(":")[0]]

    def run_job(self, **fields):
        job = self.panel.handle(dict(self.req, **fields))
        self.panel.thread.join(5)
        self.assertFalse(self.panel.thread.is_alive())
        done = self.panel.db.history[0]
        self.assertEqual(done["id"], job["id"])
        return done

    def test_per_device_user_and_uid_across_processes_and_reopened_history(self):
        job = self.run_job(ips=[IP, SECOND])
        self.assertEqual([r["state"] for r in job["rows"].values()], ["ok", "ok"], job)
        self.assertIn(APP, job["target"])
        self.assertEqual(len(self.captures), 2)
        self.assertCountEqual([args[3:] for args in self.captures], [
            ["shell", "-T", "logcat", "-B", "-d", "--uid=" + uid,
             "-b", "main", "-b", "system", "-b", "crash"] for uid in ("10123", "1010456")
        ])
        reopened = Console(self.root, self.events.append)
        self.addCleanup(reopened.shutdown)
        preview = dict(cmd="logPreview", jobId=job["id"], ip=IP)
        text = reopened.handle(preview)
        self.assertIn(APP, text.splitlines()[0])
        self.assertIn("运行及崩溃", text.splitlines()[0])
        self.assertIn("第一条记录", text)
        self.assertIn("AndroidRuntime", text)
        self.assertIn("FATAL EXCEPTION", text)
        self.assertIn("    at X", text)
        self.assertNotIn("第二台", text)
        self.assertIn("第二台", reopened.handle(dict(preview, ip=SECOND)))
        self.assertNotIn("FATAL EXCEPTION", json.dumps(self.events))
        self.assertNotIn("FATAL EXCEPTION", (self.root / "workspace.json").read_text("utf8"))
        self.assertNotIn("FATAL EXCEPTION", Path(job["csv"]).read_text("utf-8-sig"))

    def test_system_buffer_is_included_but_not_radio_or_binary_events(self):
        self.reply[IP] = (0, entry("系统通道", buffer=3) + entry("事件通道", buffer=2)
                          + entry("无线通道", buffer=1), b"")
        row = self.run_job()["rows"][IP]
        self.assertEqual(row["state"], "ok", row)
        text = Path(row["data"]["path"]).read_text("utf-8-sig")
        self.assertIn("系统通道", text)
        self.assertIn("[system]", text)
        self.assertNotIn("事件通道", text)
        self.assertNotIn("无线通道", text)
        self.assertEqual(row["data"]["logCount"], 1)

    def test_crash_only_never_exports_another_uid_or_normal_buffer(self):
        self.reply[IP] = (0, entry("PRIVATE", uid=10124, buffer=4) + entry("NORMAL") +
                          entry("崩溃", buffer=4), b"")
        job = self.run_job(logMode="crash")
        row = job["rows"][IP]
        self.assertEqual(row["state"], "ok", row)
        self.assertEqual(self.captures[0][3:], [
            "shell", "-T", "logcat", "-B", "-d", "--uid=10123", "-b", "crash"])
        self.assertIn("崩溃", job["target"])
        text = Path(row["data"]["path"]).read_text("utf-8-sig")
        self.assertIn("崩溃", text)
        self.assertNotIn("NORMAL", text)
        self.assertNotIn("PRIVATE", text)

    def test_confirmation_package_mode_and_targets_required_before_dispatch(self):
        for change in (dict(confirmed=False), dict(ips=["10.0.2.29"]),
                       dict(package="org.foo;id"), dict(package=""),
                       dict(logMode="unknown"), dict(logMode=None)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.panel.handle(dict(self.req, **change))
        self.assertFalse(self.commands)
        self.assertFalse(self.captures)

    def test_lower_level_rejects_unsafe_app_log_input(self):
        opts = dict(adb=str(self.adb), output=str(self.root), package=APP, logMode="all")
        for change in (dict(package="org.foo && id"), dict(logMode=["all"]), dict(logMode="")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                jobs.run("appLogs", [IP], dict(opts, **change), self.events.append, threading.Event())
        self.assertFalse(self.commands)

    def test_unverifiable_identity_cannot_trigger_capture(self):
        for listing, reason in (
            ("package:org.example.app2 uid:10123", "未安装"),
            ("package:org.example.app uid:10123\npackage:other uid:10123", "共享"),
            ("package:org.example.app uid:1000", "UID"),
            ("package:org.example.app uid:1010123", "UID"),
            ("package:org.example.app uid:10123\nunrecognized", "UID"),
            ("package:org.example.app uid:10123\npackage:org.example.app uid:10124", "UID"),
            ("Error: Unknown option: -U", "UID"),
        ):
            self.listing[IP] = listing
            with self.subTest(reason=reason):
                row = self.run_job()["rows"][IP]
                self.assertEqual(row["state"], "fail")
                self.assertIn(reason, row["message"])
        self.assertFalse(self.captures)

    def test_system_or_similar_package_is_not_eligible(self):
        self.third_party = "package:org.example.app2"
        row = self.run_job()["rows"][IP]
        self.assertEqual(row["state"], "fail")
        self.assertIn("第三方", row["message"])
        self.assertFalse(self.captures)

    def test_changed_uid_after_read_discards_result(self):
        original = self.output

        def changed(args, timeout):
            self.listing[IP] = "package:org.example.app uid:10124"
            return original(args, timeout)

        with patch.object(DeviceOps, "_read_output", side_effect=changed):
            row = self.run_job()["rows"][IP]
        self.assertEqual(row["state"], "fail")
        self.assertIn("变化", row["message"])
        self.assertFalse(list(self.root.rglob("应用日志/*.txt")))

    def test_no_records_unsupported_permission_and_truncated_response_are_distinct(self):
        for reply, hint in (
            ((0, b"", b""), "没有"),
            ((0, entry("not ours", uid=12345), b""), "没有"),
            ((1, b"", b"logcat: unrecognized option '--uid'"), "不支持"),
            ((1, b"", b"Permission denied"), "权限"),
            ((1, b"", b"error: device unauthorized"), "未授权"),
            ((0, entry("private") + entry("truncated")[:-2], b""), "不完整"),
            ((0, b"not a binary logcat record", b""), "格式"),
        ):
            with self.subTest(hint=hint):
                self.reply[IP] = reply
                row = self.run_job()["rows"][IP]
                self.assertEqual(row["state"], "fail", row)
                self.assertIn(hint, row["message"])
                self.assertNotIn("private", row["message"])
                self.assertNotIn("path", row["data"])
        self.assertEqual(len(self.captures), 7)
        self.assertFalse(list(self.root.rglob("应用日志/*.txt")))

    def test_cancel_after_read_does_not_publish(self):
        def cancel(args, timeout):
            self.panel.cancel.set()
            return self.reply[IP]

        with patch.object(DeviceOps, "_read_output", side_effect=cancel):
            row = self.run_job()["rows"][IP]
        self.assertEqual(row["state"], "cancel")
        self.assertFalse(list(self.root.rglob("应用日志/*.txt")))

    def test_user_change_during_capture_does_not_publish(self):
        def switch_user(args, timeout):
            self.users[IP] = "10"
            self.listing[IP] = "package:org.example.app uid:1010123"
            return self.reply[IP]

        with patch.object(DeviceOps, "_read_output", side_effect=switch_user):
            row = self.run_job()["rows"][IP]
        self.assertEqual(row["state"], "fail")
        self.assertFalse(list(self.root.rglob("应用日志/*.txt")))
