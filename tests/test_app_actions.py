"""Pinned third-party actions, using only scripted local responses."""

import threading
import unittest
from unittest.mock import patch

from engine import extras
from test_jobs_support import scratch


IP, OTHER = "192.0.2.17", "192.0.2.18"
PACKAGE = "org.example.app"
PLAN = {"userId": "10", "versionCode": "37"}
LIST = "package:org.example.app versionCode:37"
PROBE = [(0, "10"), (0, LIST), (0, "10")]
WRITES = ("launch", "stopApp", "uninstall")


class AppActions(unittest.TestCase):
    def setUp(self):
        self.adb = scratch(self) / "adb.exe"
        self.adb.touch()
        self.events = []
        self.cancel = threading.Event()
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.enterContext(patch.object(extras.Installation, "wait_ready", return_value=()))
        self.command = self.enterContext(patch.object(extras.Installation, "command"))

    def run_action(self, action, replies, ips=(IP,), **opts):
        self.command.reset_mock()
        self.command.side_effect = replies
        self.events.clear()
        args = dict(adb=str(self.adb), package=PACKAGE, parallel=1)
        if action in WRITES:
            args["expected"] = {ip: dict(PLAN) for ip in ips}
        extras.run_extra(
            action, ips, {**args, **opts}, lambda *event: self.events.append(event), self.cancel
        )
        return self.events[-1]

    def commands(self):
        return [entry.args[0][3:] for entry in self.command.call_args_list]

    def test_plan_uses_pinned_user_keeps_large_version_and_hides_other_packages(self):
        listing = "package:org.example.other versionCode:1\npackage:org.example.app versionCode:9007199254740993"
        event = self.run_action("appPlan", [(0, "0"), (0, listing), (0, "0")])
        self.assertEqual(event[1], "ok")
        self.assertEqual(event[3], {"userId": "0", "versionCode": "9007199254740993"})
        self.assertNotIn("org.example.other", str(self.events))
        self.assertEqual(
            self.commands(),
            [
                ["am", "get-current-user"],
                ["pm", "list", "packages", "-3", "--show-versioncode", "--user", "0"],
                ["am", "get-current-user"],
            ],
        )

    def test_bad_package_or_incomplete_approval_rejected_before_any_device(self):
        for package in ("android", "org.example.", "a.b\n", "x.y -k", None, {}, 7):
            with self.subTest(package=package), self.assertRaises(ValueError):
                self.run_action("appPlan", [], package=package)
            self.command.assert_not_called()
        for action in WRITES:
            for expected in (
                None,
                {IP: PLAN},
                {IP: PLAN, OTHER: {}},
                {IP: PLAN, OTHER: PLAN, "x": PLAN},
            ):
                with self.subTest(action=action, expected=expected), self.assertRaises(ValueError):
                    self.run_action(action, [], [IP, OTHER], expected=expected)
                self.command.assert_not_called()

    def test_rejects_ambiguous_and_out_of_range_ids_before_they_become_arguments(self):
        for user in ("current", "-1", "001", "1\n2", "２", "2147483648"):
            with self.subTest(user=user):
                self.assertEqual(self.run_action("appPlan", [(0, user)])[1], "fail")
                self.assertEqual(self.commands(), [["am", "get-current-user"]])
        for code in ("-1", "００", "037", "9223372036854775808", "1" * 100):
            with self.subTest(code=code):
                event = self.run_action(
                    "appPlan", [(0, "0"), (0, "package:" + PACKAGE + " versionCode:" + code)]
                )
                self.assertEqual(event[1], "fail")
                self.assertEqual(self.command.call_count, 2)

    def test_stale_user_or_package_cannot_trigger_any_write(self):
        for action in WRITES:
            for listing in (
                (0, ""),
                (0, "package:org.example.app2 versionCode:37"),
                (0, "package:org.example.app"),
                (0, LIST + "\n" + LIST.replace("37", "38")),
                (0, "Error: Unknown option: --show-versioncode"),
                (1, "package:org.example.other\nError: connection lost"),
                (1, LIST),
                (0, LIST + "\nERROR"),
            ):
                with self.subTest(action=action, listing=listing):
                    self.assertEqual(self.run_action(action, [(0, "10"), listing])[1], "fail")
                    self.assertEqual(self.command.call_count, 2)
                    self.assertNotIn("org.example.other", str(self.events))
            for replies in (
                [(0, "10"), (0, LIST.replace("37", "38")), (0, "10")],
                [(0, "11"), (0, LIST), (0, "11")],
                [(0, "10"), (0, LIST), (0, "0")],
            ):
                with self.subTest(action=action, replies=replies):
                    self.assertEqual(self.run_action(action, replies)[1], "fail")
                    self.assertTrue(
                        all(cmd[1] in ("get-current-user", "list") for cmd in self.commands())
                    )

    def test_uninstall_is_single_version_pinned_and_verified_for_each_device(self):
        replies = [*PROBE, (0, "Success"), (0, "package:android\npackage:org.example.app2")]
        self.run_action("uninstall", replies * 2, [IP, OTHER])
        self.assertEqual(
            [(e[0], e[1]) for e in self.events if e[1] != "running"], [(IP, "ok"), (OTHER, "ok")]
        )
        self.assertNotIn("org.example.app2", str(self.events))
        for ip in (IP, OTHER):
            progress = [e[2] for e in self.events if e[0] == ip and e[1] == "running"]
            self.assertIn("版本码", progress[-3])
            self.assertIn("卸载", progress[-2])
            self.assertIn("回读", progress[-1])
        for offset, ip in ((0, IP), (5, OTHER)):
            self.assertEqual(
                self.command.call_args_list[offset + 3].args[0],
                [
                    "-s",
                    ip + ":5555",
                    "shell",
                    "pm",
                    "uninstall",
                    "--user",
                    "10",
                    "--versionCode",
                    "37",
                    PACKAGE,
                ],
            )
            self.assertEqual(
                self.commands()[offset + 4], ["pm", "list", "packages", "--user", "10"]
            )

    def test_uninstall_rejects_unconfirmed_receipt_without_fallback_or_retry(self):
        for reply in (
            (1, "Success"),
            (0, "Success\nFailure"),
            (0, "Failure [DELETE_FAILED]"),
            (-1, "timeout"),
            (0, "Unknown option: --versionCode"),
            (0, ""),
        ):
            with self.subTest(reply=reply):
                event = self.run_action("uninstall", [*PROBE, reply])
                self.assertEqual(event[1], "fail")
                self.assertIn("待核实", event[2])
                self.assertEqual(self.command.call_count, 4)

    def test_unavailable_version_flag_is_explained_without_dropping_protection(self):
        for flag in ("--versionCode", "--user"):
            with self.subTest(flag=flag):
                event = self.run_action(
                    "uninstall", [*PROBE, (1, "Error: Unknown option: " + flag)]
                )
                self.assertEqual(event[1], "fail")
                self.assertIn(flag, event[2])
                self.assertIn("待核实", event[2])
                self.assertEqual(self.command.call_count, 4)

    def test_success_receipt_does_not_replace_complete_readback(self):
        for reply in (
            (0, ""),
            (0, "package:org.example.other"),
            (0, "package:android\npackage:org.example.app"),
            (0, "package:android\ntruncated"),
            (1, "package:android"),
            (0, "package:android\nError: denied"),
        ):
            with self.subTest(reply=reply):
                event = self.run_action("uninstall", [*PROBE, (0, "Success"), reply])
                self.assertEqual(event[1], "fail")
                self.assertIn("待核实", event[2])
                self.assertEqual(self.command.call_count, 5)
                self.assertNotIn("org.example.other", str(self.events))

    def test_stop_requires_the_exact_user_and_installed_stopped_flags_in_target_package(self):
        target = "Package [org.example.app] (88):\n"
        good = "User 10: installed=true stopped=true"
        for output in (
            "",
            good,
            target + good.replace("10:", "0:"),
            target + good.replace("stopped=true", "stopped=false"),
            target + good.replace("installed=true", "installed=false"),
            target + good + " stopped=false",
            target + "Package [org.example.app2] (12):\n" + good,
            "Package [org.example.app\n" + good,
            target + good + "\n" + good,
        ):
            with self.subTest(output=output):
                event = self.run_action("stopApp", [*PROBE, (0, ""), (0, output)])
                self.assertEqual(event[1], "fail")
                self.assertIn("待核实", event[2])
                self.assertEqual(self.command.call_count, 5)

    def test_launch_needs_single_success_and_matching_activity(self):
        good = "Status: ok\nActivity: org.example.app/.Main"
        for reply in (
            (0, ""),
            (1, good),
            (0, "Status: ok"),
            (0, good + "\nStatus: timeout"),
            (0, good.replace("app/", "app2/")),
            (0, good + "\nActivity: org.example.other/.Main"),
            (0, "Error: activity not found\n" + good),
            (0, good.replace(".Main", ".")),
            (0, good + "\nstatus: timeout"),
        ):
            with self.subTest(reply=reply):
                event = self.run_action("launch", [*PROBE, reply])
                self.assertEqual(event[1], "fail")
                self.assertIn("待核实", event[2])
                self.assertEqual(self.command.call_count, 4)

    def test_cancel_after_last_probe_prevents_submission_including_queued_device(self):
        def cancel_before_write(args, timeout):
            reply = PROBE[self.command.call_count - 1]
            if self.command.call_count == 3:
                self.cancel.set()
            return reply

        self.run_action("uninstall", cancel_before_write, [IP, OTHER])
        self.assertEqual(self.command.call_count, 3)
        self.assertEqual([e[1] for e in self.events if e[1] != "running"], ["cancel", "cancel"])
        for event in self.events:
            if event[1] == "cancel":
                self.assertIn("未提交", event[2])

    def test_cancel_while_waiting_for_uninstall_never_assumes_success_or_retries(self):
        def canceled(args, timeout):
            if self.command.call_count == 4:
                self.cancel.set()
                return 0, "Success"
            return PROBE[self.command.call_count - 1]

        event = self.run_action("uninstall", canceled)
        self.assertEqual(event[1], "cancel")
        self.assertIn("待核实", event[2])
        self.assertNotIn("上传", event[2])
        self.assertEqual(self.command.call_count, 4)
