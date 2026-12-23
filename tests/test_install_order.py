"""Device scheduler and package safety tests. Only uses the local in-memory ADB."""

import unittest
from unittest.mock import patch

import test_install

HOST = test_install.HOSTS[0]
PKG = test_install.PKG
PKG2 = ("two.apk", "org.example.second", 3, "3.0")


class Delivery(unittest.TestCase):
    def setUp(self):
        self.e = test_install.Engine()
        self.e.setUp()
        self.e.batch.interval = 0.001

    def run_one(self, fn=None):
        return self.e.run_fake(fn=fn)[HOST]

    def history(self):
        return "\n".join(m for kind, ip, m in self.e.logs if ip == HOST)

    def test_check_only_no_install_even_for_new_apks(self):
        self.e.batch.check_only = True
        self.e.pkgs = [PKG, PKG2]
        self.e.batch.version = lambda ip, name: (41, "1.0") if name == PKG[1] else None
        result, msg = self.run_one()
        self.assertFalse(self.e.installs)
        self.assertEqual(result, "ok")
        self.assertIn("待安装 2", msg)
        self.assertIn("41", self.history())
        self.assertIn("未安装", self.history())
        self.assertIn(PKG2[1], self.history())

    def test_check_only_higher_version_lists_all_packages(self):
        self.e.batch.check_only = True
        self.e.pkgs = [PKG, PKG2]
        self.e.batch.version = lambda ip, name: (85, "next") if name == PKG[1] else (3, "3.0")
        state, msg = self.run_one()
        self.assertEqual(state, "fail")
        self.assertIn(PKG[1], msg)
        self.assertIn("85", msg)
        self.assertIn(PKG2[1], self.history())
        self.assertFalse(self.e.installs)

    def test_check_only_all_current(self):
        self.e.batch.check_only = True
        self.e.versions[HOST] = PKG[2:]
        self.assertEqual(self.run_one()[0], "skip")
        self.assertFalse(self.e.installs)

    def test_check_only_blocks_direct_install(self):
        self.e.batch.check_only = True
        with patch(
            "engine.install_core.subprocess.Popen", side_effect=AssertionError("launched")
        ) as run:
            with self.assertRaisesRegex(Exception, "只读"):
                self.e.batch.command(["-s", HOST + ":5555", "install", "-r", PKG[0]], 1)
            run.assert_not_called()

    def test_same_code_with_unknown_or_conflicting_name_does_not_replace(self):
        for label in ("", "null", "other"):
            with self.subTest(label=label):
                self.e.versions[HOST] = (42, label)
                status, msg = self.run_one()
                self.assertFalse(self.e.installs)
                self.assertEqual(status, "fail")
                self.assertIn("版本名", msg)

    def test_resource_based_label_still_matches_by_code(self):
        self.e.pkgs = [PKG[:3] + ("",)]
        self.e.versions[HOST] = (42, "release")
        self.assertEqual(self.run_one()[0], "skip")
        self.assertFalse(self.e.installs)

    def test_same_code_numeric_order_handles_variable_segments(self):
        for label in ("2.3.10.69", "2.3.10.31.1", "2.3.10.9", "2.3.9.100", "2.3.10.78.999"):
            with self.subTest(label=label):
                self.e.installs.clear()
                self.e.versions[HOST] = (42, label)
                self.assertEqual(self.run_one()[0], "ok")
                self.assertEqual(self.e.installs, [HOST])
                self.assertEqual(self.e.versions[HOST], PKG[2:])

    def test_same_code_no_downgrade_or_ambiguous_replacement(self):
        for label in (
            "2.3.10.100",
            "2.3.10.79.1",
            "2.3.10.79.0",
            "2.3.10.079",
            "2.3.10.69-rc1",
            "1..0",
            "2.3.10.69 beta",
            "v2.3.10.69",
        ):
            with self.subTest(label=label):
                self.e.versions[HOST] = (42, label)
                self.assertEqual(self.run_one()[0], "fail")
                self.assertFalse(self.e.installs)

    def test_same_code_lost_receipt_never_resubmits(self):
        self.e.versions[HOST] = (42, "2.3.10.69")
        self.e.outcome = "connection reset by peer"
        state, msg = self.run_one()
        self.assertEqual(state, "fail")
        self.assertIn("核验", msg)
        self.assertEqual(self.e.installs, [HOST])

    def test_same_code_mixed_versions_only_upgrade_older(self):
        old, exact, newer, unknown, higher = test_install.HOSTS[:5]
        self.e.versions = {
            old: (42, "2.3.10.69"),
            exact: PKG[2:],
            newer: (42, "2.3.10.100"),
            unknown: (42, ""),
            higher: (43, "2.3.10.31.1"),
        }
        result = self.e.run_fake(test_install.HOSTS[:5])
        self.assertEqual(
            [result[ip][0] for ip in test_install.HOSTS[:5]], ["ok", "skip", "fail", "fail", "fail"]
        )
        self.assertEqual(self.e.installs, [old])

    def test_second_package_error_names_package_and_progress(self):
        self.e.pkgs = [PKG, PKG2]
        self.e.batch.version = lambda ip, name: PKG[2:] if name == PKG[1] else None
        self.e.outcome = "Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]"
        status, msg = self.run_one()
        self.assertEqual(status, "fail")
        self.assertIn(PKG2[1], msg)
        self.assertIn("1/2", msg)
        self.assertIn("签名", msg)
        self.assertIn("INSTALL_FAILED_UPDATE_INCOMPATIBLE", msg)
        self.assertEqual(self.e.installs, [HOST])

    def test_known_failures_are_actionable(self):
        for error, hint in [
            ("Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]", "空间"),
            ("Failure [INSTALL_FAILED_USER_RESTRICTED]", "权限"),
            ("Failure [INSTALL_FAILED_OLDER_SDK]", "Android"),
            ("Failure [INSTALL_FAILED_VERSION_DOWNGRADE]", "降级"),
            ("Failure [INSTALL_FAILED_NO_MATCHING_ABIS]", "架构"),
            ("java.lang.SecurityException: not allowed", "权限"),
        ]:
            with self.subTest(error=error):
                self.e.installs.clear()
                self.e.outcome = error
                status, msg = self.run_one()
                self.assertEqual(status, "fail")
                self.assertIn(hint, msg)
                self.assertIn(error, msg)
                self.assertEqual(self.e.installs, [HOST])

    def test_lost_install_output_verified_without_resubmission(self):
        def missing(args, timeout):
            answer = self.e.device(args, timeout)
            if args[0] == "-s" and args[2] == "install":
                return 255, ""
            return answer

        self.assertEqual(self.run_one(missing)[0], "ok")
        self.assertEqual(self.e.installs, [HOST])

    def test_unconfirmed_timeout_does_not_repeat_install(self):
        self.e.outcome = "timeout (600s)"
        status, msg = self.run_one()
        self.assertEqual(self.e.installs, [HOST])
        self.assertEqual(status, "fail")
        self.assertIn("核验", msg)

    def test_only_exact_connection_acknowledgements_are_valid(self):
        def false_connect(args, timeout):
            if args[0] == "connect":
                return 0, "not connected to " + args[1]
            return self.e.device(args, timeout)

        self.e.batch.ready_timeout = 0.01
        status, msg = self.run_one(false_connect)
        self.assertEqual(status, "fail")
        self.assertIn("5555", msg)
        self.assertFalse(self.e.installs)

    def test_ready_allows_daemon_messages_and_already_connected(self):
        def startup(args, timeout):
            if args[0] == "connect":
                return 0, "* daemon started successfully\r\nalready connected to " + args[1]
            if args[-1] == "get-state":
                return 0, "* daemon started successfully\r\ndevice\r\n"
            return self.e.device(args, timeout)

        self.assertEqual(self.run_one(startup)[0], "ok")

    def test_delay_queue_and_new_devices_are_both_served(self):
        order = []

        def jobs(ip, packages):
            order.append(ip)
            if ip == HOST:
                for i in range(4):
                    yield 0
                    order.append(ip)
            return "ok", "done"

        self.e.batch.process = jobs
        out = self.e.run_fake(test_install.HOSTS, parallel=1)
        self.assertEqual(len(out), 10)
        self.assertLess(order.index(HOST, 1), 4)
        self.assertLess(order.index(test_install.HOSTS[2]), 5)
        self.assertEqual(len(self.e.logs), 10)

    def test_cancel_check_never_suggests_an_installation_may_have_run(self):
        self.e.batch.check_only = True
        self.e.stop.set()
        state, msg = self.run_one()
        self.assertEqual(state, "cancel")
        self.assertNotIn("安装", msg)

    def test_no_install_on_package_query_daemon_failure(self):
        def query(args, timeout):
            if "path" in args and args[-1] == PKG[1]:
                return 1, "* daemon failed to start"
            return self.e.device(args, timeout)

        result, msg = self.run_one(query)
        self.assertEqual(result, "fail")
        self.assertFalse(self.e.installs)
        self.assertIn("daemon failed", msg)

    def test_reconnect_lost_while_dumpsys_abandons_unconfirmed_install(self):
        def failed_read(args, timeout):
            if "dumpsys" in args:
                return 1, "error: device offline"
            return self.e.device(args, timeout)

        state, msg = self.run_one(failed_read)
        self.assertEqual(state, "fail")
        self.assertIn("核验", msg)
        self.assertEqual(self.e.installs, [HOST])

    def test_process_cancelled_before_start_creates_no_process(self):
        self.e.stop.set()
        with patch(
            "engine.install_core.subprocess.Popen", side_effect=AssertionError("launched")
        ) as run:
            status = self.e.batch.run(test_install.HOSTS, self.e.pkgs)
            self.assertTrue(all(s == "cancel" for s, _ in status.values()))
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
