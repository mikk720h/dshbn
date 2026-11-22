import sys
import unittest
from pathlib import Path
from unittest import mock

from discrip import sounds
from tests.helpers import make_config


@unittest.skipUnless(sys.platform == "win32", "Windows sounds")
class SoundTests(unittest.TestCase):
    def test_done_failed_and_off(self):
        import winsound
        cfg = make_config(Path("/tmp"))
        with mock.patch("winsound.MessageBeep") as beep:
            sounds.disc_done(cfg)
            sounds.disc_done(cfg, ok=False)
            cfg.behavior.sound_when_done = False
            sounds.disc_done(cfg)
        self.assertEqual([c.args[0] for c in beep.call_args_list], [winsound.MB_ICONASTERISK, winsound.MB_ICONHAND])

    def test_own_sound(self):
        import tempfile
        import winsound
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "ding.wav"
            wav.write_bytes(b"RIFF")
            cfg = make_config(Path("/tmp"), behavior={"done_sound": str(wav)})
            with mock.patch("winsound.PlaySound") as play, mock.patch("winsound.MessageBeep") as beep:
                sounds.disc_done(cfg)
                sounds.disc_done(cfg, ok=False)                  # a failure keeps Windows' error sound
            play.assert_called_once()
            self.assertEqual(play.call_args.args[0], str(wav))
            self.assertEqual([c.args[0] for c in beep.call_args_list], [winsound.MB_ICONHAND])

    def test_a_broken_sound_never_stops_a_rip(self):
        with mock.patch("winsound.MessageBeep", side_effect=RuntimeError("no audio device")):
            sounds.disc_done(make_config(Path("/tmp")))
