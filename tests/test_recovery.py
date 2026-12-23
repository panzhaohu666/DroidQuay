"""Installation journal recovery using isolated files and invented addresses."""

import os
import unittest
from unittest.mock import patch

from engine.archives import read_report
from engine.console import Console
from engine.recovery import InstallJournal
from test_jobs_support import scratch


A, B, C = "192.0.2.21", "192.0.2.22", "192.0.2.23"


class Recovery(unittest.TestCase):
    def setUp(self):
        self.root = scratch(self) / "workspace"
        self.journal = InstallJournal(self.root)
        self.path = self.root / "active-install.jsonl"
        self.job = dict(
            id="ab23cd45ef01",
            action="install",
            title="安装应用",
            start=1700000000,
            target="org.example.panel 2.2",
            rows={A: {}, B: {}, C: {}},
            paths=["private.apk"],
        )
        self.row = dict(
            state="ok",
            message="已核验",
            start=1700000001,
            end=1700000003,
            data=dict(
                beforeVersion="2.1",
                afterVersion="2.2",
                version="2.2",
                installAttempts=1,
                stage="已完成",
                path="private.apk",
            ),
            logs=[dict(message="private.apk")],
        )

    def test_absent_does_not_create_files(self):
        self.assertIsNone(self.journal.recover())
        self.journal.finish()
        self.assertFalse(self.root.exists())

    def test_partial_recovery_does_not_run_or_leak_paths(self):
        self.journal.begin(self.job)
        self.journal.append(A, self.row)
        self.journal.append(B, dict(self.row, state="fail", message="失败 /tmp/private.apk"))
        self.assertNotIn("private.apk", self.path.read_text(encoding="utf8"))
        with self.path.open("ab") as fp:
            fp.write(b'{"ip":"192.0.2.23","message":"\xe6')
        reader = InstallJournal(self.root)
        with patch("subprocess.Popen", side_effect=AssertionError) as spawn:
            result = reader.recover()
            spawn.assert_not_called()
        self.assertTrue(result["recovered"])
        self.assertEqual(result["id"], self.job["id"])
        self.assertEqual(list(result["rows"]), [A, B, C])
        self.assertEqual(result["rows"][A]["data"]["afterVersion"], "2.2")
        self.assertEqual(result["rows"][B]["state"], "fail")
        unknown = result["rows"][C]
        self.assertEqual(unknown["state"], "fail")
        self.assertEqual(unknown["data"]["stage"], "待核实")
        self.assertIn("只查版本", unknown["message"])
        self.assertIn("空间", unknown["message"])
        Console.export(result, self.root / "Exports")
        self.assertEqual(read_report(result["csv"])["failed"], [B, C])
        self.assertTrue(self.path.exists())
        reader.finish()
        self.assertFalse(self.path.exists())

    def test_exclusive_publication_and_ownership(self):
        self.journal.begin(self.job)
        other = InstallJournal(self.root)
        before = self.path.read_bytes()
        with self.assertRaises(FileExistsError):
            other.begin(self.job)
        other.finish()
        self.assertEqual(self.path.read_bytes(), before)
        self.journal.finish()
        self.journal.finish()
        self.assertFalse(self.path.exists())

    def test_malformed_completed_line_cannot_be_removed_by_reader(self):
        self.journal.begin(self.job)
        with self.path.open("ab") as fp:
            fp.write(b"invalid\n")
        reader = InstallJournal(self.root)
        with self.assertRaises(ValueError):
            reader.recover()
        reader.finish()
        self.assertTrue(self.path.exists())

    def test_replaced_journal_is_not_modified(self):
        self.journal.begin(self.job)
        reader = InstallJournal(self.root)
        reader.recover()
        self.path.rename(self.root / "original")
        self.path.write_bytes(b"unrelated")
        with self.assertRaises(ValueError):
            self.journal.append(A, self.row)
        with self.assertRaises(ValueError):
            reader.finish()
        self.assertEqual(self.path.read_bytes(), b"unrelated")

    def test_valid_terminal_states_and_target_membership(self):
        with self.assertRaises(ValueError):
            self.journal.begin(dict(self.job, action="check"))
        self.journal.begin(self.job)
        with self.assertRaises(ValueError):
            self.journal.append("192.0.2.200", self.row)
        with self.assertRaises(ValueError):
            self.journal.append(A, dict(self.row, state="running"))
        for ip, state in zip((A, B, C), ("ok", "skip", "cancel")):
            self.journal.append(ip, dict(self.row, state=state))
        with self.assertRaises(ValueError):
            self.journal.append(A, self.row)
        rows = InstallJournal(self.root).recover()["rows"]
        self.assertEqual([r["state"] for r in rows.values()], ["ok", "skip", "cancel"])

    def test_in_place_change_cannot_be_appended_or_deleted(self):
        self.journal.begin(self.job)
        altered = self.path.read_bytes().replace(b"org.example.panel", b"org.example.other")
        self.path.write_bytes(altered)
        # Also exercise filesystems where the original and edited times might coincide.
        os.utime(self.path, (1700000000, 1700000000))
        with self.assertRaises(ValueError):
            self.journal.append(A, self.row)
        with self.assertRaises(ValueError):
            self.journal.finish()
        self.assertEqual(self.path.read_bytes(), altered)

    def test_local_path_only_and_failed_header_write(self):
        with self.assertRaises(ValueError):
            InstallJournal("relative").begin(self.job)
        with patch("engine.recovery.os.fsync", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                self.journal.begin(self.job)
        self.assertFalse(self.path.exists())
