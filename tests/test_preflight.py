"""Exercise install preflight with synthetic APKs and in-memory ADB replies."""

import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import jobs
from engine.install_core import Installation, _Failure
from test_apkmeta import apk, manifest
from test_jobs_support import scratch


IP = "192.0.2.8"
DF = ["shell", "df", "-k", "/data"]
ENOUGH = (0, "Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/block/test\n 20 18 2 90% /data")
LOW = (0, "fs 20 19 1 95% /data")
OFFLINE = (1, "error: device offline")


class Preflight(unittest.TestCase):
    def setUp(self):
        self.root = scratch(self)
        self.path = self.make_apk("org.example.app")
        self.stop = threading.Event()
        self.events = []
        self.calls = []
        self.df = [ENOUGH]
        self.install_errors = []
        self.current = {}
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("Unexpected process")))
        self.enterContext(patch.object(Installation, "command", side_effect=self.command))
        self.enterContext(
            patch("engine.jobs.Installation", side_effect=lambda *args: Installation(*args, interval=0.001))
        )

    def make_apk(self, package):
        path = self.root / (package + ".apk")
        with path.open("wb") as f:
            f.write(apk(manifest(package=package, ver="2.4")).getvalue())
            f.truncate(1025)
        return str(path)

    def command(self, args, timeout):
        cmd = args[2:] if args[0] == "-s" else ["connect"]
        self.calls.append(cmd)
        if cmd == ["connect"]:
            return 0, "connected to " + args[1]
        if cmd[:3] == ["shell", "pm", "path"]:
            return 0, "package:/test.apk"
        if cmd[:3] == ["shell", "dumpsys", "package"]:
            return 0, "versionCode=31\nversionName=" + self.current.get(cmd[-1], "2.3")
        if cmd == DF:
            entry = self.df.pop(0)
            return entry() if callable(entry) else entry
        if cmd[0] == "install":
            if self.install_errors:
                return self.install_errors.pop(0)
            package = next(p["name"] for p in self.packages if p["path"] == cmd[-1])
            self.current[package] = "2.4"
            return 0, "Success"
        return 0, {"get-state": "device", "shell getprop sys.boot_completed": "1"}[" ".join(cmd)]

    def task(self, action="install", paths=None):
        self.packages = jobs.inspect_apks(paths or [self.path])
        opts = dict(adb=str(self.root / "adb.exe"), packages=self.packages)
        result = jobs.run(action, [IP], opts, lambda *e: self.events.append(e), self.stop)
        ip, state, message, data = self.events[-1]
        self.assertEqual((state, message), result[ip])
        return state, data

    def test_space_short_by_one_byte_blocks_check_and_install(self):
        self.df = [LOW, LOW]
        for action in ("check", "install"):
            with self.subTest(action=action):
                state, data = self.task(action)
                self.assertEqual(state, "fail")
                self.assertIn("空间不足", data["preflight"])
                self.assertEqual(data["installAttempts"], 0)
                self.assertFalse(data.get("afterVersion"))
        self.assertFalse(any(c[0] == "install" for c in self.calls))

    def test_wrapped_df_and_recheck_at_install_time(self):
        self.df = [ENOUGH, LOW]
        state, data = self.task("check")
        self.assertEqual(state, "ok")
        self.assertIn("可用", data["preflight"])
        self.assertEqual(data["installAttempts"], 0)
        self.assertEqual(self.task()[0], "fail")
        self.assertEqual(self.calls.count(DF), 2)

    def test_unknown_is_a_warning_not_a_blanket_rejection(self):
        for reply in [
            (1, "df: unknown option -k"),
            (255, "df: unknown option -k"),
            (0, "bad"),
            (0, "fs 20 19 1 95% /system"),
            (0, "fs 20 20 1 95% /data"),
            (0, "Filesystem 1M-blocks Used Available Use% Mounted on\nfs 20 19 1 95% /data"),
        ]:
            with self.subTest(reply=reply):
                self.current.clear()
                self.df = [reply]
                state, data = self.task()
                self.assertEqual(state, "ok")
                self.assertIn("未知", data["preflight"])
                self.assertEqual(data["installAttempts"], 1)
                self.assertEqual(data["reconnects"], 0)

    def test_exactly_enough_space_allows_submission(self):
        with open(self.path, "ab") as stream:
            stream.truncate(2048)
        state, data = self.task()
        self.assertEqual(state, "ok")
        self.assertIn("可用 2 KiB", data["preflight"])
        self.assertEqual(data["installAttempts"], 1)

    def test_matching_or_higher_versions_do_not_consume_disk_queries(self):
        for version, expected in (("2.4", "skip"), ("2.5", "fail")):
            self.current["org.example.app"] = version
            state, data = self.task()
            self.assertEqual(state, expected)
            self.assertEqual(data["preflight"], "")
            self.assertNotIn(DF, self.calls)

    def test_offline_reconnect_before_submission_does_not_create_fake_readback(self):
        self.df = [OFFLINE, ENOUGH]
        state, data = self.task("check")
        self.assertEqual(state, "ok")
        self.assertEqual(data["reconnects"], 1)
        self.assertEqual(self.calls.count(["connect"]), 2)
        self.assertEqual(self.calls.count(DF), 2)
        self.assertFalse(data.get("afterVersion"))
        self.assertEqual(data["installAttempts"], 0)

    def test_reconnect_clears_stale_missing_status_when_new_read_fails(self):
        second = self.make_apk("org.example.second")
        self.df = [ENOUGH, OFFLINE]
        with patch.object(Installation, "version", side_effect=[(10, "1"), None, _Failure("拒绝访问")]):
            state, data = self.task("check", [self.path, second])
        self.assertEqual(state, "fail")
        self.assertEqual(data["comparisons"]["org.example.app"]["relation"], "older")
        self.assertNotIn("org.example.second", data["comparisons"])
        self.assertEqual(data["installAttempts"], 0)

    def test_upgrade_while_offline_is_skipped_after_reconnect(self):
        def disconnect():
            self.current["org.example.app"] = "2.4"
            return OFFLINE

        self.df = [disconnect]
        state, data = self.task()
        self.assertEqual(state, "skip")
        self.assertEqual(data["beforeVersion"], "2.3 (31)")
        self.assertEqual(data["version"], "2.4 (31)")
        self.assertFalse(data.get("afterVersion"))
        self.assertEqual(data["installAttempts"], 0)
        self.assertEqual(self.calls.count(DF), 1)

    def test_repeated_disconnects_are_bounded(self):
        self.df = [OFFLINE] * 4
        state, data = self.task()
        self.assertEqual(state, "fail")
        self.assertEqual(data["reconnects"], 3)
        self.assertEqual(self.calls.count(DF), 4)
        self.assertEqual(data["installAttempts"], 0)

    def test_auth_failure_does_not_retry(self):
        self.df = [(1, "error: device unauthorized")]
        state, data = self.task()
        self.assertEqual(state, "fail")
        self.assertIn("未授权", self.events[-1][2])
        self.assertEqual(data["reconnects"], 0)
        self.assertEqual(data["installAttempts"], 0)

    def test_new_package_gets_its_own_check_and_retains_previous_readback(self):
        second = self.make_apk("org.example.second")
        self.df = [ENOUGH, LOW]
        state, data = self.task(paths=[self.path, second])
        self.assertEqual(state, "fail")
        self.assertEqual((data["packageIndex"], data["packageTotal"]), (2, 2))
        self.assertEqual(data["afterVersion"], "org.example.app 2.4 (31)")
        self.assertIn("空间不足", data["preflight"])
        self.assertEqual(data["installAttempts"], 1)

    def test_apk_path_is_not_an_offline_diagnostic(self):
        folder = self.root / "offline"
        folder.mkdir()
        path = Path(self.path).rename(folder / "demo.apk")
        self.df = [ENOUGH] * 4
        self.install_errors = [(1, f"adb: failed to install {path}: unknown error")] * 4
        state, data = self.task(paths=[str(path)])
        self.assertEqual(state, "fail")
        self.assertEqual(data["installAttempts"], 1)
        self.assertEqual(data["reconnects"], 0)
        self.assertIn("unknown error", self.events[-1][2])

    def test_only_a_definite_adb_failure_allows_another_submission(self):
        self.install_errors = [(1, f"adb: error: device '{IP}:5555' not found")]
        self.df = [ENOUGH, ENOUGH]
        state, data = self.task()
        self.assertEqual(state, "ok")
        self.assertEqual(data["installAttempts"], 2)
        self.assertEqual(self.calls.count(DF), 2)

    def test_ambiguous_connection_diagnostic_cannot_resubmit(self):
        self.install_errors = [(1, "application offline while processing APK")]
        self.df = [ENOUGH, ENOUGH]
        state, data = self.task()
        self.assertEqual(state, "fail")
        self.assertEqual(data["installAttempts"], 1)

    def test_skipped_package_does_not_clear_earlier_warning(self):
        second = self.make_apk("org.example.second")
        self.current["org.example.second"] = "2.4"
        self.df = [(1, "df: unknown option -k")]
        state, data = self.task("check", [self.path, second])
        self.assertEqual(state, "ok")
        self.assertIn("org.example.app 可用空间未知", data["preflight"])
        self.assertNotIn("org.example.second", data["preflight"])

    def test_checks_retain_each_package_and_prioritize_issues_for_recovery(self):
        paths = [self.make_apk(f"org.example.good{i}") for i in range(20)]
        paths += [self.path, self.make_apk("org.example.second")]
        self.df = [ENOUGH] * 20 + [LOW, (1, "df: unknown option -k")]
        state, data = self.task("check", paths)
        self.assertEqual(state, "fail")
        summary = data["preflight"]
        self.assertEqual(summary.count("org.example.good"), 20)
        self.assertIn("org.example.good0 /data 可用 2 KiB", summary)
        self.assertIn("org.example.app 设备存储空间不足", summary[:1024])
        self.assertIn("org.example.second 可用空间未知", summary[:1024])

    def test_cancel_during_preflight(self):
        def cancel():
            self.stop.set()
            return ENOUGH

        self.df = [cancel]
        state, data = self.task()
        self.assertEqual(state, "cancel")
        self.assertEqual(data["installAttempts"], 0)


class ReadOnly(unittest.TestCase):
    def test_only_the_expected_df_request_is_allowed(self):
        service = Installation("adb.exe", lambda *args: None, threading.Event())
        service.check_only = True
        with patch("subprocess.Popen") as spawn:
            proc = spawn.return_value.__enter__.return_value
            proc.returncode = 0
            proc.communicate.return_value = (b"ok", None)
            self.assertEqual(service.command(["-s", IP + ":5555", *DF], 1), (0, "ok"))
            with self.assertRaises(_Failure):
                service.command(["-s", IP + ":5555", *DF, "/other"], 1)
            spawn.assert_called_once()
