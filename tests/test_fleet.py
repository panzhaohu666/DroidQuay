"""Mixed-fleet regressions through the desktop dispatcher. No ADB or network."""

from collections import Counter
import threading
import unittest
from unittest.mock import patch

from engine.console import Console
from engine.install_core import Installation
from test_apkmeta import apk, manifest
from test_jobs_support import scratch


class Fleet(unittest.TestCase):
    def setUp(self):
        self.process = self.enterContext(
            patch("subprocess.Popen", side_effect=AssertionError)
        )
        self.network = self.enterContext(
            patch("socket.socket.connect", side_effect=AssertionError)
        )
        path = scratch(self)
        adb = path / "adb.exe"
        adb.touch()
        self.apk = path / "panel.apk"
        self.apk.write_bytes(apk(manifest(ver="2.4.0")).getvalue())
        self.events = []
        self.panel = Console(path, self.events.append)
        self.ask = self.panel.handle
        self.packages = self.ask(dict(cmd="inspect", paths=[str(self.apk)]))
        self.adb = str(adb)
        self.lock = threading.Lock()
        self.installs = []
        self.connects = Counter()
        self.active = self.peak = 0
        self.stall = False
        self.waiting = threading.Event()
        self.release = threading.Event()

        def accelerated(*args):
            # Keep the production scheduler and only shorten device retry delays.
            return Installation(*args, interval=0.01, ready_timeout=0.15)

        self.enterContext(patch("engine.jobs.Installation", side_effect=accelerated))
        self.adb_calls = self.enterContext(
            patch.object(Installation, "command", side_effect=self.command)
        )
        self.addCleanup(self.panel.shutdown)
        self.addCleanup(self.release.set)

    def configure(self, count, parallel):
        self.ips = [f"192.0.2.{i}" for i in range(1, count + 1)]
        (
            self.offline,
            self.denied,
            self.full,
            self.current,
            self.rebooting,
            self.lost,
        ) = self.ips[:6]
        self.updated = {self.current}
        self.parallel = parallel
        self.first_wave = threading.Barrier(parallel, timeout=5)
        self.ask(dict(cmd="settings", settings=dict(adb=self.adb, parallel=parallel)))
        self.ask(dict(cmd="add", text="\n".join(self.ips)))

    def command(self, args, timeout):
        ip = args[1].split(":")[0]
        self.assertIn(ip, self.ips)
        self.assertEqual(args[1], ip + ":5555")
        if args[0] == "connect":
            with self.lock:
                self.connects[ip] += 1
                attempt = self.connects[ip]
            if self.stall:
                self.waiting.set()
                self.assertTrue(self.release.wait(5))
            if ip == self.offline or (ip == self.rebooting and attempt <= 2):
                return 1, "connection timed out"
            if ip == self.denied:
                return 1, "failed to authenticate"
            return 0, "connected to " + args[1]
        self.assertEqual(args[0], "-s")
        if args[2] == "install":
            self.assertEqual(args[3:], ["-r", str(self.apk)])
            with self.lock:
                self.installs.append(ip)
                first = len(self.installs) <= self.parallel
                self.active += 1
                self.peak = max(self.peak, self.active)
            try:
                # Force overlap rather than relying on sleeps or machine speed.
                if first:
                    self.first_wave.wait()
                with self.lock:
                    self.updated.add(ip)
                # The package was applied before the reply went missing.
                return (1, "error: closed") if ip == self.lost else (0, "Success")
            finally:
                with self.lock:
                    self.active -= 1
        if args[2:] == ["shell", "df", "-k", "/data"]:
            if ip == self.full:
                return 0, "fs 2097152 2097152 0 100% /data"
            return 0, "fs 2097152 1048576 1048576 50% /data"
        if args[2:] == ["shell", "dumpsys", "package", "org.example.app"]:
            with self.lock:
                version = "2.4.0" if ip in self.updated else "2.3.0"
            return 0, "versionCode=31\nversionName=" + version
        return 0, {
            "get-state": "device",
            "shell getprop sys.boot_completed": "1",
            "shell pm path android": "package:/system/framework/framework-res.apk",
            "shell pm path org.example.app": "package:/data/app/panel/base.apk",
        }[" ".join(args[2:])]

    def batch(self, action):
        self.events.clear()
        self.connects.clear()
        request = dict(cmd="run", action=action, ips=self.ips, packages=self.packages)
        started = self.ask(dict(request, confirmed=action == "install"))
        if self.stall:
            self.assertTrue(self.waiting.wait(5))
            self.ask(dict(cmd="cancel"))
            self.release.set()
        self.panel.thread.join(10)
        self.assertFalse(self.panel.thread.is_alive())
        self.process.assert_not_called()
        self.network.assert_not_called()
        self.assertEqual(self.events[-1]["event"], "done")
        self.assertFalse(self.events[-1]["warning"])
        job = self.events[-1]["job"]
        self.assertEqual(job["id"], started["id"])
        finals = [
            ev["ip"]
            for ev in self.events
            if ev["event"] == "progress"
            and ev["row"]["state"] in {"ok", "skip", "cancel", "fail"}
        ]
        self.assertCountEqual(finals, self.ips)
        report = self.ask(dict(cmd="readReport", path=job["csv"]))
        self.assertEqual([r["ip"] for r in report["rows"]], self.ips)
        failed = [
            ip for ip, r in job["rows"].items() if r["state"] in {"fail", "cancel"}
        ]
        self.assertEqual(report["failed"], failed)
        return job["rows"]

    def mixed(self, count, parallel):
        """Each wave has 3 blocked devices, 1 up to date and count - 4 eligible."""
        self.configure(count, parallel)
        expected = dict.fromkeys(self.ips, "ok")
        for ip in [self.offline, self.denied, self.full]:
            expected[ip] = "fail"
        expected[self.current] = "skip"
        eligible = [ip for ip in self.ips if expected[ip] == "ok"]
        for wave, action in enumerate(("check", "install", "install")):
            rows = self.batch(action)
            self.assertEqual({ip: r["state"] for ip, r in rows.items()}, expected)
            self.assertIn("超时", rows[self.offline]["message"])
            self.assertIn("授权", rows[self.denied]["message"])
            self.assertEqual(self.connects[self.denied], 1)
            self.assertIn("不足", rows[self.full]["data"]["preflight"])
            self.assertEqual(self.connects[self.rebooting], 3)
            self.assertEqual(rows[self.rebooting]["data"]["reconnects"], 2)
            self.assertEqual(self.connects[self.lost], 2 if wave == 1 else 1)
            self.assertCountEqual(self.installs, [] if action == "check" else eligible)
            for ip, row in rows.items():
                data = row["data"]
                installed = action == "install" and expected[ip] == "ok"
                self.assertEqual(data["installAttempts"], int(installed))
                if installed:
                    self.assertEqual(data["beforeVersion"], "2.3.0 (31)")
                    self.assertEqual(data["afterVersion"], "2.4.0 (31)")
                else:
                    self.assertFalse(data.get("afterVersion"))
            if action == "install":
                for ip in eligible:
                    expected[ip] = "skip"
        self.assertEqual(self.peak, parallel)

    def test_10_devices_serial(self):
        self.mixed(10, 1)

    def test_ten_devices_ten_packages_resume_after_partial_rejection(self):
        self.configure(10, 2)
        names = {}
        for i in range(10):
            name = f"org.example.panel{i}"
            path = self.apk.with_name(f"panel {i}.apk")
            path.write_bytes(apk(manifest(package=name, ver="2.4.0")).getvalue())
            names[str(path)] = name
        self.packages = self.ask(dict(cmd="inspect", paths=list(names)))
        rejected = self.ips[3], "org.example.panel4"
        attempts, updated = Counter(), set()

        def dispatch(args, timeout):
            ip = args[1].split(":")[0]
            self.assertIn(ip, self.ips)
            if args[0] == "connect":
                return 0, "connected to " + args[1]
            if args[2:5] == ["shell", "pm", "path"]:
                return 0, "package:/data/app/example.apk"
            if args[2:5] == ["shell", "dumpsys", "package"]:
                with self.lock:
                    current = (ip, args[-1]) in updated
                return 0, "versionCode=31\nversionName=" + (
                    "2.4.0" if current else "2.3.0"
                )
            if args[2] == "install":
                target = ip, names[args[-1]]
                with self.lock:
                    attempts[target] += 1
                    if target == rejected and attempts[target] == 1:
                        return 1, "Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]"
                    updated.add(target)
                return 0, "Success"
            if args[2:] == ["shell", "df", "-k", "/data"]:
                return 0, "fs 2097152 1048576 1048576 50% /data"
            return self.command(args, timeout)

        self.adb_calls.side_effect = dispatch
        rows = self.batch("install")
        self.assertEqual(
            Counter(r["state"] for r in rows.values()), {"ok": 9, "fail": 1}
        )
        self.assertEqual(rows[rejected[0]]["data"]["packageIndex"], 5)
        self.assertEqual(len(updated), 94)
        rows = self.batch("install")
        self.assertEqual(
            Counter(r["state"] for r in rows.values()), {"ok": 1, "skip": 9}
        )
        self.assertEqual(rows[rejected[0]]["data"]["installAttempts"], 6)
        self.assertEqual(len(updated), 100)
        self.assertTrue(
            all(r["state"] == "skip" for r in self.batch("install").values())
        )
        self.assertEqual(attempts[rejected], 2)
        self.assertEqual(sum(attempts.values()), 101)

    def test_30_devices_two_slots(self):
        self.mixed(30, 2)

    def test_50_devices_three_slots(self):
        self.mixed(50, 3)

    def test_50_devices_cancel_while_connecting(self):
        self.configure(50, 3)
        self.stall = True
        rows = self.batch("install")
        self.assertEqual(Counter(row["state"] for row in rows.values()), {"cancel": 50})
        self.assertLessEqual(sum(self.connects.values()), 3)
        self.assertFalse(self.installs)
