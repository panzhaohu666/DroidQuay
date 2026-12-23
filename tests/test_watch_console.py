"""Opt-in background status checks must yield to foreground jobs."""

import csv
import threading
import unittest
from unittest.mock import patch

from engine.console import Console
from engine.install_core import Installation
from engine import archives
from test_jobs_support import scratch

A, B = "192.0.2.16", "192.0.2.17"


class WatchConsole(unittest.TestCase):
    def setUp(self):
        self.root = scratch(self)
        self.adb = self.root / "adb.exe"
        self.adb.touch()
        self.messages = []
        self.first = threading.Event()

        def send(msg):
            self.messages.append(msg)
            if msg["event"] == "monitor":
                self.first.set()

        def fake(args, timeout):
            return (
                (0, "connected to " + args[1])
                if args[0] == "connect"
                else (0, "device")
            )

        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.command = self.enterContext(
            patch.object(Installation, "command", side_effect=fake)
        )
        self.c = Console(self.root, send)
        self.addCleanup(self.c.shutdown)
        self.ask = self.c.handle
        self.ask(dict(cmd="add", text=A + "," + B))
        self.ask(dict(cmd="settings", settings=dict(adb=str(self.adb))))
        self.request = dict(cmd="startMonitor", confirmed=True, ips=[A], interval=30)

    def start(self):
        info = self.ask(self.request)
        self.assertTrue(info["active"])
        self.assertTrue(self.first.wait(3))
        self.assertEqual(self.messages[-1]["generation"], info["generation"])
        self.first.clear()

    def test_needs_confirmation_and_registered_targets(self):
        self.assertFalse(self.ask(dict(cmd="init"))["monitor"]["active"])
        for bad in (dict(confirmed=1), dict(ips=[]), dict(ips=[A, "192.0.2.113"])):
            with self.assertRaises(ValueError):
                self.ask(dict(self.request, **bad))
        self.command.assert_not_called()
        with self.assertRaises(ValueError):
            Console(self.root, self.fail, demo=True).handle(self.request)

    def test_temporary_and_prevents_editing_active_target_or_changing_adb(self):
        self.start()
        with self.assertRaisesRegex(ValueError, "自动刷新"):
            self.ask(dict(cmd="remove", ips=[A]))
        with self.assertRaisesRegex(ValueError, "自动刷新"):
            self.ask(dict(cmd="settings", settings=dict(adb="")))
        self.ask(dict(cmd="remove", ips=[B]))
        self.assertFalse(self.ask(dict(cmd="stopMonitor"))["active"])
        saved = Console(self.root, self.fail).handle(dict(cmd="init"))
        self.assertFalse(saved["monitor"]["active"])
        self.assertEqual(saved["history"], [])
        self.assertNotIn("online", saved["devices"][0])
        self.assertFalse((self.root / "Exports").exists())

    def test_pause_for_foreground_and_resume_after_failure(self):
        self.start()
        seen = []

        def foreground(*args):
            seen.append(self.c.monitor.snapshot()["paused"])
            raise ValueError("fixture")

        with patch("engine.console.jobs.run", side_effect=foreground):
            self.ask(dict(cmd="run", action="ping", ips=[A]))
            self.c.thread.join(4)
        self.assertEqual(seen, [True])
        self.assertTrue(self.first.wait(3))
        self.assertFalse(self.c.monitor.snapshot()["paused"])
        self.assertEqual(len(self.c.db.history), 1)

    def test_stop_during_task_prevents_restart(self):
        self.start()
        gate = threading.Event()
        self.addCleanup(gate.set)
        with patch("engine.console.jobs.run", side_effect=lambda *args: gate.wait(3)):
            self.ask(dict(cmd="run", action="ping", ips=[A]))
            self.assertTrue(self.c.monitor.snapshot()["paused"])
            self.assertFalse(self.ask(dict(cmd="stopMonitor"))["active"])
            gate.set()
            self.c.thread.join(4)
        self.assertFalse(self.c.monitor.snapshot()["active"])
        self.assertFalse(self.first.is_set())

    def test_resume_error_does_not_hide_completed_job(self):
        self.start()
        with (
            patch.object(self.c.monitor, "resume", side_effect=RuntimeError("thread")),
            patch("engine.console.jobs.run", return_value={}),
        ):
            self.ask(dict(cmd="run", action="ping", ips=[A]))
            self.c.thread.join(4)
        self.assertEqual(self.messages[-1]["event"], "done")
        self.assertIn("自动刷新", self.messages[-1]["warning"])
        self.assertFalse(self.messages[-1]["monitor"]["active"])

    def test_csv_round_trip_preserves_preflight_and_reconnects_and_old_format(self):
        row = dict(
            state="fail",
            start=2,
            end=4,
            message="未提交",
            data=dict(preflight="空间不足", reconnects=2),
        )
        job = dict(
            title="安装应用",
            action="install",
            start=1,
            target="",
            id="abc",
            rows={A: row},
        )
        self.c.export(job, self.root)
        previous = self.root / "previous.csv"
        with open(job["csv"], encoding="utf-8-sig", newline="") as fp:
            rows = list(csv.reader(fp))
        with previous.open("w", encoding="utf-8-sig", newline="") as fp:
            csv.writer(fp).writerows([r[:12] for r in rows])
        self.assertEqual(archives.read_report(previous)["failed"], [A])
        new = archives.read_report(job["csv"])["rows"][0]
        self.assertEqual(new["preflight"], "空间不足")
        self.assertEqual(new["reconnects"], "2")
