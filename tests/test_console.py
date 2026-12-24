"""Desktop bridge checks. No ADB, network or real devices."""

import threading
import unittest
from pathlib import Path
from test_jobs_support import scratch
from unittest.mock import patch

from engine.console import Console

A, B = "10.0.2.31", "10.0.2.32"


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        self.root = scratch(self)
        self.adb = self.root / "adb.exe"
        self.adb.touch()
        self.events = []
        self.c = Console(self.root, self.events.append)
        self.ask = self.c.handle

    def add(self):
        return self.ask({"cmd": "add", "text": f"{A}:5555，{B}\n{A}", "group": "东侧"})

    def test_init_empty(self):
        self.assertFalse(self.ask({"cmd": "init"})["devices"])

    def test_add_accepts_all_three_private_ranges_and_normalizes_port(self):
        ips = [
            "10.0.0.1", "10.255.255.254",
            "172.16.0.1", "172.31.255.254",
            "192.168.0.1", "192.168.255.254",
        ]
        rows = self.ask(dict(cmd="add", text="；".join(ips) + " 10.0.0.1:5555"))
        self.assertEqual([r["ip"] for r in rows], ips)

    def test_add_rejects_non_private_addresses_even_with_default_port(self):
        for ip in (
            "8.8.8.8", "9.255.255.255", "11.0.0.0", "172.15.255.255", "172.32.0.0",
            "192.167.255.255", "192.169.0.0", "100.64.0.1", "100.127.255.254",
            "169.254.1.1", "127.0.0.1", "192.0.2.1", "198.18.0.1",
        ):
            with self.subTest(ip=ip):
                with self.assertRaisesRegex(ValueError, "私网") as error:
                    self.ask(dict(cmd="add", text=ip + ":5555"))
                self.assertIn(ip, str(error.exception))
        self.assertEqual(self.c.db.devices, {})
        self.assertFalse(self.c.db.file.exists())

    def test_private_prefix_does_not_override_invalid_ipv4_or_port(self):
        for address in ("10.0.0.256", "10.01.2.3", "172.16.0.1:5556", "::ffff:10.0.0.1", "10.0.0.0/8"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                self.ask(dict(cmd="add", text=address))

    def test_mixed_lists_do_not_partially_update_memory_or_disk(self):
        expected = self.ask(dict(cmd="add", text="10.0.0.8", group="原分组"))
        saved = self.c.db.file.read_bytes()
        for name, text in (
            ("名单.txt", "172.20.1.1, 203.0.113.1, 10.0.0.9"),
            ("名单.csv", "IP,名称,分组\n10.0.0.9,甲,一楼\n203.0.113.1:5555,乙,二楼"),
        ):
            with self.subTest(name=name):
                path = self.root / name
                path.write_text(text, encoding="utf-8-sig")
                preview = self.ask(dict(cmd="readList", path=str(path)))
                with self.assertRaisesRegex(ValueError, "私网"):
                    self.ask(dict(cmd="add", text=preview))
                self.assertEqual(self.ask(dict(cmd="init"))["devices"], expected)
                self.assertEqual(self.c.db.file.read_bytes(), saved)
                self.assertFalse(self.events)

    def test_import_atomic_dedup_edit_remove(self):
        self.assertEqual([r["ip"] for r in self.add()], [A, B])
        with self.assertRaises(ValueError):
            self.ask({"cmd": "add", "text": "10.0.2.6;bogus"})
        self.ask({"cmd": "edit", "ip": A, "name": "会议屏", "group": "北楼"})
        self.add()
        saved = Console(self.root, self.events.append).handle({"cmd": "init"})[
            "devices"
        ]
        self.assertEqual(
            (len(saved), saved[0]["name"], saved[0]["group"]), (2, "会议屏", "北楼")
        )
        self.assertEqual(
            [r["ip"] for r in self.ask({"cmd": "remove", "ips": [A]})], [B]
        )

    def test_no_implicit_dispatch(self):
        self.add()
        for req in [
            dict(action="install", ips=[A]),
            dict(action="reboot", ips=[A]),
            dict(action="shell", ips=[B]),
            dict(action="ping", ips=[]),
            dict(action="health", ips=["10.0.2.88"]),
        ]:
            with self.assertRaises(ValueError):
                self.ask({"cmd": "run", **req})
        self.assertFalse(self.events)

    def test_demo_is_local(self):
        demo = Console(self.root, self.events.append, demo=True)
        info = demo.handle({"cmd": "init"})
        self.assertTrue(info["demo"] and info["devices"])
        with self.assertRaises(ValueError):
            demo.handle(
                {"cmd": "run", "action": "health", "ips": [info["devices"][0]["ip"]]}
            )
        self.assertFalse(self.ask({"cmd": "init"})["devices"])

    def test_busy_progress_report(self):
        self.add()
        gate = threading.Event()
        self.addCleanup(gate.set)

        def fake(action, ips, opts, emit, cancel):
            gate.wait(5)
            emit(A, "running", "查询", {})
            emit(A, "ok", "系统就绪", {"android": "12", "model": "Panel"})
            emit(B, "fail", "=failed", {})

        self.c.db.prefs["adb"] = str(self.adb)
        with patch("engine.console.jobs.run", fake):
            self.ask({"cmd": "run", "action": "health", "ips": [A, B]})
            with self.assertRaises(ValueError):
                self.ask({"cmd": "remove", "ips": [A]})
            gate.set()
            self.c.thread.join(5)
        self.assertEqual(self.events[-1]["event"], "done")
        saved = Console(self.root, self.events.append).handle({"cmd": "init"})
        self.assertEqual(saved["devices"][0]["model"], "Panel")
        self.assertEqual(saved["history"][0]["rows"][B]["state"], "fail")
        self.assertIn(
            "'=failed", Path(saved["history"][0]["csv"]).read_text("utf-8-sig")
        )

    def test_failure_never_reported_as_pass(self):
        self.add()
        self.c.db.prefs["adb"] = str(self.adb)
        with patch("engine.console.jobs.run", side_effect=ValueError("bad data")):
            self.ask({"cmd": "run", "action": "health", "ips": [A]})
            self.c.thread.join(5)
        self.assertEqual(self.events[-1]["job"]["rows"][A]["state"], "fail")

    def test_health_reachability_is_independent_of_report_completion(self):
        self.add()
        self.c.db.prefs["adb"] = str(self.adb)

        def fake(action, ips, opts, emit, cancel):
            emit(A, "fail", "体检未完成，无法读取可用空间", {"reachable": True})
            emit(B, "fail", "设备未上线", {})

        with patch("engine.console.jobs.run", fake):
            self.ask({"cmd": "run", "action": "health", "ips": [A, B]})
            self.c.thread.join(5)
        saved = Console(self.root, self.events.append).handle({"cmd": "init"})
        self.assertEqual([d["online"] for d in saved["devices"]], [True, False])
        self.assertEqual(saved["history"][0]["rows"][A]["state"], "fail")

    def test_bad_settings(self):
        for p in (0, 5, -2):
            with self.assertRaises(ValueError):
                self.ask({"cmd": "settings", "settings": {"parallel": p}})

    def test_utf_text_and_csv(self):
        file = self.root / "名单.csv"
        file.write_text("IP,名称,分组\n10.0.2.5,西大厅,一楼\n", encoding="utf-8-sig")
        text = self.ask({"cmd": "readList", "path": str(file)})
        self.assertEqual(self.ask({"cmd": "add", "text": text})[0]["name"], "西大厅")

    def test_legacy_xls_column_three(self):
        import struct

        def record(tag, body=b""):
            return struct.pack("<HH", tag, len(body)) + body

        contents = record(0x209, struct.pack("<HHH", 0x300, 16, 0))
        contents += record(0x200, struct.pack("<5H", 0, 3, 0, 3, 0))
        for i, t in enumerate([b"IP", A.encode(), B.encode()]):
            contents += record(0x204, struct.pack("<4H", i, 2, 0, len(t)) + t)
        file = self.root / "名单.xls"
        file.write_bytes(contents + record(10))
        text = self.ask({"cmd": "readList", "path": str(file)})
        self.assertEqual(
            [d["ip"] for d in self.ask({"cmd": "add", "text": text})], [A, B]
        )

    def test_bad_csv_cannot_silently_ignore_target(self):
        with self.assertRaises(ValueError):
            self.ask({"cmd": "add", "text": "IP,名称,分组\n10.0.2.3,Test,A,10.0.2.4"})
        self.assertEqual(self.ask({"cmd": "init"})["devices"], [])
