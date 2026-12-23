"""Isolated lifecycle tests. No real screen, subprocess or connection."""

import struct
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import media
from test_jobs_support import scratch


def mp4():
    return b"".join(
        struct.pack(">I4s8s", 16, tag, b"12345678") for tag in (b"ftyp", b"mdat", b"moov")
    )


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.base = scratch(self) / "中文 路径"
        self.base.mkdir()
        for file in ("adb.exe", "scrcpy.exe", "scrcpy-server"):
            (self.base / file).touch()
        self.opts = dict(
            adb=str(self.base / "adb.exe"),
            scrcpy=str(self.base / "scrcpy.exe"),
            output=str(self.base / "结果"),
            quality="standard",
        )
        self.ip = "192.0.2.8"
        self.events = []
        self.ready = threading.Event()
        self.done = threading.Event()
        self.service = media.Sessions(self.notify)
        self.enterContext(patch.object(media.Installation, "wait_ready", return_value=()))
        self.spawn = self.enterContext(patch.object(media.subprocess, "Popen"))
        self.proc = self.spawn.return_value
        self.proc.pid = 13579
        self.closed = threading.Event()
        self.proc.wait.side_effect = self.wait
        self.close = self.enterContext(
            patch.object(media, "_close_window", side_effect=lambda pid: self.closed.set())
        )
        self.addCleanup(self.closed.set)

    def wait(self, timeout):
        if self.closed.wait(timeout):
            return 0
        raise media.subprocess.TimeoutExpired("scrcpy", timeout)

    def notify(self, ip, mode, state, text):
        self.events.append((ip, mode, state, text))
        if state == "running":
            self.ready.set()
        elif state in ("ended", "error"):
            self.done.set()

    def test_local_tools_and_read_only_by_default(self):
        self.service.start(self.ip, "mirror", self.opts)
        self.assertTrue(self.ready.wait(2))
        args = self.spawn.call_args.args[0]
        kwargs = self.spawn.call_args.kwargs
        self.assertEqual(Path(kwargs["cwd"]), self.base)
        self.assertEqual(kwargs["env"]["ADB"], r".\adb.exe")
        self.assertEqual(kwargs["env"]["SCRCPY_SERVER_PATH"], r".\scrcpy-server")
        self.assertIn(self.ip + ":5555", args)
        for flag in ("--no-audio", "--no-control", "--no-power-on", "--max-size=1600"):
            self.assertIn(flag, args)
        self.assertEqual(self.service.snapshot(), {self.ip: dict(mode="mirror", status="running")})
        with self.assertRaises(ValueError):
            self.service.start(self.ip, "record", self.opts)
        self.service.stop_all()
        self.assertTrue(self.done.wait(3))
        self.assertEqual(self.events[-1][2], "ended")
        self.assertFalse(self.service.snapshot())
        self.close.assert_called_with(13579)
        self.proc.kill.assert_not_called()
        self.proc.terminate.assert_not_called()

    def test_record_is_published_only_after_mp4_check(self):
        self.service.start(self.ip, "record", {**self.opts, "quality": "low", "control": True})
        self.assertTrue(self.ready.wait(2))
        args = self.spawn.call_args.args[0]
        self.assertNotIn("--no-control", args)
        self.assertIn("--max-size=1024", args)
        part = Path(next(a[9:] for a in args if a.startswith("--record=")))
        part.write_bytes(mp4())
        self.service.stop(self.ip)
        self.assertTrue(self.done.wait(3))
        self.assertEqual(self.events[-1][2], "ended")
        self.assertFalse(part.exists())
        self.assertEqual(next(part.parent.glob("*.mp4")).read_bytes(), mp4())

    def test_truncated_recording_is_not_success(self):
        self.service.start(self.ip, "record", self.opts)
        self.assertTrue(self.ready.wait(2))
        part = Path(next(a[9:] for a in self.spawn.call_args.args[0] if a.startswith("--record=")))
        part.write_bytes(mp4()[:-2])
        self.service.stop_all()
        self.assertTrue(self.done.wait(3))
        self.assertEqual(self.events[-1][2], "error")
        self.assertEqual(part.read_bytes(), mp4()[:-2])

    def test_stopping_during_preparation_never_starts_child(self):
        def ready(service, ip):
            service.cancel.wait(2)
            service.check()
            return ()

        with patch.object(media.Installation, "wait_ready", ready):
            self.service.start(self.ip, "mirror", self.opts)
            self.service.stop_all()
            self.assertTrue(self.done.wait(3))
        self.spawn.assert_not_called()
        self.assertEqual(self.events[-1][2], "ended")

    def test_invalid_inputs_rejected(self):
        for ip, mode, quality in [
            ("0.0.0.0", "mirror", "low"),
            (self.ip, "other", "low"),
            (self.ip, "mirror", "unknown"),
        ]:
            with self.assertRaises(ValueError):
                self.service.start(ip, mode, {**self.opts, "quality": quality})
        self.assertFalse(self.service.snapshot())
        self.spawn.assert_not_called()

    def test_missing_server(self):
        (self.base / "scrcpy-server").unlink()
        with self.assertRaises(ValueError):
            self.service.start(self.ip, "mirror", self.opts)
        self.spawn.assert_not_called()

    def test_spawn_error_releases_slot(self):
        self.spawn.side_effect = OSError("missing")
        self.service.start(self.ip, "mirror", self.opts)
        self.assertTrue(self.done.wait(2))
        self.assertEqual(self.events[-1][2], "error")
        self.assertFalse(self.service.snapshot())

    def test_broken_view_pipe_does_not_abandon_an_active_child(self):
        def disconnected(ip, mode, state, text):
            if state == "running":
                raise BrokenPipeError("closed")
            self.notify(ip, mode, state, text)

        service = media.Sessions(disconnected)
        service.start(self.ip, "mirror", self.opts)
        self.assertTrue(self.done.wait(3))
        self.assertFalse(service.snapshot())
        self.close.assert_called_with(13579)
        self.proc.kill.assert_not_called()
