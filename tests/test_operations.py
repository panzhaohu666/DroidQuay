"""No real adb, ping, device or network access."""

import struct
import threading
import time
import unittest
import zlib
from unittest.mock import patch

from test_jobs_support import scratch

from engine.install_core import _Stopped
from engine.operations import DeviceOps

IP = "192.0.2.5"
IDS = ["192.0.2.%d" % i for i in range(1, 101)]
BOOT = "003041a6-0b81-4713-a54b-7e461b90ab00"
NEXT = "003041a6-0b81-4713-a54b-7e461b90ab01"


def png(compressed=None):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", compressed or zlib.compress(b"\0\x00\x00\x00"))
        + chunk(b"IEND", b"")
    )


class OpsTest(unittest.TestCase):
    def setUp(self):
        self.root = scratch(self) / "中文 (测试) & 1"
        self.events = []
        self.calls = []
        self.cancel = threading.Event()
        self.tool = DeviceOps(
            "nowhere-adb.exe", str(self.root), lambda *e: self.events.append(e), self.cancel
        )
        self.tool.interval = 0.002
        self.tool.ready_timeout = 0.04
        self.tool.recovery_timeout = 0.045
        self.tool.command = self.command
        self.tool._read_output = self.output
        self.reply = (0, b"Reply from 192.0.2.5: bytes=32 time<1ms TTL=64", b"")
        self.screenshot = (0, png(), b"")
        self.logcat = (
            0,
            "--------- beginning of system\n06-15 11:04:55.123  8  48 I ABC: 测试记录\n".encode(),
            b"",
        )
        self.commands = {
            "get-state": (0, "device"),
            "shell getprop sys.boot_completed": (0, "1"),
            "shell pm path android": (0, "package:/system/framework/framework-res.apk"),
            "shell getprop ro.product.model": (0, "TestPanel"),
            "shell getprop ro.build.version.release": (0, "12"),
            "shell getprop ro.build.version.sdk": (0, "31"),
            "shell getprop ro.product.cpu.abi": (0, "arm64-v8a"),
            "shell df -k /data": (
                0,
                "Filesystem        1K-blocks    Used Available Use% Mounted on\n/dev/block/dm-0   2097152 1048576 1048576  50% /data",
            ),
            "reboot": (0, ""),
        }
        self.did_reboot = 0
        self.boots = (BOOT, NEXT)
        self.uptimes = (1000, 12)
        self.transition = False
        no_network = patch("subprocess.Popen", side_effect=AssertionError("Unexpected subprocess"))
        self.addCleanup(no_network.stop)
        no_network.start()

    def command(self, args, timeout):
        self.calls.append(tuple(args))
        if args[0] == "connect":
            if self.did_reboot and self.transition:
                self.transition = False
                return 1, "device offline"
            return 0, "connected to " + args[1]
        serial = args[1]
        self.assertEqual(args[0], "-s")
        self.assertTrue(serial.endswith(":5555"))
        key = " ".join(args[2:])
        if key == "shell cat /proc/sys/kernel/random/boot_id":
            return 0, self.boots[bool(self.did_reboot)]
        if key == "shell cat /proc/uptime":
            return 0, str(self.uptimes[bool(self.did_reboot)]) + ".12 1000.55"
        if key == "reboot":
            self.did_reboot += 1
        return self.commands[key]

    def output(self, args, timeout):
        self.calls.append(tuple(args))
        if args[0].lower().endswith("ping.exe"):
            return self.reply
        self.assertEqual(args[1:3], ["-s", IP + ":5555"])
        if args[3:] == ["exec-out", "screencap", "-p"]:
            return self.screenshot
        if args[3] == "logcat" and "-d" in args and "-t" in args:
            return self.logcat
        raise AssertionError(args)

    def run_one(self, action):
        self.events.clear()
        outcome = self.tool.run(action, [IP], 2)
        self.assertEqual(set(outcome), {IP})
        self.assertEqual(
            [(kind, msg) for kind, ip, msg in self.events if kind != "log"], [outcome[IP]]
        )
        return outcome[IP]

    def test_reject_list_before_actions(self):
        for item in (
            "192.0.2.1/24",
            "-bad IP",
            "224.0.0.1",
            "0.0.0.0",
            "192.0.2.999",
            "192.0.2.1:1234",
        ):
            with self.assertRaises(ValueError):
                self.tool.run("reboot", [IP, item], 3)
        with self.assertRaises(ValueError):
            self.tool.run("unknown", [IP], 3)
        with self.assertRaises(ValueError):
            self.tool.run("ping", [], 3)
        self.assertEqual(self.calls, [])

    def test_no_duplicate_reboot(self):
        result = self.tool.run("reboot", [IP, IP + ":5555", IP], 2)
        self.assertEqual(result[IP][0], "ok", result)
        self.assertEqual(self.did_reboot, 1)
        self.assertEqual(len(result), 1)

    def test_ping_distinguishes_gateway_and_actual_response(self):
        self.assertEqual(self.run_one("ping")[0], "ok")
        self.assertFalse(any(a[0] == "connect" for a in self.calls))
        for body in (
            b"Reply from 192.0.2.1: Destination host unreachable",
            b"Reply from 192.0.2.15: bytes=32 TTL=61",
            b"Request timed out.",
        ):
            self.reply = (0, body, b"")
            self.assertEqual(self.run_one("ping")[0], "fail")
        self.reply = (0, "来自 192.0.2.5 的回复: 字节=32 时间<1ms TTL=64".encode("gbk"), b"")
        self.assertEqual(self.run_one("ping")[0], "ok")

    def test_health_file_and_summary(self):
        state, msg = self.run_one("health")
        self.assertEqual(state, "ok", msg)
        for expected in ("TestPanel", "12", "arm64-v8a", "1.00 GiB"):
            self.assertIn(expected, msg)
        result = list(self.root.rglob("*.txt"))
        self.assertEqual(len(result), 1)
        self.assertIn("TestPanel", result[0].read_text(encoding="utf-8-sig"))

    def test_unavailable_health_fields_not_marked_as_complete(self):
        self.commands["shell df -k /data"] = (0, "invalid")
        state, msg = self.run_one("health")
        self.assertEqual(state, "fail", msg)
        self.assertIn("空间", msg)
        self.assertIn("TestPanel", msg)
        self.assertIs(self.tool.details[IP].get("reachable"), True)

    def test_health_export_failure_keeps_reachability(self):
        with patch.object(self.tool, "_save", side_effect=OSError("disk full")):
            state, msg = self.run_one("health")
        self.assertEqual(state, "fail", msg)
        self.assertIn("disk full", msg)
        self.assertIs(self.tool.details[IP].get("reachable"), True)

    def test_screenshot_validated_and_not_overwritten(self):
        for _ in range(2):
            self.assertEqual(self.run_one("screenshot")[0], "ok", self.events)
        paths = list(self.root.rglob("*.png"))
        self.assertEqual(len(paths), 2)
        for p in paths:
            self.assertEqual(p.read_bytes(), png())
            self.assertIn(IP, p.name)
            self.assertEqual(p.parent.name, "截图")

    def test_screenshot_invalid_or_failed_output_never_published(self):
        for bad in (
            (0, b"", b""),
            (0, png()[:-1], b""),
            (0, png()[:40] + b"x" + png()[41:], b""),
            (1, png(), b"failed"),
            (0, b"0000", b""),
        ):
            self.screenshot = bad
            self.assertEqual(self.run_one("screenshot")[0], "fail")
        self.assertEqual([p for p in self.root.rglob("*") if p.is_file()], [])

    def test_png_invalid_deflate_or_incomplete_rows(self):
        for raw in (b"corrupt-deflate", zlib.compress(b"\0\1"), zlib.compress(b"\0\0\0\0")[:-2]):
            with self.subTest(raw=raw):
                self.screenshot = 0, png(raw), b""
                self.assertEqual(self.run_one("screenshot")[0], "fail")
        self.assertFalse(list(self.root.rglob("*.png")))

    def test_subprocess_cancelled_during_output(self):
        with patch("subprocess.Popen") as popen:
            proc = popen.return_value.__enter__.return_value

            def still_running():
                self.cancel.set()
                return None

            proc.poll.side_effect = still_running
            with self.assertRaises(_Stopped):
                DeviceOps._read_output(self.tool, ["dummy"], 10)
            proc.kill.assert_called_once()
            proc.wait.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_filename_collision_safe(self):
        with patch("time.time_ns", return_value=999), patch("time.strftime", return_value="same-time"):
            for i in range(2):
                self.assertEqual(self.run_one("screenshot")[0], "ok")
        self.assertEqual(len(list(self.root.rglob("*.png"))), 2)

    def test_cancel_during_save_removes_incomplete_file(self):
        with patch("os.fsync", side_effect=lambda fd: self.cancel.set()):
            self.assertEqual(self.run_one("screenshot")[0], "cancel")
        self.assertFalse([p for p in self.root.rglob("*") if p.is_file()])

    def test_export_logs_without_appending_stderr(self):
        state, msg = self.run_one("logs")
        self.assertEqual(state, "ok", msg)
        p = next(self.root.rglob("*.txt"))
        self.assertIn("测试记录", p.read_text(encoding="utf-8-sig"))

    def test_empty_and_broken_logs_not_published(self):
        for invalid in (
            (1, b"not complete", b"error"),
            (0, b"--------- beginning of main\n", b""),
            (0, b"error: device offline", b""),
            (0, b"", b""),
        ):
            self.logcat = invalid
            self.assertEqual(self.run_one("logs")[0], "fail")
        self.assertEqual(list(self.root.rglob("*.txt")), [])

    def test_reboot_lost_reply_but_new_boot(self):
        self.commands["reboot"] = (255, "error: closed")
        self.transition = True
        state, msg = self.run_one("reboot")
        self.assertEqual(state, "ok", msg)
        self.assertEqual(self.did_reboot, 1)

    def test_reboot_ack_not_sufficient(self):
        self.boots = (BOOT, BOOT)
        self.uptimes = (1000, 1100)
        self.transition = True
        state, msg = self.run_one("reboot")
        self.assertEqual(state, "fail", msg)
        self.assertIn("确认", msg)
        self.assertEqual(self.did_reboot, 1)

    def test_reboot_confirmation_when_boot_id_hidden(self):
        self.boots = ("Permission denied", "Permission denied")
        state, msg = self.run_one("reboot")
        self.assertEqual(state, "ok", msg)
        self.assertEqual(self.did_reboot, 1)

    def test_reboot_declined_without_any_reliable_markers(self):
        self.boots = ("not available", "not available")
        self.uptimes = ("unavailable", "unavailable")
        state, msg = self.run_one("reboot")
        self.assertEqual(state, "fail", msg)
        self.assertIn("未发送", msg)
        self.assertEqual(self.did_reboot, 0)

    def test_reboot_with_contradicting_markers_never_declared_ok(self):
        self.boots = (BOOT, BOOT)
        state, msg = self.run_one("reboot")
        self.assertEqual(state, "fail", msg)
        self.assertEqual(self.did_reboot, 1)

    def test_unauthorized_no_reboot(self):
        self.commands["get-state"] = (1, "error: device unauthorized")
        state, msg = self.run_one("reboot")
        self.assertEqual(state, "fail", msg)
        self.assertIn("授权", msg)
        self.assertEqual(self.did_reboot, 0)

    def test_reboot_explicit_failure_never_resent(self):
        self.commands["reboot"] = (1, "error: permission denied")
        state, msg = self.run_one("reboot")
        self.assertEqual(state, "fail", msg)
        self.assertEqual(self.did_reboot, 1)

    def test_stop_before_operations(self):
        self.cancel.set()
        for action in ("ping", "health", "logs", "reboot", "screenshot"):
            self.assertEqual(self.run_one(action)[0], "cancel")
        self.assertFalse(self.calls)

    def test_io_conflict_does_not_destroy_existing_path(self):
        self.root.write_bytes(b"existing")
        state, msg = self.run_one("screenshot")
        self.assertEqual(state, "fail", msg)
        self.assertEqual(self.root.read_bytes(), b"existing")

    def test_health_large_batches_and_caps(self):
        counters = [0, 0]
        lock = threading.Lock()

        def fake(args, timeout):
            if args[0] == "connect":
                with lock:
                    counters[0] += 1
                    counters[1] = max(counters)
                time.sleep(0.004)
                with lock:
                    counters[0] -= 1
            return self.command(args, timeout)

        self.tool.command = fake
        for n in (1, 5, 10, 20, 50, 100):
            self.events.clear()
            results = self.tool.run("health", IDS[:n], 100)
            self.assertEqual(len(results), n)
            self.assertTrue(all(x[0] == "ok" for x in results.values()), results)
            terminal = [ip for kind, ip, msg in self.events if kind != "log"]
            self.assertCountEqual(terminal, IDS[:n])
        self.assertLessEqual(counters[1], 5)
        self.assertGreater(counters[1], 1)
        self.assertEqual(len(list(self.root.rglob("*.txt"))), 186)


if __name__ == "__main__":
    unittest.main()
