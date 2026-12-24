"""Offline display maintenance checks. No subprocess or physical device."""

import threading
import unittest
from unittest.mock import patch

from engine import panels
from engine.install_core import Installation, _Failure, _Stopped


IP = "192.0.2.51"
USER = "am get-current-user"
MEDIA = "cmd media_session volume --stream 3"
MODE = "settings --user 10 get system screen_brightness_mode"
LEVEL = "settings --user 10 get system screen_brightness"
TIMEOUT = "settings --user 10 get system screen_off_timeout"
POWER = "dumpsys power"
AWAKE = "  mWakefulness=Awake\n  mWakefulnessChanging=false\n  Private diagnostic"
ASLEEP = "mWakefulness=Asleep"
SOUND = "[V] will control stream=3 (STREAM_MUSIC)\n[V] volume is 6 in range [0..15]"


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.log = []
        self.service = Installation("", lambda *a: self.log.append(a), threading.Event())
        self.command = self.enterContext(patch.object(self.service, "command"))
        self.enterContext(patch.object(self.service.cancel, "wait", return_value=False))

    def run_action(self, action, value, *answers):
        self.command.reset_mock()
        self.command.side_effect = [
            (0, reply) if isinstance(reply, str) else reply for reply in answers
        ]
        return panels.run_panel(self.service, IP, action, dict(value=value))

    def calls(self):
        commands = []
        for call in self.command.call_args_list:
            args = call.args[0]
            self.assertEqual(args[:3], ["-s", IP + ":5555", "shell"])
            commands.append(" ".join(args[3:]))
        return commands

    def test_invalid_action_or_value_rejected_before_device_access(self):
        for action, values in {
            "volume": [True, 101, -1, "50", 5.0, None],
            "brightness": [True, 0, 101, "80", 3.0, None],
            "timeout": [True, 31, 0, "300", 300.0, None],
            "panelStatus": [0],
            "wake": [0],
            "sleep": [False],
            "toggle": [None],
        }.items():
            for value in values:
                with self.subTest(action=action, value=value):
                    with self.assertRaises(ValueError):
                        self.run_action(action, value)
                    self.command.assert_not_called()

    def test_valid_values_have_readable_targets(self):
        for action, values in {
            "volume": (0, 100),
            "brightness": (1, 100),
            "timeout": (30, 60, 120, 300, 600, 1800, 3600),
        }.items():
            for value in values:
                self.assertIn(str(value), panels.validate(action, value))
        for action in ("panelStatus", "wake", "sleep"):
            self.assertTrue(panels.validate(action, None))

    def test_status_reports_only_recognized_readings_for_same_user(self):
        msg, data = self.run_action(
            "panelStatus", None, "10", SOUND, "0", "128", "600000", AWAKE, "10"
        )
        self.assertEqual(
            data["panel"],
            {"volume": "40%", "brightness": "手动 50%", "timeout": "600 秒", "power": "亮屏"},
        )
        self.assertFalse(data["partial"])
        self.assertEqual(data["userId"], "10")
        self.assertIn("600 秒", msg)
        self.assertNotIn("Private diagnostic", str((msg, data, self.log)))
        self.assertEqual(self.calls(), [USER, MEDIA + " --get", MODE, LEVEL, TIMEOUT, POWER, USER])

    def test_partial_status_preserves_good_readings_without_leaking_raw_messages(self):
        msg, data = self.run_action(
            "panelStatus",
            None,
            "10",
            (1, "Private diagnostic"),
            "1",
            "255",
            "null",
            "mWakefulness=Dreaming",
            "10",
        )
        self.assertEqual(
            data["panel"],
            {"volume": "未知", "brightness": "自动 100%", "timeout": "未知", "power": "未知"},
        )
        self.assertTrue(data["partial"])
        self.assertIn("未知", msg)
        self.assertNotIn("Private diagnostic", str((msg, data, self.log)))

    def test_status_discarded_when_user_changes(self):
        with self.assertRaises(_Failure):
            self.run_action("panelStatus", None, "10", SOUND, "0", "128", "30000", AWAKE, "0")

    def test_volume_scales_to_nearest_device_step_and_verifies_same_range(self):
        args = ("10", SOUND, "10", "[V] will set volume to index=8\n[V] Connecting to AudioService")
        msg, data = self.run_action("volume", 50, *args, "volume is 8 in range [0..15]", "10")
        self.assertTrue(data["changed"])
        self.assertEqual(data["panel"], {"volume": "53%"})
        self.assertIn("8", msg)
        self.assertEqual(
            self.calls(), [USER, MEDIA + " --get", USER, MEDIA + " --set 8", MEDIA + " --get", USER]
        )
        for reply in ("volume is 8 in range [0..16]", SOUND, "unrecognized"):
            with self.subTest(reply=reply), self.assertRaisesRegex(_Failure, "待核实"):
                self.run_action("volume", 50, *args, reply, "10")
            self.assertEqual(self.calls().count(MEDIA + " --set 8"), 1)

    def test_volume_respects_nonzero_minimum_and_legacy_device_range(self):
        self.run_action(
            "volume",
            0,
            "10",
            (1, "cmd: Can't find service: media_session"),
            "volume is 5 in range [2..10]",
            "10",
            "",
            "volume is 2 in range [2..10]",
            "10",
        )
        self.assertEqual(
            self.calls(),
            [
                USER,
                MEDIA + " --get",
                "media volume --stream 3 --get",
                USER,
                "media volume --stream 3 --set 2",
                "media volume --stream 3 --get",
                USER,
            ],
        )

    def test_ambiguous_values_and_permission_denied_never_trigger_writes(self):
        for response in (
            "volume is 16 in range [0..15]",
            "volume is 5 in range [5..5]",
            "volume is 5 in range [6..15]",
            "volume is -1 in range [0..15]",
            SOUND + "\n" + SOUND,
            SOUND + "\nError: denied",
            (1, "Permission denied"),
            "volume is 5",
        ):
            with self.subTest(response=response), self.assertRaises(_Failure):
                self.run_action("volume", 60, "10", response)
            self.assertEqual(self.calls(), [USER, MEDIA + " --get"])

    def test_brightness_refuses_auto_unknown_and_nonstandard_scale(self):
        for replies in (("1",), ("null",), ("0", "256"), ("0", "1\n2"), ("0", "-1")):
            with self.subTest(replies=replies), self.assertRaises(_Failure):
                self.run_action("brightness", 80, "10", *replies)
            self.assertEqual(self.calls(), [USER, MODE, LEVEL][: 1 + len(replies)])

    def test_manual_brightness_reads_mode_again_and_pins_android_user(self):
        _, data = self.run_action("brightness", 80, "10", "0", "255", "10", "", "0", "204", "10")
        self.assertEqual(data["panel"], {"brightness": "手动 80%"})
        self.assertEqual(
            self.calls(),
            [
                USER,
                MODE,
                LEVEL,
                USER,
                "settings --user 10 put system screen_brightness 204",
                MODE,
                LEVEL,
                USER,
            ],
        )
        with self.assertRaisesRegex(_Failure, "待核实"):
            self.run_action("brightness", 80, "10", "0", "255", "10", "", "1", "204", "10")

    def test_timeout_writes_milliseconds_once_and_never_accepts_other_user(self):
        args = ("10", "600000", "10", "", "30000")
        _, data = self.run_action("timeout", 30, *args, "10")
        self.assertEqual(data["panel"], {"timeout": "30 秒"})
        self.assertEqual(
            self.calls(),
            [
                USER,
                TIMEOUT,
                USER,
                "settings --user 10 put system screen_off_timeout 30000",
                TIMEOUT,
                USER,
            ],
        )
        with self.assertRaisesRegex(_Failure, "待核实"):
            self.run_action("timeout", 30, *args, "0")
        for invalid in ("null", "-1", "0", "11111111111", "1\n2"):
            with self.subTest(invalid=invalid), self.assertRaises(_Failure):
                self.run_action("timeout", 30, "10", invalid)
            self.assertEqual(self.calls(), [USER, TIMEOUT])

    def test_already_matched_settings_or_screen_skip_every_write(self):
        for action, value, reply in (
            ("volume", 40, (SOUND,)),
            ("brightness", 50, ("0", "128")),
            ("timeout", 600, ("600000",)),
            ("wake", None, (AWAKE,)),
            ("sleep", None, (ASLEEP,)),
        ):
            with self.subTest(action=action):
                msg, data = self.run_action(action, value, "10", *reply, "10")
                self.assertFalse(data["changed"])
                self.assertIn("无需", msg)
                self.assertEqual(len(self.calls()), len(reply) + 2)

    def test_power_keys_are_directional_and_delayed_readback_never_repeats_input(self):
        for action, key, initial, final in (
            ("wake", "KEYCODE_WAKEUP", ASLEEP, AWAKE),
            ("sleep", "KEYCODE_SLEEP", AWAKE, ASLEEP),
        ):
            with self.subTest(action=action):
                _, data = self.run_action(
                    action, None, "10", initial, "10", "", initial, final, "10"
                )
                self.assertTrue(data["changed"])
                self.assertEqual(
                    self.calls(), [USER, POWER, USER, "input keyevent " + key, POWER, POWER, USER]
                )

    def test_unknown_or_ambiguous_power_never_writes_and_failed_readback_never_retries(self):
        for state in (
            "UNKNOWN",
            "mWakefulness=Dozing",
            AWAKE + "\n" + ASLEEP,
            "mWakefulness=Dreaming",
        ):
            with self.subTest(state=state), self.assertRaises(_Failure):
                self.run_action("wake", None, "10", state)
            self.assertEqual(self.calls(), [USER, POWER])
        with self.assertRaisesRegex(_Failure, "待核实"):
            self.run_action("wake", None, "10", ASLEEP, "10", "", ASLEEP, ASLEEP, ASLEEP, "10")
        self.assertEqual(self.calls().count("input keyevent KEYCODE_WAKEUP"), 1)

    def test_current_user_is_required_and_cannot_change_at_submission(self):
        for user in ("-1", "current", "10\n11", "010", "２", "2147483648"):
            with self.subTest(user=user), self.assertRaises(_Failure):
                self.run_action("sleep", None, user)
            self.assertEqual(self.calls(), [USER])
        with self.assertRaises(_Failure):
            self.run_action("sleep", None, "10", AWAKE, "0")
        self.assertEqual(self.calls(), [USER, POWER, USER])

    def test_transitional_power_is_not_a_stable_reading(self):
        transition = "  mWakefulness=Asleep\n  mWakefulnessChanging=true"
        with self.assertRaises(_Failure):
            self.run_action("wake", None, "10", transition, "10", "", AWAKE, "10")
        self.assertEqual(self.calls(), [USER, POWER])
        self.run_action("sleep", None, "10", AWAKE, "10", "", transition, ASLEEP, "10")
        self.assertEqual(
            self.calls(), [USER, POWER, USER, "input keyevent KEYCODE_SLEEP", POWER, POWER, USER]
        )

    def test_invalid_readings_cannot_be_combined_into_a_success(self):
        with self.assertRaises(_Failure):
            self.run_action("panelStatus", None, "10", "unknown", "null", "null", "unknown", "10")
        self.assertEqual(self.calls(), [USER, MEDIA + " --get", MODE, TIMEOUT, POWER, USER])

    def test_failed_or_canceled_submission_remains_unconfirmed(self):
        for reply in ((1, "denied"), "Error: denied", OSError("failure"), "unexpected"):
            with self.subTest(reply=reply), self.assertRaisesRegex(_Failure, "待核实"):
                self.run_action("sleep", None, "10", AWAKE, "10", reply)
            self.assertEqual(self.calls().count("input keyevent KEYCODE_SLEEP"), 1)
        with self.assertRaisesRegex(_Stopped, "待核实"):
            self.run_action("sleep", None, "10", AWAKE, "10", _Stopped())
        self.service.cancel.set()
        with self.assertRaises(_Stopped):
            self.run_action("sleep", None)
        self.command.assert_not_called()
