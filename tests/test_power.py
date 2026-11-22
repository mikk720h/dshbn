import sys
import unittest
from unittest import mock

from discrip import power
from tests import POWER_CALLS


class PowerTests(unittest.TestCase):
    def setUp(self):
        POWER_CALLS.clear()

    def test_tests_can_never_shut_the_pc_down(self):
        self.assertIsNot(power._run, None)
        self.assertTrue(power.schedule_shutdown())
        self.assertEqual(len(POWER_CALLS), 1)                      # recorded, not run

    @unittest.skipUnless(sys.platform == "win32", "Windows commands")
    def test_windows_commands(self):
        power.schedule_shutdown()
        power.cancel_shutdown()
        self.assertEqual(POWER_CALLS[0][:4], ["shutdown", "/s", "/t", "60"])
        self.assertEqual(POWER_CALLS[1], ["shutdown", "/a"])

    def test_a_failing_command_is_reported_not_raised(self):
        with mock.patch.object(power, "_run", return_value=False):
            self.assertFalse(power.schedule_shutdown())
