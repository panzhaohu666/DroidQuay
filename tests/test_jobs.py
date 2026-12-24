"""Public job interface. All ADB responses are in-memory fixtures."""

import json
import os
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from test_apkmeta import apk, manifest
from test_jobs_support import scratch
from test_operations import png

from engine import jobs
from engine.install_core import Installation
from engine.operations import DeviceOps

HOST = "192.0.2.7"


class Jobs(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("Unexpected process")))
        self.directory = scratch(self)
        self.apk = self.directory / "应用, 01.apk"
        self.apk.write_bytes(apk(manifest(ver="2.4.0")).getvalue())
        self.events = []
        self.stop = threading.Event()
        self.calls = []
        self.options = {
            "adb": str(self.directory / "adb.exe"),
            "output": str(self.directory),
            "parallel": 2,
            "packages": jobs.inspect_apks([str(self.apk)]),
        }
        self.versions = {}
        self.enterContext(patch.object(Installation, "command", side_effect=self.command))

    def command(self, args, timeout):
        self.calls.append(args)
        ip = args[1].split(":")[0]
        if args[0] == "connect":
            return 0, "connected to " + args[1]
        if args[2] == "install":
            self.versions[ip] = "2.4.0"
            return 0, "Success"
        if args[2:5] == ["shell", "dumpsys", "package"]:
            return 0, "versionCode=31\nversionName=" + self.versions.get(ip, "2.3.0")
        if args[2:5] == ["shell", "pm", "path"]:
            return 0, "package:/data/app/example/base.apk"
        answers = {
            "get-state": "device",
            "shell getprop sys.boot_completed": "1",
            "shell getprop ro.product.model": "Test Panel 2",
            "shell getprop ro.build.version.release": "13",
            "shell getprop ro.build.version.sdk": "33",
            "shell getprop ro.product.cpu.abi": "arm64-v8a",
            "shell df -k /data": "fs 2097152 1048576 1048576 50% /data",
        }
        return 0, answers[" ".join(args[2:])]

    def send(self, *event):
        self.events.append(event)

    def task(self, action, ips=None):
        return jobs.run(action, ips if ips is not None else [HOST], self.options, self.send, self.stop)

    def test_inspection_is_serializable(self):
        (metadata,) = json.loads(json.dumps(self.options["packages"]))
        self.assertEqual(metadata["path"], str(self.apk))
        self.assertEqual(metadata["name"], "org.example.app")
        self.assertEqual(metadata["code"], 31)
        self.assertEqual(metadata["label"], "2.4.0")
        self.assertIsInstance(metadata["stamp"], str)
        self.assertTrue(metadata["stamp"])

    def test_read_only_comparison_includes_version_code_and_name(self):
        for installed, relation in (
            (None, "missing"),
            ((30, "9.0"), "older"),
            ((31, "2.3.10"), "older"),
            ((31, "2.4.0"), "current"),
            ((31, "2.4"), "unknown"),
            ((31, "alpha"), "unknown"),
            ((31, "2.10"), "newer"),
            ((32, "1"), "newer"),
            ((2**55, "1"), "newer"),
        ):
            with self.subTest(installed=installed), patch.object(Installation, "version", return_value=installed):
                self.task("check")
                row = self.events[-1][3]["comparisons"]["org.example.app"]
                self.assertEqual(row["relation"], relation)
                if installed:
                    self.assertIn(str(installed[0]), row["version"])
        self.assertFalse(any("install" in cmd for cmd in self.calls))

    def test_partial_read_does_not_fabricate_missing_packages(self):
        second = self.directory / "second.apk"
        second.write_bytes(apk(manifest(package="org.example.new", ver="2.4")).getvalue())
        self.options["packages"] = jobs.inspect_apks([str(self.apk), str(second)])
        with patch.object(Installation, "version", side_effect=[None, OSError("unavailable")]):
            self.assertEqual(self.task("check")[HOST][0], "fail")
        results = self.events[-1][3]["comparisons"]
        self.assertEqual(list(results), ["org.example.app"])
        self.assertEqual(results["org.example.app"]["relation"], "missing")
        self.assertFalse(any("install" in cmd for cmd in self.calls))

    def test_long_version_code_survives_desktop_json_roundtrip(self):
        self.apk.write_bytes(apk(manifest(major=1 << 21)).getvalue())
        metadata = jobs.inspect_apks([str(self.apk)])
        # Numeric literals in the desktop UI are parsed as IEEE 754 doubles.
        echoed = json.loads(json.dumps(metadata), parse_int=float)
        self.assertEqual(int(echoed[0]["code"]), (1 << 53) + 31)
        self.options["packages"] = echoed
        self.assertEqual(self.task("check")[HOST][0], "ok")

    def test_ten_devices_check_install_repeat_and_export(self):
        """Exercise the same controller used by the desktop. No Android device required."""
        import csv

        from engine.console import Console

        devices = [f"192.0.2.{i}" for i in range(11, 21)]
        Path(self.options["adb"]).touch()
        panel = Console(self.directory, self.events.append)
        self.addCleanup(panel.shutdown)
        panel.db.prefs.update(adb=self.options["adb"], parallel=2)
        panel.handle(dict(cmd="add", text="\n".join(devices)))
        packages = panel.handle(dict(cmd="inspect", paths=[str(self.apk)]))
        for action, expected in [("check", "ok"), ("install", "ok"), ("install", "skip"), ("health", "ok")]:
            panel.handle(dict(cmd="run", action=action, ips=devices, packages=packages, confirmed=True))
            panel.thread.join(10)
            self.assertFalse(panel.thread.is_alive())
            self.assertEqual(self.events[-1]["event"], "done")
            self.assertFalse(self.events[-1]["warning"])
            job = self.events[-1]["job"]
            self.assertEqual({ip: r["state"] for ip, r in job["rows"].items()}, dict.fromkeys(devices, expected))
            with Path(job["csv"]).open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
                self.assertCountEqual([r["IP"] for r in rows], devices)
            if action == "install":
                changed = expected == "ok"
                for row in rows:
                    self.assertEqual(row["安装前版本"], "2.3.0 (31)" if changed else "2.4.0 (31)")
                    self.assertEqual(row["安装后回读版本"], "2.4.0 (31)" if changed else "")
                    self.assertEqual(row["安装尝试次数"], "1" if changed else "0")
                    self.assertEqual(row["失败详情"], "")
                    self.assertEqual(row["读取版本"], "2.4.0 (31)")
            submitted = [args[1] for args in self.calls if args[2:3] == ["install"]]
            self.assertCountEqual(submitted, [] if action == "check" else [ip + ":5555" for ip in devices])
        saved = Console(self.directory, self.events.append).handle(dict(cmd="init"))
        self.assertEqual(saved["history"], panel.db.history)
        self.assertEqual(len(saved["history"]), 4)

    def test_invalid_and_duplicate_files_are_rejected_as_a_batch(self):
        other = self.directory / "other.apk"
        other.write_bytes(apk(manifest(ver="4.5.6")).getvalue())
        broken = self.directory / "broken.apk"
        broken.write_bytes(b"bad")
        for paths in (
            [],
            [""],
            [str(broken)],
            [str(self.apk), str(broken)],
            [str(self.apk), str(other)],
            [str(self.apk), str(self.apk)],
        ):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                jobs.inspect_apks(paths)

    def test_package_change_with_same_length_and_time_blocks_submission(self):
        # Add a ZIP comment and then change a byte in it, leaving metadata intact.
        import zipfile

        for comment in (b"first", b"later"):
            with zipfile.ZipFile(self.apk, "a") as archive:
                archive.comment = comment
            if comment == b"first":
                self.options["packages"] = jobs.inspect_apks([str(self.apk)])
                info = self.apk.stat()
        self.assertEqual(self.apk.stat().st_size, info.st_size)
        os.utime(self.apk, ns=(info.st_atime_ns, info.st_mtime_ns))
        with self.assertRaises(ValueError):
            self.task("install")
        self.assertFalse(self.calls)

    def test_stale_metadata_rejected_before_contacting_any_device(self):
        self.options["packages"][0]["name"] = "org.example.other"
        with self.assertRaises(ValueError):
            self.task("check")
        self.assertFalse(self.calls)

    def test_invalid_targets_and_actions_do_not_launch_subset(self):
        for action, ips in (
            ("unknown", [HOST]),
            ("install", []),
            ("check", [HOST, None]),
            ("health", [HOST, "192.0.2.999"]),
            ("install", [HOST, "192.0.2.1/24"]),
        ):
            with self.subTest(action=action, ips=ips), self.assertRaises(ValueError):
                self.task(action, ips)
        self.assertFalse(self.calls)

    def test_check_only_reports_old_version_and_no_submission(self):
        self.assertEqual(self.task("check")[HOST][0], "ok")
        self.assertFalse(any("install" in args for args in self.calls))
        self.assertEqual(self.events[-1][3]["version"], "2.3.0 (31)")
        self.assertEqual(self.events[-1][3]["beforeVersion"], "2.3.0 (31)")
        self.assertFalse(self.events[-1][3].get("afterVersion"))
        self.assertEqual(self.events[-1][3]["installAttempts"], 0)
        self.assertIn("待安装", self.events[-1][2])

    def test_install_deduplicates_and_returns_one_final_event_per_ip(self):
        hosts = ["192.0.2." + str(i) for i in range(1, 11)]
        self.versions[hosts[-1]] = "2.4.0"
        result = self.task("install", hosts + [HOST + ":5555"])
        self.assertEqual(len(result), 10)
        self.assertEqual(result[hosts[-1]][0], "skip")
        self.assertEqual(sum("install" in args for args in self.calls), 9)
        finals = [e for e in self.events if e[1] != "running"]
        self.assertCountEqual([e[0] for e in finals], hosts)
        for ip, state, message, data in finals:
            self.assertEqual((state, message), result[ip])
            self.assertEqual(data["version"], "2.4.0 (31)")
        self.assertTrue(
            any(
                e[1] == "running" and e[3].get("attempt") == 1 and e[3].get("stage")
                for e in self.events
            )
        )

    def test_changed_file_while_waiting_rechecked_before_install(self):
        def alter_file(*event):
            self.events.append(event)
            if event[1] == "running":
                self.apk.write_bytes(b"changed")

        self.send = alter_file
        self.assertEqual(self.task("install")[HOST][0], "fail")
        self.assertFalse(any("install" in args for args in self.calls))
        self.assertEqual(self.events[-1][3]["installAttempts"], 0)

    def test_first_install_is_not_mistaken_for_missing_readback(self):
        with patch.object(Installation, "version", side_effect=[None, (31, "2.4.0")]):
            self.assertEqual(self.task("install")[HOST][0], "ok")
        data = self.events[-1][3]
        self.assertEqual(data["beforeVersion"], "未安装")
        self.assertEqual(data["afterVersion"], "2.4.0 (31)")
        self.assertEqual(data["installAttempts"], 1)

    def test_cancel_after_submission_never_invents_readback(self):
        def issue(args, timeout):
            if args[2:3] == ["install"]:
                self.stop.set()
            return self.command(args, timeout)

        with patch.object(Installation, "command", side_effect=issue):
            self.assertEqual(self.task("install")[HOST][0], "cancel")
        data = self.events[-1][3]
        self.assertEqual(data["beforeVersion"], "2.3.0 (31)")
        self.assertFalse(data.get("afterVersion"))
        self.assertEqual(data["installAttempts"], 1)

    def test_readback_after_previous_attempt_is_invalidated_on_retry(self):
        def issue(args, timeout):
            if args[2:3] == ["install"]:
                return next(outcomes)
            return self.command(args, timeout)

        outcomes = iter([(1, "device offline"), (1, "Failure [INSTALL_FAILED_USER_RESTRICTED]")])
        def fast(*args):
            return Installation(*args, interval=0.001)

        with (
            patch.object(Installation, "command", side_effect=issue),
            patch("engine.jobs.Installation", side_effect=fast),
        ):
            self.assertEqual(self.task("install")[HOST][0], "fail")
        data = self.events[-1][3]
        self.assertTrue(any(ev[3].get("afterVersion") == "2.3.0 (31)" for ev in self.events))
        self.assertFalse(data.get("afterVersion"))
        self.assertEqual(data["installAttempts"], 2)

    def test_multiple_packages_partial_failure_only_lists_actual_readbacks(self):
        second = self.directory / "two.apk"
        second.write_bytes(apk(manifest(package="org.example.secondary", ver="2.4.0")).getvalue())
        self.options["packages"] = jobs.inspect_apks([str(self.apk), str(second)])
        with patch.object(
            Installation, "version",
            side_effect=[None, (31, "2.4.0"), (31, "2.2.0"), OSError("读取失败")],
        ):
            self.assertEqual(self.task("install")[HOST][0], "fail")
        data = self.events[-1][3]
        self.assertEqual(data["beforeVersion"], "org.example.app 未安装、org.example.secondary 2.2.0 (31)")
        self.assertEqual(data["afterVersion"], "org.example.app 2.4.0 (31)")
        self.assertEqual(data["installAttempts"], 2)

    def test_multiple_versions_keep_package_names(self):
        second = self.directory / "two.apk"
        second.write_bytes(apk(manifest(package="org.example.secondary", ver="2.3.0")).getvalue())
        self.options["packages"] = jobs.inspect_apks([str(self.apk), str(second)])
        self.task("check")
        version = self.events[-1][3]["version"]
        self.assertIn("org.example.app", version)
        self.assertIn("org.example.secondary", version)

    def test_health_reports_structured_fields(self):
        self.assertEqual(self.task("health")[HOST][0], "ok")
        data = self.events[-1][3]
        self.assertEqual(data["model"], "Test Panel 2")
        self.assertEqual(data["android"], "13")
        self.assertEqual(data["space"], "1.00 GiB")
        self.assertTrue(Path(data["path"]).is_file())

    def test_screenshot_returns_only_validated_path(self):
        with patch.object(DeviceOps, "_read_output", return_value=(0, png(), b"")):
            self.assertEqual(self.task("screenshot")[HOST][0], "ok")
        self.assertEqual(Path(self.events[-1][3]["path"]).read_bytes(), png())
        with patch.object(DeviceOps, "_read_output", return_value=(0, b"bad", b"")):
            self.assertEqual(self.task("screenshot")[HOST][0], "fail")
        self.assertNotIn("path", self.events[-1][3])

    def test_cancelled_targets_never_contact_devices(self):
        self.stop.set()
        for action in ("ping", "health", "screenshot", "logs", "reboot", "install", "check"):
            self.assertEqual(self.task(action)[HOST][0], "cancel")
            self.assertEqual(self.events[-1][1], "cancel")
        self.assertFalse(self.calls)
