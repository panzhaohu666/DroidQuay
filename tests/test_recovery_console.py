"""Exercise restart and journal failure paths with the real dispatcher and no devices."""

import unittest
from unittest.mock import patch

from engine.console import Console
from engine.recovery import InstallJournal
from engine.storage import Registry
from test_jobs_support import scratch

A, B = "192.0.2.27", "192.0.2.28"


class InterruptedInstall(unittest.TestCase):
    def setUp(self):
        self.root = scratch(self)
        self.adb = self.root / "adb.exe"
        self.adb.touch()
        self.messages = []
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.runner = self.enterContext(patch("engine.console.jobs.run"))
        self.c = self.open_console()
        self.c.handle(dict(cmd="add", text=A + "," + B))
        self.c.handle(dict(cmd="settings", settings=dict(adb=str(self.adb))))
        self.c.packages = [dict(name="org.example.app", code=7, label="7")]
        self.req = dict(
            cmd="run",
            action="install",
            confirmed=True,
            packages=self.c.packages,
            ips=[A, B],
        )
        self.journal = InstallJournal(self.root)

    def open_console(self, demo=False):
        c = Console(self.root, self.messages.append, demo)
        self.addCleanup(c.shutdown)
        return c

    def interrupt(self):
        self.journal.begin(
            dict(id="case1", action="install", start=1, rows={A: {}, B: {}})
        )
        self.journal.append(
            A,
            dict(
                start=1, end=2, state="ok", message="完成", data=dict(afterVersion="7")
            ),
        )

    def run_install(self, runner):
        self.runner.side_effect = runner
        self.c.handle(self.req)
        self.c.thread.join(5)
        self.assertFalse(self.c.thread.is_alive())
        self.assertEqual(self.messages[-1]["event"], "done")
        return self.messages[-1]

    def test_restart_recovers_once_without_dispatching_or_exporting(self):
        self.interrupt()
        self.assertFalse(self.open_console(demo=True).db.history)
        self.assertTrue(self.journal.path.exists())
        state = self.open_console().handle(dict(cmd="init"))
        self.assertIn("待核实", state["startupWarning"])
        (job,) = state["history"]
        self.assertTrue(job["recovered"])
        self.assertEqual(job["rows"][A]["state"], "ok")
        self.assertEqual(job["rows"][B]["data"]["stage"], "待核实")
        self.assertFalse(self.journal.path.exists())
        self.assertEqual(self.open_console().db.history, [job])
        self.assertFalse((self.root / "Exports").exists())
        self.runner.assert_not_called()

    def test_failed_workspace_save_keeps_journal_and_does_not_duplicate_after_retry(
        self,
    ):
        self.interrupt()
        with patch.object(Registry, "save", side_effect=OSError("disk")):
            c = self.open_console()
        self.assertIn("disk", c.handle(dict(cmd="init"))["startupWarning"])
        self.assertTrue(self.journal.path.exists())
        c.db.save()
        new = self.open_console()
        self.assertEqual(len(new.db.history), 1)
        self.assertFalse(self.journal.path.exists())

    def test_terminal_rows_recorded_before_job_finishes_including_missing_result(self):
        def run(action, ips, opts, emit, cancel):
            emit(A, "ok", "完成", {})
            self.partial = self.journal.recover()
            raise OSError("runner interrupted")

        done = self.run_install(run)
        self.assertEqual(self.partial["rows"][A]["state"], "ok")
        self.assertEqual(self.partial["rows"][B]["data"]["stage"], "待核实")
        self.assertIn("runner interrupted", done["job"]["rows"][B]["message"])
        self.assertFalse(done["warning"])
        self.assertFalse(self.journal.path.exists())
        self.assertEqual(self.open_console().db.history, [done["job"]])

    def test_save_failure_after_completion_leaves_all_final_rows(self):
        with patch.object(self.c.db, "save", side_effect=OSError("disk")):
            done = self.run_install(lambda *args: None)
        self.assertIn("disk", done["warning"])
        self.assertTrue(self.journal.path.exists())
        self.assertEqual(self.open_console().db.history[0]["rows"][A]["state"], "fail")
        self.assertFalse(self.journal.path.exists())

    def test_corrupt_file_preserved_and_never_overwritten_by_new_install(self):
        self.journal.path.write_bytes(b"bad")
        self.assertIn(
            "恢复", self.open_console().handle(dict(cmd="init"))["startupWarning"]
        )
        with self.assertRaisesRegex(ValueError, "恢复"):
            self.c.handle(self.req)
        self.assertIsNone(self.c.job)
        self.runner.assert_not_called()
        self.assertEqual(self.journal.path.read_bytes(), b"bad")

    def test_append_failure_is_visible_and_history_survives(self):
        with patch.object(InstallJournal, "append", side_effect=OSError("disk")):
            done = self.run_install(lambda *args: None)
        self.assertIn("disk", done["warning"])
        self.assertEqual(len(self.open_console().db.history), 1)

    def test_thread_start_failure_releases_job_and_journal(self):
        with patch("threading.Thread.start", side_effect=RuntimeError("thread")):
            with self.assertRaises(RuntimeError):
                self.c.handle(self.req)
        self.assertIsNone(self.c.job)
        self.assertIsNone(self.c.thread)
        self.assertFalse(self.journal.path.exists())
        self.runner.assert_not_called()
