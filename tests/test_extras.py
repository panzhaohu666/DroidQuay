"""No actual ADB client, device, or user files in this suite."""

import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import extras
from test_jobs_support import scratch


class ExtraTests(unittest.TestCase):
    def setUp(self):
        self.base = scratch(self)
        self.adb = self.base / "adb.exe"
        self.adb.touch()
        self.ip = "192.0.2.19"
        self.events = []
        self.cancel = threading.Event()
        self.expected = {self.ip: {"userId": "10", "versionCode": "37"}}
        self.enterContext(patch.object(extras.Installation, "wait_ready", return_value=()))
        self.command = self.enterContext(patch.object(extras.Installation, "command"))
        self.transfer = self.enterContext(patch.object(extras, "_stream"))

    def job(self, action, targets=None, **opts):
        options = dict(adb=str(self.adb), output=str(self.base / "输出"), parallel=2)
        extras.run_extra(
            action,
            targets or [self.ip],
            {**options, **opts},
            lambda *args: self.events.append(args),
            self.cancel,
        )
        return self.events[-1]

    def test_no_arbitrary_action(self):
        with self.assertRaises(ValueError):
            self.job("delete")
        self.command.assert_not_called()

    def test_paths_fail_closed(self):
        for path in (
            "/",
            "/data/local",
            "/sdcard/../data",
            "/sdcard/a/../../b",
            "/sdcard/Android/data",
            "/sdcard/.hidden",
            "/sdcard/Android/obb",
            "/sdcard/A\\B",
            "/sdcard/a\nb",
            "/sdcard/;id",
            "/sdcard/a|b",
            "/sdcard/CON.txt",
            "/sdcard/./x",
            "/sdcard/link:stream",
            "/sdcard/abc$(date)",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.job("pull", remote=path)
        self.command.assert_not_called()
        self.transfer.assert_not_called()

    def test_app_list(self):
        self.command.return_value = (
            0,
            "package:org.example.demo versionCode:37\npackage:com.example.app",
        )
        ip, status, _, data = self.job("apps")
        self.assertEqual((ip, status), (self.ip, "ok"))
        self.assertEqual(
            data["apps"],
            [
                {"name": "com.example.app", "version": ""},
                {"name": "org.example.demo", "version": "37"},
            ],
        )
        self.assertEqual(self.command.call_args.args[0][:3], ["-s", self.ip + ":5555", "shell"])

    def test_unknown_or_invalid_target_never_stopped(self):
        with self.assertRaises(ValueError):
            self.job("stopApp", package="org.example.app;id")
        self.command.assert_not_called()
        self.command.side_effect = [(0, "10"), (0, "package:org.example.other versionCode:37")]
        event = self.job("stopApp", package="org.example.app", expected=self.expected)
        self.assertEqual(event[1], "fail")
        self.assertEqual(self.command.call_count, 2)

    def test_positive_launch_and_stop(self):
        package = "org.example.app"
        check = [(0, "10"), (0, "package:org.example.app versionCode:37"), (0, "10")]
        self.command.side_effect = [
            *check,
            (0, "Status: ok\nActivity: org.example.app/.Main"),
            *check,
            (0, ""),
            (0, "Package [org.example.app] (abc):\n  User 10: installed=true stopped=true"),
        ]
        self.assertEqual(self.job("launch", package=package, expected=self.expected)[1], "ok")
        self.assertEqual(
            self.command.call_args.args[0][3:],
            [
                "am",
                "start",
                "--user",
                "10",
                "-W",
                "-a",
                "android.intent.action.MAIN",
                "-c",
                "android.intent.category.LAUNCHER",
                "-p",
                package,
            ],
        )
        self.assertEqual(self.job("stopApp", package=package, expected=self.expected)[1], "ok")
        self.assertEqual(
            self.command.call_args_list[-2].args[0][3:],
            ["am", "force-stop", "--user", "10", package],
        )
        self.assertEqual(self.command.call_args.args[0][3:], ["dumpsys", "package", package])

    def test_root_without_trailing_slash(self):
        self.command.return_value = 0, ""
        self.assertEqual(self.job("files", remote="/sdcard")[3], {"files": []})

    def test_push_rejects_missing_destination(self):
        source = self.base / "data.csv"
        source.write_text("example", encoding="utf8")
        with self.assertRaises(ValueError):
            self.job("push", local=str(source))
        self.transfer.assert_not_called()

    def test_error_even_with_zero_exit(self):
        self.command.side_effect = [
            (0, "10"),
            (0, "package:org.example.demo versionCode:37"),
            (0, "10"),
            (0, "Error: activity not found"),
        ]
        self.assertEqual(
            self.job("launch", package="org.example.demo", expected=self.expected)[1], "fail"
        )
        self.assertIn("start", self.command.call_args.args[0])

    def test_list_excludes_non_public_and_malformed_entries(self):
        self.command.side_effect = [
            (0, "/sdcard/Download\0/sdcard/Android\0/sdcard/.hidden\0"),
            (0, "/sdcard/示例 1.jpg\0/sdcard/evil\nname\0/sdcard/../oops\0"),
        ]
        _, state, _, data = self.job("files", remote="/sdcard/")
        self.assertEqual(state, "ok")
        self.assertEqual(
            data["files"], [{"name": "Download", "dir": True}, {"name": "示例 1.jpg", "dir": False}]
        )

    def test_download_unique_and_complete(self):
        self.command.return_value = 0, "4"
        self.transfer.side_effect = lambda *a, **kw: kw["destination"].write(b"abcd")
        seen = set()
        for _ in range(2):
            _, state, _, data = self.job("pull", remote="/sdcard/文档/a b.txt")
            self.assertEqual(state, "ok")
            path = Path(data["path"])
            self.assertTrue(path.is_relative_to(self.base / "输出"))
            self.assertNotIn(path, seen)
            self.assertEqual(path.read_bytes(), b"abcd")
            seen.add(path)
        self.assertIn("! -L", self.command.call_args.args[0][-1])

    def test_short_download_never_published(self):
        self.command.return_value = 0, "4"
        self.transfer.side_effect = lambda *a, **kw: kw["destination"].write(b"ab")
        self.assertEqual(self.job("pull", remote="/sdcard/x.bin")[1], "fail")
        self.assertFalse(any(p.is_file() for p in (self.base / "输出").rglob("*")))

    def test_push_uses_noclobber(self):
        src = self.base / "新文件 1.txt"
        src.write_bytes(b"abcd")
        self.command.return_value = 0, "4"
        _, state, msg, _ = self.job("push", remote="/sdcard/Download/", local=str(src))
        self.assertEqual(state, "ok", msg)
        command = self.transfer.call_args.args[-1]
        self.assertIn("set -C", command)
        self.assertIn("! -e", command)
        self.assertIn("! -L", command)
        self.assertIn("/sdcard/Download/新文件 1.txt", command)

    def test_cancel_and_deduplication(self):
        self.cancel.set()
        self.job("apps", [self.ip, self.ip, "192.0.2.23"])
        self.assertEqual(sum(e[1] == "cancel" for e in self.events), 2)
        self.command.assert_not_called()
