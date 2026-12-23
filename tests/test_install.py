import collections
import threading
import unittest

from engine.install_core import Installation

PKG = ("中文 交付\\x,a.apk", "org.example.demo", 42, "2.3.10.79")
HOSTS = ["192.0.2." + str(i) for i in range(1, 11)]


class Engine(unittest.TestCase):
    def setUp(self):
        self.counts = collections.Counter()
        self.logs = []
        self.stop = threading.Event()
        self.batch = Installation(
            "adb.exe", lambda *e: self.logs.append(e), self.stop, interval=0.01, ready_timeout=0.09
        )
        self.versions = {}
        self.installs = []
        self.attempts = collections.Counter()
        self.outages = {}
        self.pkgs = [PKG]
        self.outcome = "Success"

    def device(self, args, timeout):
        ip = args[1].split(":")[0]
        cmd = "connect" if args[0] == "connect" else " ".join(args[2:])
        self.counts[(ip, cmd)] += 1
        if cmd == "connect":
            self.attempts[ip] += 1
            if self.attempts[ip] <= self.outages.get(ip, 0):
                return 1, "connection timed out"
            return 0, "connected to " + args[1]
        if cmd == "get-state":
            return 0, "device"
        if cmd == "shell getprop sys.boot_completed":
            return 0, "1"
        if cmd == "shell pm path android":
            return 0, "package:/system/framework/framework-res.apk"
        if cmd.startswith("shell pm path "):
            if ip in self.versions:
                return 0, "package:/data/app/pkg/base.apk"
            return 1, ""
        if cmd.startswith("shell dumpsys package "):
            if ip not in self.versions:
                return 0, "Unable to find package: org.example.demo"
            v, n = self.versions[ip]
            return 0, "  versionCode=%s minSdk=24\n  versionName=%s\n" % (v, n)
        if cmd.startswith("install "):
            self.installs.append(ip)
            if self.outcome == "Success":
                self.versions[ip] = (42, "2.3.10.79")
            return (0 if self.outcome == "Success" else 1, self.outcome)
        raise AssertionError(cmd)

    def run_fake(self, ips=HOSTS[:1], parallel=2, fn=None):
        self.batch.command = fn or self.device
        return self.batch.run(ips, self.pkgs, parallel)

    def test_recover_after_reboot(self):
        self.outages = {ip: 2 for ip in HOSTS}
        r = self.run_fake(HOSTS)
        self.assertEqual([r[i][0] for i in HOSTS], ["ok"] * 10, r)
        self.assertCountEqual(self.installs, HOSTS)

    def test_waiting_devices_dont_block_others(self):
        self.outages = {i: 10000 for i in HOSTS[:2]}
        order = []

        def action(args, t):
            if args[0] == "-s" and args[2] == "install":
                order.append(self.attempts[HOSTS[0]])
            return self.device(args, t)

        r = self.run_fake(HOSTS, fn=action)
        self.assertEqual(len(self.installs), 8, r)
        self.assertLess(order[0], self.attempts[HOSTS[0]])
        self.assertTrue(all(r[i][0] == "fail" and "超时" in r[i][1] for i in HOSTS[:2]))

    def test_no_reinstall_on_lost_confirmation(self):
        def lost(args, t):
            result = self.device(args, t)
            return (1, "error: closed") if args[0] == "-s" and args[2] == "install" else result

        r = self.run_fake(fn=lost)
        self.assertEqual(r[HOSTS[0]][0], "ok", r)
        self.assertEqual(self.installs, HOSTS[:1])

    def test_no_downgrade_and_skip_matching(self):
        self.versions = {HOSTS[0]: (42, "2.3.10.79"), HOSTS[1]: (43, "2.3.11.0")}
        r = self.run_fake(HOSTS[:2])
        self.assertEqual(r[HOSTS[0]][0], "skip")
        self.assertEqual(r[HOSTS[1]][0], "fail")
        self.assertFalse(self.installs)

    def test_transport_retry_is_bounded(self):
        self.outcome = "error: device offline"
        r = self.run_fake()
        self.assertEqual(len(self.installs), 4, r)
        self.assertEqual(r[HOSTS[0]][0], "fail")

    def test_apk_rejection_no_retry(self):
        self.outcome = "Failure [INSTALL_FAILED_INVALID_APK]"
        r = self.run_fake()
        self.assertIn("INSTALL_FAILED_INVALID_APK", r[HOSTS[0]][1])
        self.assertEqual(len(self.installs), 1)

    def test_adb_success_needs_verification(self):
        def fake(args, t):
            result = self.device(args, t)
            if self.installs:
                self.versions.clear()
            return result

        r = self.run_fake(fn=fake)
        self.assertEqual(r[HOSTS[0]][0], "fail")
        self.assertEqual(len(self.installs), 1)
        self.assertIn("核验", r[HOSTS[0]][1])

    def test_cancel_pending(self):
        self.stop.set()
        r = self.run_fake(HOSTS)
        self.assertFalse(self.installs)
        self.assertTrue(all(r[i][0] == "cancel" for i in HOSTS))

    def test_offline_while_booting(self):
        self.outages[HOSTS[0]] = 1

        def fake(args, t):
            result = self.device(args, t)
            if args[-1] == "sys.boot_completed" and self.attempts[HOSTS[0]] < 4:
                return 0, "0"
            return result

        r = self.run_fake(fn=fake)
        self.assertEqual(r[HOSTS[0]][0], "ok")
        self.assertGreaterEqual(self.attempts[HOSTS[0]], 4)

    def test_unauthorized(self):
        def fake(args, t):
            if args[0] == "connect":
                return 1, "failed to authenticate to 192.0.2.1:5555"
            return self.device(args, t)

        r = self.run_fake(fn=fake)
        self.assertIn("授权", r[HOSTS[0]][1])
        self.assertFalse(self.installs)


if __name__ == "__main__":
    unittest.main()
