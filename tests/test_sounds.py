import sys
import unittest
import wave
from pathlib import Path
from unittest import mock

from discrip import sounds
from tests.helpers import make_config


class DoneSoundTests(unittest.TestCase):
    def test_which_sound_is_played(self):
        cfg = make_config(Path("/tmp"))
        self.assertEqual(sounds.done_sound(cfg), sounds.default_sound())
        cfg.behavior.done_sound = str(Path("/tmp") / "no-such-file.wav")      # your own file is gone
        self.assertEqual(sounds.done_sound(cfg), sounds.default_sound())
        cfg.behavior.done_sound = "Windows"
        self.assertIsNone(sounds.done_sound(cfg))

    def test_the_default_can_be_played(self):
        with wave.open(str(sounds.default_sound())) as w:       # winsound only plays plain PCM .wav files
            self.assertEqual((w.getcomptype(), w.getsampwidth()), ("NONE", 2))
            self.assertLess(w.getnframes() / w.getframerate(), 5)


@unittest.skipUnless(sys.platform == "win32", "Windows sounds")
class SoundTests(unittest.TestCase):
    def test_done_failed_and_off(self):
        import winsound
        cfg = make_config(Path("/tmp"))
        cfg.behavior.done_sound = "windows"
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
        with mock.patch("winsound.PlaySound", side_effect=RuntimeError("no audio device")):
            sounds.disc_done(make_config(Path("/tmp")))
