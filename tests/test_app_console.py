"""Offline command-channel checks for the app review and confirmation flow."""

import csv
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.console import Console
from test_jobs_support import scratch


A, B, C = "192.0.2.11", "192.0.2.12", "192.0.2.13"
PACKAGE = "org.example.panel"
TARGETS = {
    A: {"userId": "0", "versionCode": "9007199254740993"},
    B: {"userId": "10", "versionCode": "7"},
}


class AppConsoleTests(unittest.TestCase):
    def setUp(self):
        self.root = scratch(self)
        self.events = []
        self.console = Console(self.root, self.events.append)
        self.ask = self.console.handle
        adb = self.root / "adb.exe"
        adb.touch()
        self.console.db.prefs["adb"] = str(adb)
        self.ask(dict(cmd="add", text="\n".join([A, B, C])))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.enterContext(patch("engine.console.extras.run_extra", self.simulate))
        self.writes = []

    def simulate(self, action, ips, options, emit, cancel):
        if action == "appPlan":
            for ip in ips:
                if ip in TARGETS:
                    emit(ip, "ok", "可执行", dict(TARGETS[ip]))
                else:
                    emit(ip, "fail", "未找到第三方应用", {})
        else:
            self.writes.append((action, ips, options))
            for ip in ips:
                emit(ip, "ok", "回读成功", dict(TARGETS[ip]))

    def complete(self, req):
        job = self.ask(req)
        self.console.thread.join(3)
        self.assertFalse(self.console.thread.is_alive())
        self.assertEqual(self.events[-1]["event"], "done")
        self.assertEqual(job["id"], self.events[-1]["job"]["id"])
        return self.events[-1]["job"]

    def plan(self, action="uninstall", ips=None):
        job = self.complete(
            dict(cmd="run", action="appPlan", operation=action, package=PACKAGE, ips=ips or [A, B, C])
        )
        self.assertEqual((job["operation"], job["target"]), (action, PACKAGE))
        return dict(cmd="run", action=action, package=PACKAGE, ips=[A, B],
                    confirmed=True, confirmPackage=PACKAGE, planId=job["id"])

    def test_each_operation_requires_its_own_preview_and_uses_only_server_results(self):
        for action, title in [("launch", "批量启动"), ("stopApp", "批量停止"), ("uninstall", "批量卸载")]:
            with self.subTest(action=action):
                req = self.plan(action)
                if action != "uninstall":
                    del req["confirmPackage"]
                self.assertEqual(self.events[-1]["job"]["title"], title + "预检")
                job = self.complete(dict(req, expected={C: TARGETS[A]}))
                self.assertEqual(job["title"], title)
                self.assertEqual(job["target"], PACKAGE)
                self.assertEqual(list(job["rows"]), [A, B])
                self.assertEqual(self.writes[-1][2]["expected"], TARGETS)
                with Path(job["csv"]).open(encoding="utf-8-sig") as f:
                    rows = list(csv.DictReader(f))
                self.assertEqual([r["目标"] for r in rows], [PACKAGE, PACKAGE])
                self.assertEqual([r["读取版本"] for r in rows], ["9007199254740993", "7"])
                with self.assertRaises(ValueError):
                    self.ask(req)
        self.assertEqual(len(self.writes), 3)

    def test_changed_inputs_or_missing_confirmation_never_dispatch(self):
        for changes in (
            dict(ips=[A]), dict(ips=[A, B, C]), dict(ips=[A, A, B]),
            dict(confirmed=1), dict(action="launch"), dict(planId="stale"),
            dict(package="org.example.other"), dict(confirmPackage=None),
            dict(confirmPackage=PACKAGE.upper()),
        ):
            with self.subTest(changes=changes):
                req = self.plan()
                with self.assertRaises(ValueError):
                    self.ask({**req, **changes})
        self.assertFalse(self.writes)

    def test_earlier_plan_cannot_be_replayed_after_another_plan_or_restart(self):
        first = self.plan()
        second = self.plan()
        with self.assertRaises(ValueError):
            self.ask(first)
        restarted = Console(self.root, self.events.append)
        with self.assertRaises(ValueError):
            restarted.handle(second)
        self.assertFalse(self.writes)

    def test_all_excluded_and_invalid_inputs_fail_without_dispatch(self):
        req = self.plan(ips=[C])
        with self.assertRaises(ValueError):
            self.ask(dict(req, ips=[C]))
        for change in [dict(operation="install"), dict(package="invalid;cmd"), dict(package=None)]:
            with self.assertRaises(ValueError):
                self.ask({**req, "action": "appPlan", "operation": "launch", **change})
        self.assertFalse(self.writes)

    def test_expiry_uses_elapsed_time(self):
        with patch("engine.console.time.monotonic", return_value=100):
            req = self.plan()
        with patch("engine.console.time.monotonic", return_value=400):
            with self.assertRaises(ValueError):
                self.ask(req)
        self.assertFalse(self.writes)

    def test_remove_and_readd_or_settings_change_invalidate_approval(self):
        req = self.plan()
        self.ask(dict(cmd="remove", ips=[A]))
        self.ask(dict(cmd="add", text=A))
        with self.assertRaises(ValueError):
            self.ask(req)
        req = self.plan()
        self.ask(dict(cmd="settings", settings=self.console.db.prefs))
        with self.assertRaises(ValueError):
            self.ask(req)
        self.assertFalse(self.writes)

    def test_canceled_plan_cannot_authorize_partial_results(self):
        def canceled(action, ips, options, emit, cancel):
            emit(A, "ok", "可执行", dict(TARGETS[A]))
            emit(B, "cancel", "已停止", {})

        with patch("engine.console.extras.run_extra", canceled):
            req = self.plan(ips=[A, B])
        with self.assertRaises(ValueError):
            self.ask(dict(req, ips=[A]))
        self.assertFalse(self.writes)

    def test_runner_interruption_or_late_cancel_discards_completed_rows(self):
        for reason in ("missing", "exception", "late cancel"):
            def interrupted(action, ips, options, emit, cancel):
                emit(A, "ok", "可执行", dict(TARGETS[A]))
                if reason == "exception":
                    raise RuntimeError("interrupted")
                if reason == "late cancel":
                    emit(B, "fail", "未安装", {})
                    cancel.set()

            with self.subTest(reason=reason):
                with patch("engine.console.extras.run_extra", interrupted):
                    req = self.plan(ips=[A, B])
                self.assertTrue(self.events[-1]["job"].get("interrupted"))
                with self.assertRaises(ValueError):
                    self.ask(dict(req, ips=[A]))
        self.assertFalse(self.writes)

    def test_screen_session_blocks_stop_and_uninstall_even_after_preview(self):
        for action in ["stopApp", "uninstall"]:
            req = self.plan(action)
            with patch.object(self.console.screens, "snapshot", return_value={A: {}}):
                with self.assertRaisesRegex(ValueError, "投屏"):
                    self.ask(req)
        self.assertFalse(self.writes)
