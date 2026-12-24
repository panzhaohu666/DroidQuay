"""Read-only third-party app inventory through the desktop dispatcher."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.console import Console
from engine.install_core import Installation
from test_jobs_support import scratch


A, B, C = "192.0.2.41", "192.0.2.42", "192.0.2.43"
LIST = (
    "shell",
    "pm",
    "list",
    "packages",
    "-3",
    "--show-versioncode",
    "--user",
    "current",
)
LEGACY = ("shell", "pm", "list", "packages", "-3", "--user", "current")


class Inventory(unittest.TestCase):
    def setUp(self):
        root = scratch(self)
        adb = root / "adb.exe"
        adb.touch()
        self.events = []
        self.responses = {}
        self.calls = []
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError))
        self.enterContext(patch.object(Installation, "command", side_effect=self.command))
        self.panel = Console(root, self.events.append)
        self.addCleanup(self.panel.shutdown)
        self.ask = self.panel.handle
        self.ask(dict(cmd="settings", settings=dict(adb=str(adb), parallel=2)))
        self.ask(dict(cmd="add", text=",".join([A, B, C])))

    def command(self, args, timeout):
        ip = args[1].split(":")[0]
        self.assertIn(ip, (A, B, C))
        self.assertEqual(args[1], ip + ":5555")
        if args[0] == "connect":
            return 0, "connected to " + args[1]
        self.assertEqual(args[0], "-s")
        cmd = tuple(args[2:])
        readiness = {
            ("get-state",): "device",
            ("shell", "getprop", "sys.boot_completed"): "1",
            (
                "shell",
                "pm",
                "path",
                "android",
            ): "package:/system/framework/framework-res.apk",
        }
        if cmd in readiness:
            return 0, readiness[cmd]
        self.calls.append((ip, cmd))
        self.assertIn(cmd, (LIST, LEGACY))
        result = self.responses[ip, cmd]
        return result() if callable(result) else result

    def run_batch(self, ips, action="apps", **opts):
        self.events.clear()
        request = self.ask(dict(cmd="run", action=action, ips=ips, **opts))
        self.panel.thread.join(5)
        self.assertFalse(self.panel.thread.is_alive())
        done = self.events[-1]
        self.assertEqual(done["event"], "done")
        self.assertFalse(done["warning"])
        self.assertEqual(done["job"]["id"], request["id"])
        finals = [
            e
            for e in self.events
            if e["event"] == "progress" and e["row"]["state"] in ("ok", "fail", "cancel")
        ]
        self.assertCountEqual([e["ip"] for e in finals], request["rows"])
        return {e["ip"]: e for e in finals}

    def test_batch_is_per_device_and_preserves_exact_versions_only_in_progress(self):
        self.responses[A, LIST] = (
            0,
            "package:org.example.panel versionCode:9007199254740993\npackage:org.example.app versionCode:0",
        )
        self.responses[B, LIST] = (0, "")
        self.responses[C, LIST] = (1, "SecurityException: denied")
        rows = self.run_batch([A, B, C, A + ":5555"])
        self.assertCountEqual(self.calls, [(A, LIST), (B, LIST), (C, LIST)])
        self.assertEqual(
            rows[A]["extra"]["apps"],
            [
                {"name": "org.example.app", "version": "0"},
                {"name": "org.example.panel", "version": "9007199254740993"},
            ],
        )
        self.assertEqual(rows[B]["row"]["state"], "ok")
        self.assertEqual(rows[B]["extra"]["apps"], [])
        self.assertEqual(rows[C]["row"]["state"], "fail")
        self.assertNotIn("apps", rows[C]["extra"])
        job = self.events[-1]["job"]
        for content in (
            json.dumps(job),
            self.panel.db.file.read_text(encoding="utf8"),
            Path(job["csv"]).read_text(encoding="utf-8-sig"),
        ):
            self.assertNotIn("org.example.panel", content)

    def test_unsupported_version_flag_retries_read_only_without_changing_user(self):
        for response in (
            (1, "Error: Unknown option: --show-versioncode"),
            (0, "Unknown option: --show-versioncode"),
        ):
            with self.subTest(response=response):
                self.calls.clear()
                self.responses[A, LIST] = response
                self.responses[A, LEGACY] = (0, "package:org.example.app")
                event = self.run_batch([A])[A]
                self.assertEqual(self.calls, [(A, LIST), (A, LEGACY)])
                self.assertEqual(event["row"]["state"], "ok")
                self.assertIn("版本码未知", event["row"]["message"])
                self.assertEqual(event["extra"]["apps"], [{"name": "org.example.app", "version": ""}])

    def test_missing_code_in_otherwise_valid_output_is_not_an_absent_app(self):
        self.responses[A, LIST] = (
            0,
            "package:org.example.app\npackage:org.example.panel versionCode:27",
        )
        event = self.run_batch([A])[A]
        self.assertEqual(event["row"]["state"], "ok")
        self.assertIn("1 个版本码未知", event["row"]["message"])
        self.assertEqual([a["version"] for a in event["extra"]["apps"]], ["", "27"])
        self.assertEqual(self.calls, [(A, LIST)])

    def test_unreliable_list_never_becomes_an_empty_or_partial_success(self):
        for reply in (
            (1, ""),
            (0, "Error: Unknown option: --user"),
            (0, "package:org.example.app versionCode:1\ntruncated"),
            (
                0,
                "package:org.example.app versionCode:1\npackage:org.example.app versionCode:2",
            ),
            (1, "Permission denied: --show-versioncode"),
        ):
            with self.subTest(reply=reply):
                self.calls.clear()
                self.responses[A, LIST] = reply
                event = self.run_batch([A])[A]
                self.assertEqual(self.calls, [(A, LIST)])
                self.assertEqual(event["row"]["state"], "fail")
                self.assertNotIn("apps", event["extra"])

    def test_cancel_during_legacy_probe_does_not_retry_or_publish(self):
        def interrupted():
            self.panel.cancel.set()
            return 1, "Error: Unknown option: --show-versioncode"

        self.responses[A, LIST] = interrupted
        event = self.run_batch([A])[A]
        self.assertEqual(self.calls, [(A, LIST)])
        self.assertEqual(event["row"]["state"], "cancel")
        self.assertNotIn("apps", event["extra"])

    def test_partial_failure_retains_diagnostic_without_storing_package_list(self):
        self.responses[A, LIST] = (
            1,
            "package:org.example.panel versionCode:7\nError: connection lost",
        )
        event = self.run_batch([A])[A]
        self.assertEqual(event["row"]["state"], "fail")
        self.assertIn("connection lost", event["row"]["message"])
        self.assertNotIn("org.example.panel", self.panel.db.file.read_text(encoding="utf8"))

    def test_batch_scope_is_only_expanded_for_registered_app_queries(self):
        for action in ("files", "pull"):
            with self.assertRaises(ValueError):
                self.ask(dict(cmd="run", action=action, ips=[A, B], confirmed=True))
        with self.assertRaises(ValueError):
            self.ask(dict(cmd="run", action="apps", ips=[A, "192.0.2.87"]))
        for action in ("launch", "stopApp"):
            with self.assertRaises(ValueError):
                self.ask(dict(cmd="run", action=action, ips=[A, B], package="org.example.app"))
        self.assertFalse(self.calls)
        self.responses[A, LIST] = (1, "Error: Unknown option: --show-versioncode")
        for action in ("launch", "stopApp"):
            event = self.run_batch([A], action, confirmed=True, package="org.example.app")[A]
            self.assertEqual(event["row"]["state"], "fail")
        self.assertEqual(self.calls, [(A, LIST), (A, LIST)])
