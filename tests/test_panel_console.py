"""Offline tests of panel requests, the one-shot timer and cache-only safeguards."""

import threading
import unittest
from unittest.mock import patch

from engine.console import Console
from engine.install_core import Installation, _Failure
from engine.operations import DeviceOps
from test_jobs_support import scratch


IP = "192.0.2.30"
PKG = "org.example.board"
HELP = "  clear [--user USER_ID] [--cache-only] PACKAGE"
PROBE = [(0, "10"), (0, "package:" + PKG + " versionCode:37"), (0, "10")]


class PanelConsole(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.c = Console(scratch(self), self.events.append)
        self.addCleanup(self.c.shutdown)
        self.ask = self.c.handle
        self.ask({"cmd": "add", "text": IP})
        self.adb = self.c.db.root / "adb.exe"
        self.adb.touch()
        self.c.db.prefs["adb"] = str(self.adb)
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.ready = self.enterContext(patch.object(Installation, "wait_ready", return_value=()))
        self.command = self.enterContext(patch.object(Installation, "command"))
        self.reboot = self.enterContext(patch.object(DeviceOps, "_reboot", return_value="重启已核实"))

    def request(self, action, **params):
        return self.ask(dict(cmd="run", action=action, ips=[IP], **params))

    def finish(self):
        self.c.thread.join(3)
        self.assertFalse(self.c.thread.is_alive())
        self.assertEqual(self.events[-1]["event"], "done")
        return self.events[-1]["job"]["rows"][IP]

    def test_no_writes_without_exact_authorization(self):
        for action in ("brightness", "volume", "timeout", "sleep", "wake", "timedReboot", "clearCache"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.request(action, confirmed=1)
        with self.assertRaises(ValueError):
            self.request("clearCache", confirmed=True, package=PKG)
        self.ready.assert_not_called()

    def test_invalid_values_are_rejected_before_starting_even_one_device(self):
        for key, value in (
            ("brightness", 0), ("volume", 101), ("timeout", 32), ("wake", 1), ("sleep", False),
            ("panelStatus", 5), ("timedReboot", True), ("timedReboot", 0), ("timedReboot", 1441),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.request(key, value=value, confirmed=True)
        for pkg in ("android", "com.test -p", [], 123, ""):
            with self.assertRaises(ValueError):
                self.request("timedReboot", value=1, restartPackage=pkg, confirmed=True)
        self.assertFalse(self.events)

    def test_status_and_manual_actions_flow_to_history(self):
        with patch("engine.extras.panels.run_panel", return_value=("读取成功", {"panel": {"power": "亮屏"}})) as op:
            for key, value in (("panelStatus", None), ("wake", None), ("sleep", None),
                               ("volume", 0), ("brightness", 42), ("timeout", 60)):
                job = self.request(key, value=value, confirmed=key != "panelStatus")
                self.assertTrue(job["target"])
                row = self.finish()
                self.assertEqual(row["state"], "ok", row)
                self.assertEqual(self.c.db.history[0]["rows"][IP]["data"]["panel"]["power"], "亮屏")
                self.assertEqual(op.call_args.args[2], key)
                self.assertEqual(op.call_args.args[3].get("value"), value)
        self.command.assert_not_called()

    def test_cache_help_is_required_on_both_reads_and_never_uses_plain_clear(self):
        for help_text in ("clear [--user USER_ID] PACKAGE", "help --cache-only", "clear PACKAGE\n--cache-only"):
            self.command.side_effect = [(0, help_text)]
            self.request("appPlan", operation="clearCache", package=PKG)
            self.assertEqual(self.finish()["state"], "fail")
        for help_text in ("clear [--user USER_ID] PACKAGE", HELP):
            self.command.reset_mock()
            self.command.side_effect = [(0, HELP), *PROBE, (0, help_text), *PROBE, (0, "Success")]
            job = self.request("appPlan", operation="clearCache", package=PKG)
            self.assertEqual(self.finish()["state"], "ok")
            self.request("clearCache", confirmed=True, package=PKG, planId=job["id"])
            row = self.finish()
            calls = [c.args[0][3:] for c in self.command.call_args_list]
            self.assertEqual(calls[0], ["cmd", "package", "help"])
            self.assertEqual(calls[4], calls[0])
            if help_text == HELP:
                self.assertEqual(row["state"], "ok", row)
                self.assertEqual(calls[-1], ["cmd", "package", "clear", "--cache-only", "--user", "10", PKG])
                self.assertEqual(len(calls), 9)
            else:
                self.assertEqual(row["state"], "fail")
                self.assertEqual(len(calls), 5)

    def test_conflicting_clear_help_or_denial_blocks_cache_plan(self):
        for text in (HELP + "\n  clear [--user USER_ID] PACKAGE", HELP + "\nError: denied",
                     "Permission Denial: package\n" + HELP):
            with self.subTest(text=text):
                self.command.reset_mock()
                self.command.side_effect = [(255, text)]
                self.request("appPlan", operation="clearCache", package=PKG)
                self.assertIn("未清理", self.finish()["message"])
                self.assertEqual(self.command.call_count, 1)

    def test_cache_failure_does_not_retry_or_clear_data(self):
        for result in ((0, "Failed"), (1, "Success"), (0, ""), (0, "Success\nError: denied")):
            self.command.reset_mock()
            self.command.side_effect = [(0, HELP), *PROBE, (0, HELP), *PROBE, result]
            job = self.request("appPlan", operation="clearCache", package=PKG)
            self.finish()
            self.request("clearCache", confirmed=True, package=PKG, planId=job["id"])
            row = self.finish()
            self.assertEqual(row["state"], "fail")
            self.assertIn("待核实", row["message"])
            self.assertEqual(self.command.call_count, 9)

    def test_timer_cancellation_and_session_conflict_do_not_connect(self):
        with patch.object(self.c.screens, "snapshot", return_value={IP: {}}):
            for action, value in [("timedReboot", 1), ("sleep", None)]:
                with self.assertRaisesRegex(ValueError, "投屏"):
                    self.request(action, confirmed=True, value=value)
        job = self.request("timedReboot", value=1440, confirmed=True)
        self.assertEqual(job["dueAt"], job["start"] + 86400)
        self.ask(dict(cmd="cancel"))
        self.assertEqual(self.finish()["state"], "cancel")
        self.ready.assert_not_called()
        self.reboot.assert_not_called()
        self.assertIsNone(Console(self.c.db.root, self.fail).handle(dict(cmd="init"))["job"])

    def expired_timer(self, package=PKG):
        from engine import jobs

        with patch.object(jobs, "wait_for_reboot", return_value=True):
            params = dict(restartPackage=package) if package else {}
            self.request("timedReboot", value=1, confirmed=True, **params)
            return self.finish()

    def test_optional_launch_only_after_recovery_and_matching_package(self):
        self.command.side_effect = [*PROBE, *PROBE, (0, "Status: ok\nActivity: org.example.board/.Main")]
        row = self.expired_timer()
        self.assertEqual(row["state"], "ok", row)
        self.assertIn("启动", row["message"])
        self.reboot.assert_called_once_with(IP)
        self.assertEqual(self.command.call_args.args[0][-1], PKG)
        self.assertEqual(self.command.call_count, 7)

    def test_missing_package_blocks_reboot_and_new_version_blocks_launch(self):
        self.command.side_effect = [(0, "10"), (0, "package:org.other.app versionCode:1")]
        self.assertEqual(self.expired_timer()["state"], "fail")
        self.reboot.assert_not_called()
        self.command.reset_mock()
        changed = [(0, "10"), (0, "package:" + PKG + " versionCode:38"), (0, "10")]
        self.command.side_effect = [*PROBE, *changed]
        row = self.expired_timer()
        self.assertEqual(row["state"], "fail")
        self.assertIn("已重启", row["message"])
        self.reboot.assert_called_once()
        self.assertEqual(self.command.call_count, 6)

    def test_no_launch_after_unconfirmed_reboot_and_no_app_access_if_unspecified(self):
        self.assertEqual(self.expired_timer(None)["state"], "ok")
        self.command.assert_not_called()
        self.reboot.side_effect = _Failure("未能确认重启")
        self.command.side_effect = PROBE
        self.assertEqual(self.expired_timer()["state"], "fail")
        self.assertEqual(self.command.call_count, 3)

    def test_clock_change_and_sleep_cannot_trigger_an_early_or_stale_reboot(self):
        from engine import jobs

        cancel = threading.Event()
        for wall, elapsed, expected in ((1001, 201, True), (1061, 261, False),
                                        (950, 20, False), (900, 201, False)):
            with self.subTest(wall=wall), patch("engine.jobs.time.time", return_value=wall), \
                    patch("engine.jobs.time.monotonic", return_value=elapsed):
                self.assertEqual(jobs.wait_for_reboot(1000, 200, cancel), expected)

    def test_expired_schedule_fails_without_dispatch(self):
        with patch("engine.jobs.wait_for_reboot", return_value=False):
            self.request("timedReboot", value=1, confirmed=True)
            row = self.finish()
        self.assertEqual(row["state"], "fail")
        self.assertIn("过期", row["message"])
        self.ready.assert_not_called()
