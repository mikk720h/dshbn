import argparse
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from discrip import cli, delay
from tests.helpers import make_config

NOW = datetime(2026, 11, 22, 20, 15, 30)


class DelayTests(unittest.TestCase):
    def test_at_time_today_or_tomorrow(self):
        self.assertEqual(delay.at_time("23:00", NOW), datetime(2026, 11, 22, 23, 0))
        self.assertEqual(delay.at_time("7.30", NOW), datetime(2026, 11, 23, 7, 30))      # passed: tomorrow
        self.assertEqual(delay.at_time("20:15", NOW), datetime(2026, 11, 23, 20, 15))    # this minute: tomorrow
        for bad in ("24:00", "9", "nine", "", "12:60"):
            with self.assertRaises(delay.DelayError):
                delay.at_time(bad, NOW)

    def test_wait_is_whole_hours_1_to_24(self):
        self.assertEqual([delay.wait_hours(x) for x in ("1", " 3 ", "24")], [1, 3, 24])
        for bad in ("0", "25", "2h", "90m", "1.5", ""):
            with self.assertRaises(delay.DelayError):
                delay.wait_hours(bad)

    def test_left_text(self):
        self.assertEqual(delay.left_text(NOW + timedelta(hours=1, minutes=24, seconds=10), NOW), "1:24:10")
        self.assertEqual(delay.left_text(NOW - timedelta(seconds=5), NOW), "0:00:00")


class CliTests(unittest.TestCase):
    def test_bad_delay_is_refused_before_anything_starts(self):
        cfg = make_config(Path("/tmp"))
        for at, wait in ((None, "25"), ("25:00", None)):
            args = argparse.Namespace(at=at, wait=wait, drive=None, mode="auto")
            with mock.patch.object(cli, "detect_tools") as tools:
                self.assertEqual(cli.cmd_watch(cfg, args), 2)
            tools.assert_not_called()

    def test_rip_refuses_a_bad_delay_too(self):
        cfg = make_config(Path("/tmp"))
        args = argparse.Namespace(at="7 o'clock", wait=None, drive=None, mode="auto")
        with mock.patch.object(cli, "detect_tools") as tools:
            self.assertEqual(cli.cmd_rip(cfg, args), 2)
        tools.assert_not_called()

    def test_wait_until_a_past_time_returns_at_once(self):
        cli._wait_until(datetime.now() - timedelta(seconds=1))
