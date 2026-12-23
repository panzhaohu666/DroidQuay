"""Opt-in ADB freshness checks with simulated devices and no child processes."""

import queue
import threading
import unittest
from unittest.mock import patch

from engine.install_core import Installation
from engine.monitor import Monitor
from test_jobs_support import scratch


A, B = "192.0.2.50", "192.0.2.51"


def online(service, args, timeout):
    if args[0] == "connect":
        return 0, f"* daemon started successfully\nconnected to {args[1]}"
    return 0, "device"


class MonitorTests(unittest.TestCase):
    def setUp(self):
        adb = scratch(self) / "adb.exe"
        adb.touch()
        self.adb = str(adb)
        self.events = queue.Queue()
        self.calls = []
        self.reply = online

        def command(service, args, timeout):
            self.calls.append((service.check_only, args))
            return self.reply(service, args, timeout)

        self.enterContext(
            patch("subprocess.Popen", side_effect=AssertionError("Unexpected process"))
        )
        self.enterContext(patch.object(Installation, "command", command))
        self.monitor = Monitor(self.events.put)
        self.addCleanup(self.monitor.stop)

    def test_initially_idle_and_rejects_invalid_requests_without_device_contact(self):
        self.assertFalse(self.monitor.snapshot()["active"])
        self.assertFalse(self.monitor.pause()["paused"])
        self.assertFalse(self.monitor.resume()["active"])
        for ips, adb, interval in (
            ([], self.adb, 60),
            ([A, "192.0.2.3:5556"], self.adb, 60),
            ([A, "host"], self.adb, 60),
            ([A], None, 60),
            ([A], "adb.exe", 60),
            ([A], self.adb + ".missing", 60),
            ([A], self.adb, 1),
            ([A], self.adb, 60.0),
        ):
            with (
                self.subTest(ips=ips, interval=interval),
                self.assertRaises(ValueError),
            ):
                self.monitor.start(ips, adb, interval)
        self.assertFalse(self.monitor.snapshot()["active"])
        self.assertEqual(self.calls, [])

    def test_failed_background_start_is_recoverable(self):
        with patch.object(
            threading.Thread, "start", side_effect=RuntimeError("failed")
        ):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                self.monitor.start([A], self.adb)
        self.assertFalse(self.monitor.snapshot()["active"])
        self.assertFalse(self.calls)
        self.monitor.start([B], self.adb)
        self.assertEqual(self.events.get(timeout=3)["ip"], B)

    def test_worker_limit_is_reported_and_next_round_can_resume(self):
        with patch(
            "engine.monitor.ThreadPoolExecutor.submit",
            side_effect=RuntimeError("no worker"),
        ):
            self.monitor.start([A, B], self.adb)
            errors = [self.events.get(timeout=2) for _ in range(2)]
            self.assertEqual({e["ip"] for e in errors}, {A, B})
            self.assertTrue(
                all(
                    e["status"] == "error" and "no worker" in e["message"]
                    for e in errors
                )
            )
            self.assertFalse(self.calls)
            self.monitor.pause()
        self.monitor.resume()
        self.assertEqual(self.events.get(timeout=3)["status"], "online")

    def test_only_targets_chosen_device_normalizes_port_and_uses_read_only_commands(
        self,
    ):
        info = self.monitor.start([A, A + ":5555"], self.adb)
        self.assertEqual(info["interval"], 60)
        self.assertEqual(info["ips"], [A])
        self.assertTrue(info["active"])
        self.assertFalse(info["paused"])
        info["ips"].append(B)
        self.assertEqual(self.monitor.snapshot()["ips"], [A])
        with self.assertRaises(ValueError):
            self.monitor.start([B], self.adb)
        event = self.events.get(timeout=3)
        self.assertEqual(event["generation"], info["generation"])
        self.assertEqual(event["event"], "monitor")
        self.assertEqual(event["ip"], A)
        self.assertEqual(event["status"], "online")
        self.assertTrue(event["online"])
        self.assertGreater(event["seen"], 0)
        stopped = self.monitor.stop()
        self.assertFalse(stopped["active"])
        self.assertEqual(stopped["ips"], [])
        self.assertNotEqual(stopped["generation"], info["generation"])
        self.assertEqual(
            self.calls,
            [
                (True, ["connect", A + ":5555"]),
                (True, ["-s", A + ":5555", "get-state"]),
            ],
        )

    def test_state_requires_get_state_and_real_target_acknowledgement(self):
        for stage, rc, text, status, expected in (
            ("connect", 0, f"connected to {B}:5555", "error", None),
            ("connect", 0, f"failed to authenticate to {A}", "unauthorized", None),
            ("connect", 1, "cannot connect to daemon", "error", None),
            ("connect", 0, "failed to connect to target", "offline", False),
            ("state", 0, "offline", "offline", False),
            ("state", 1, "error: device unauthorized", "unauthorized", None),
            ("state", 1, "device", "error", None),
            ("state", 0, "recovery", "error", None),
            ("state", 0, "device", "online", True),
        ):
            with self.subTest(stage=stage, text=text):

                def reply(service, args, timeout):
                    if stage == "state" and args[0] == "connect":
                        return 0, f"already connected to {args[1]}"
                    return rc, text

                self.reply = reply
                self.monitor.start([A], self.adb, 30)
                event = self.events.get(timeout=3)
                self.monitor.stop()
                self.assertEqual(event["status"], status)
                self.assertIs(event["online"], expected)
                self.assertTrue(event["message"])
                self.assertTrue(self.events.empty())

    def test_local_error_does_not_mark_device_offline_or_stop_other_queries(self):
        def reply(service, args, timeout):
            if args[1].startswith(A):
                raise OSError("本机工具无法启动")
            return online(service, args, timeout)

        self.reply = reply
        self.monitor.start([A, B], self.adb, 120)
        rows = {
            row["ip"]: row for row in (self.events.get(timeout=3) for _ in range(2))
        }
        self.assertIsNone(rows[A]["online"])
        self.assertEqual(rows[A]["status"], "error")
        self.assertIn("本机工具无法启动", rows[A]["message"])
        self.assertTrue(rows[B]["online"])

    def test_pause_cancels_inflight_clients_and_resume_rechecks_same_targets(self):
        entered, finished = threading.Event(), threading.Event()

        def delayed(service, args, timeout):
            entered.set()
            service.cancel.wait(3)
            finished.set()
            service.check()
            return online(service, args, timeout)

        self.reply = delayed
        initial = self.monitor.start([A], self.adb)
        self.assertTrue(entered.wait(3))
        paused = self.monitor.pause()
        self.assertTrue(finished.is_set())
        self.assertTrue(paused["paused"] and paused["active"])
        self.assertEqual(self.calls, [(True, ["connect", A + ":5555"])])
        self.assertTrue(self.events.empty())
        self.reply = online
        self.assertEqual(self.monitor.resume(), initial)
        self.assertEqual(self.events.get(timeout=3)["ip"], A)
        self.assertEqual(self.monitor.resume(), initial)
        self.monitor.pause()
        self.monitor.stop()
        self.assertFalse(self.monitor.resume()["active"])
        self.assertEqual(len(self.calls), 3)

    def test_stop_drains_at_most_three_workers_and_ignores_late_results(self):
        started = threading.Event()
        lock = threading.Lock()
        running = 0

        def delayed(service, args, timeout):
            nonlocal running
            with lock:
                running += 1
                if running == 3:
                    started.set()
            service.cancel.wait(3)
            with lock:
                running -= 1
            return online(service, args, timeout)

        self.reply = delayed
        first = self.monitor.start([f"192.0.2.{i}" for i in range(1, 51)], self.adb)
        self.assertTrue(started.wait(3))
        self.monitor.stop()
        self.assertEqual(running, 0)
        self.assertTrue(self.events.empty())
        self.assertEqual(len(self.calls), 3)
        self.reply = online
        second = self.monitor.start([B], self.adb)
        self.assertNotEqual(first["generation"], second["generation"])
        self.assertEqual(self.events.get(timeout=3)["generation"], second["generation"])

    def test_next_round_waits_for_previous_and_recovers_without_touching_other_devices(
        self,
    ):
        waits = []

        def reply(service, args, timeout):
            if not waits:
                real_wait = service.cancel.wait

                def fast_wait(seconds):
                    waits.append(seconds)
                    return False if len(waits) == 1 else real_wait(seconds)

                service.cancel.wait = fast_wait
                return 1, "connection refused"
            return online(service, args, timeout)

        self.reply = reply
        self.monitor.start([A], self.adb, 120)
        self.assertEqual(self.events.get(timeout=3)["status"], "offline")
        self.assertEqual(self.events.get(timeout=3)["status"], "online")
        self.monitor.stop()
        self.assertEqual(waits[0], 120)
        self.assertEqual(len(self.calls), 3)
