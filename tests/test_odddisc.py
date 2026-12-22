"""A blank, data, music or upside-down disc is named in plain words."""

import types
import unittest
from unittest import mock

from discrip import identify, makemkv, odddisc
from discrip.robot import DRIVE_EMPTY_CLOSED, DRIVE_INSERTED, Drive


def drive(state=DRIVE_INSERTED):
    return Drive(0, state, 0, "BD-RE", "", "E:")


class Describe(unittest.TestCase):
    def test_kinds(self):
        self.assertIn("blank disc", odddisc.describe([], True))
        self.assertIn("music CD", odddisc.describe(["Track01.cda", "Track02.cda"], False))
        self.assertEqual(odddisc.describe(["a.txt", "b", "c", "d", "e"], False),
                         "This is a data disc, not a film: it holds a.txt, b, c and 2 more.")

    def test_a_film_or_a_bad_read_is_left_to_makemkv(self):
        for names in (["AUDIO_TS", "VIDEO_TS"], ["BDMV", "CERTIFICATE"], ["AUDIO_TS"], [], None):
            self.assertEqual(odddisc.describe(names, False), "", names)


class Scan(unittest.TestCase):
    def scan(self, error, d, names=None, blank=False):
        with mock.patch.object(identify, "_reuse_scan", return_value=None), \
                mock.patch.object(makemkv, "disc_info", side_effect=error), \
                mock.patch.object(identify, "resolve_drive", return_value=d), \
                mock.patch.object(odddisc.proc, "IS_WINDOWS", True), \
                mock.patch.object(odddisc.discid, "_windows_drives", return_value=[("E", 5, "")]), \
                mock.patch.object(odddisc, "_names", return_value=names), \
                mock.patch.object(odddisc, "is_blank", return_value=blank) as asked, \
                self.assertRaises(makemkv.MakeMKVError) as cm:
            identify.scan(types.SimpleNamespace(), None, "disc:0", [])
        self.asked = asked
        return str(cm.exception)

    def test_the_words_reach_the_error(self):
        none = makemkv.NoTitlesError("No titles found on disc:0")
        self.assertIn("blank disc", self.scan(none, drive(), None, True))
        self.assertIn("data disc", self.scan(none, drive(), ["setup.exe"]))
        self.asked.assert_not_called()                              # files on it: not blank, so not asked
        self.assertIn("label up", self.scan(none, drive(DRIVE_EMPTY_CLOSED)))
        self.assertIn("No titles", self.scan(none, drive(), ["VIDEO_TS"]))

    def test_other_errors_keep_their_own_words(self):
        rule = makemkv.MakeMKVError("MakeMKV rejected the track selection rule")
        self.assertIn("selection rule", self.scan(rule, drive(), ["setup.exe"]))

    def test_asking_windows_never_breaks_the_scan(self):
        with mock.patch.object(odddisc.proc, "capture", side_effect=OSError("no powershell")):
            self.assertFalse(odddisc.is_blank("E"))
        done = types.SimpleNamespace(stdout="BLANK\n")
        with mock.patch.object(odddisc.proc, "capture", return_value=done) as run:
            self.assertTrue(odddisc.is_blank("E"))
        self.assertIn(r"'E:\'", run.call_args[0][0][-1])


if __name__ == "__main__":
    unittest.main()
