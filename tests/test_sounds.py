import math
import struct
import sys
import tempfile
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


def wav(path, kind, bits, data, channels=1, rate=8000, extra=b""):
    width = bits // 8
    fmt = struct.pack("<HHIIHH", kind, channels, rate, rate * width * channels, width * channels, bits) + extra
    body = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"LIST" + struct.pack("<I", 3) + b"abc\0" \
        + b"data" + struct.pack("<I", len(data)) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    return path


class VolumeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def loud(self, path):
        channels, rate, samples = sounds.samples16(path)
        return sounds.loudness(samples, channels * rate)

    def test_louder_and_quieter_than_the_file(self):
        mine = sounds.default_sound()
        before = mine.read_bytes()
        levels = []
        for volume in (10, 50, 75, 100):
            out = sounds.louder_file(mine, volume, self.dir)
            self.assertNotEqual(out, mine)
            with wave.open(str(out)) as w, wave.open(str(mine)) as m:      # as long, and winsound can play it
                self.assertEqual(w.getparams()[:4], m.getparams()[:4])
            levels.append(self.loud(out))
        self.assertEqual(levels, sorted(levels))
        now = self.loud(mine)
        self.assertLess(levels[0], now / 3)
        self.assertGreater(levels[2], now * 3)                             # 10 dB: heard as twice as loud
        self.assertGreater(levels[3], now * 4.5)
        self.assertEqual(mine.read_bytes(), before)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["done-sound.wav"])

    def test_the_kinds_of_wav_sound_programs_save(self):
        tone = [math.sin(n / 3) * 0.1 for n in range(8000)]
        files = {
            "8": wav(self.dir / "8.wav", 1, 8, bytes(round(x * 127) + 128 for x in tone)),
            "16": wav(self.dir / "16.wav", 1, 16, struct.pack("<8000h", *(int(x * 32767) for x in tone))),
            "24": wav(self.dir / "24.wav", 1, 24, b"".join(int(x * 8388607).to_bytes(3, "little", signed=True) for x in tone)),
            "32": wav(self.dir / "32.wav", 1, 32, struct.pack("<8000i", *(int(x * 2147483647) for x in tone))),
            "float": wav(self.dir / "f.wav", 3, 32, struct.pack("<8000f", *tone)),
            "extensible": wav(self.dir / "e.wav", 0xFFFE, 32, struct.pack("<8000f", *tone),
                              extra=struct.pack("<HHI", 22, 32, 0) + struct.pack("<H", 3) + bytes(14)),
        }
        for name, path in files.items():
            with self.subTest(name):
                self.assertAlmostEqual(self.loud(path), 0.0707, delta=0.004)
                self.assertAlmostEqual(self.loud(sounds.louder_file(path, 50, self.dir)), 0.126, delta=0.005)

    def test_a_file_that_cant_be_read_is_played_as_it_is(self):
        for n, data in enumerate((b"", b"RIFF", b"RIFF1234WAVEfmt ", b"ID3 an mp3")):
            bad = self.dir / f"bad{n}.wav"
            bad.write_bytes(data)
            with self.assertLogs("discrip", "WARNING"):
                self.assertEqual(sounds.louder_file(bad, 80, self.dir), bad)
        silent = wav(self.dir / "silent.wav", 1, 16, bytes(1000))
        self.assertEqual(self.loud(sounds.louder_file(silent, 100, self.dir)), 0)

    def test_what_is_played(self):
        fake = mock.Mock(SND_FILENAME=1, SND_ASYNC=2)
        cfg = make_config(self.dir)
        with mock.patch.dict(sys.modules, winsound=fake):
            sounds.play_done(cfg)
            self.assertEqual(fake.PlaySound.call_args_list,
                             [mock.call(None, 0), mock.call(str(cfg.state_dir / "done-sound.wav"), 3)])
            fake.reset_mock()
            cfg.behavior.done_volume = 0                                   # 0 = nothing is heard
            sounds.play_done(cfg)
            fake.PlaySound.assert_not_called()
            fake.MessageBeep.assert_not_called()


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
            self.assertEqual(play.call_args.args[0], str(wav))               # can't be made louder: as it is
            self.assertEqual([c.args[0] for c in beep.call_args_list], [winsound.MB_ICONHAND])

    def test_a_broken_sound_never_stops_a_rip(self):
        with mock.patch("winsound.PlaySound", side_effect=RuntimeError("no audio device")):
            sounds.disc_done(make_config(Path("/tmp")))
