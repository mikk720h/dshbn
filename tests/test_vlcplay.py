import unittest
from pathlib import Path
from unittest import mock

from discrip import vlcplay


class VlcTests(unittest.TestCase):
    def test_command(self):
        cmd = vlcplay.moment_command("vlc", Path("ep.mkv"), 612.4, 4, 1)
        self.assertEqual(cmd[:3], ["vlc", "--start-time=610.40", "--stop-time=622.40"])
        self.assertIn("--sub-track=3", cmd)                      # VLC counts tracks from 0
        self.assertIn("--audio-track=0", cmd)
        self.assertEqual(cmd[-1], "ep.mkv")
        self.assertIn("--start-time=0.00", vlcplay.moment_command("vlc", Path("e.mkv"), 1.0, None))   # not < 0
        self.assertFalse(any(a.startswith("--sub-track") for a in vlcplay.moment_command("vlc", Path("e"), 5, None)))

    def test_whole_file_has_no_stop_and_stays_open(self):
        with mock.patch("subprocess.Popen") as popen:
            self.assertTrue(vlcplay.play_file("vlc", Path("s.mkv"), 3, 1))
        cmd = popen.call_args.args[0]
        self.assertIn("--sub-track=2", cmd)
        self.assertFalse([a for a in cmd if a.startswith(("--start-time", "--stop-time")) or a == "--play-and-exit"])

    def test_play_starts_vlc_on_its_own(self):
        with mock.patch("subprocess.Popen") as popen:
            self.assertTrue(vlcplay.play_moment("vlc", Path("ep.mkv"), 30, 2, 1))
        self.assertIn("--sub-track=1", popen.call_args.args[0])
        with mock.patch("subprocess.Popen", side_effect=OSError("missing")):
            self.assertFalse(vlcplay.play_moment("vlc", Path("ep.mkv"), 30, 2))
