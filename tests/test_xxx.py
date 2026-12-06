"""The XXX warning joined onto the start of a film."""

import unittest
from pathlib import Path

from discrip import series, xxx

SCAN = "  + duration: 01:28:09\n  + size: 1920x1080, pixel aspect: 359/360, display aspect: 1.77, 25.000 fps\n"
TRACKS = [
    {"id": 0, "type": "video", "codec": "AVC/H.264/MPEG-4p10", "properties": {"language": "und"}},
    {"id": 1, "type": "audio", "codec": "AAC",
     "properties": {"language": "dan", "audio_channels": 2, "audio_sampling_frequency": 48000}},
    {"id": 2, "type": "audio", "codec": "AC-3", "properties": {"language": "eng", "audio_channels": 6}},
    {"id": 3, "type": "subtitles", "codec": "VobSub", "properties": {"language": "dan"}},
]


class XxxTests(unittest.TestCase):
    def test_name_gets_xxx_after_it_and_becomes_mkv(self):
        p = Path("Movies/I Tyrens tegn (1974)/I Tyrens tegn (1974).mp4")
        self.assertEqual(xxx.xxx_path(p).name, "I Tyrens tegn (1974) - XXX.mkv")
        self.assertEqual(xxx.xxx_path(xxx.xxx_path(p)).name, "I Tyrens tegn (1974) - XXX.mkv")

    def test_picture_from_handbrake_scan(self):
        pic = xxx.parse_picture(SCAN)
        self.assertEqual((pic.width, pic.height, pic.par, pic.fps), (1920, 1080, "359:360", "25.000"))
        self.assertIsNone(xxx.parse_picture("nothing"))

    def test_warning_is_made_like_the_film(self):
        audio = xxx.first_audio(TRACKS)
        self.assertEqual(audio["encoder"], "av_aac")
        args = xxx.warning_args(xxx.parse_picture(SCAN), audio)
        for pair in (["--width", "1920"], ["--pixel-aspect", "359:360"], ["--rate", "25.000"],
                     ["--mixdown", "stereo"], ["--arate", "48"], ["-f", "av_mkv"]):
            i = args.index(pair[0])
            self.assertEqual(args[i:i + 2], pair)

    def test_warning_stops_at_its_length(self):
        args = xxx.warning_args(xxx.parse_picture(SCAN), None, 20)
        self.assertEqual(args[:2], ["--stop-at", "seconds:20"])
        self.assertNotIn("--stop-at", xxx.warning_args(xxx.parse_picture(SCAN), None))

    def test_warning_length_setting(self):
        from types import SimpleNamespace as NS
        for setting, length in ((20, 20), (0, 0), (3, 5), (-1, 0), (120, 120)):
            self.assertEqual(xxx.warning_seconds(NS(behavior=NS(xxx_warning_seconds=setting))), length)

    def test_colour_shift_is_undone_in_advance(self):
        from discrip.countdown import unshift

        def shift(r, g, b):                       # written as BT.601, read as BT.709
            y = 0.299 * r + 0.587 * g + 0.114 * b
            u, v = (b - y) / 1.772, (r - y) / 1.402
            r2, b2 = y + 1.5748 * v, y + 1.8556 * u
            return r2, (y - 0.2126 * r2 - 0.0722 * b2) / 0.7152, b2
        red = (0.9, 0.12, 0.13)
        for got, want in zip(shift(*shift(*unshift(*red, 2))), red):
            self.assertAlmostEqual(got, want, places=6)

    def test_countdown_frame_counts_down(self):
        from PySide6.QtGui import QGuiApplication, QImage
        from PySide6.QtCore import Qt
        from discrip import countdown
        app = QGuiApplication.instance() or QGuiApplication([])     # noqa: F841
        card = QImage(640, 360, QImage.Format_RGB32)
        card.fill(Qt.black)
        first, last = countdown.draw_frame(card, 0.6, 20), countdown.draw_frame(card, 19.95, 20)
        self.assertEqual(first.size(), card.size())
        self.assertNotEqual(first, last)                            # the ring burns, the number changes

    def test_dts_first_track_makes_a_silent_warning(self):
        tracks = [TRACKS[0], {"id": 1, "type": "audio", "codec": "DTS", "properties": {}}]
        self.assertIsNone(xxx.first_audio(tracks))
        self.assertIn("none", xxx.warning_args(xxx.parse_picture(SCAN), None))

    def test_join_appends_picture_and_sound_and_moves_the_rest(self):
        audio = xxx.first_audio(TRACKS)
        args = xxx.join_args(Path("out.mkv"), "Film (1974) - XXX", Path("w.mkv"), Path("f.mp4"), TRACKS, audio,
                             6037)
        self.assertEqual(args[args.index("--title") + 1], "Film (1974) - XXX")
        self.assertIn("1:dan", args)                               # the warning's sound is called Danish
        plus = args.index("+")
        self.assertEqual(args[plus + 1:plus + 6], ["-S", "-B", "-M", "-a", "1"])
        self.assertEqual(args.count("f.mp4"), 2)
        self.assertIn("2:6037", args)                              # the English track starts after the warning
        self.assertIn("3:6037", args)                              # so do the subtitles

    def test_tmdb_adult_mark_is_remembered(self):
        def fetch(url, *a):
            return '{"id": 24942, "original_language": "da", "original_title": "I Tyrens tegn", "adult": true}'
        series.tmdb_info("key", "movie", "", tmdb_id=24942, fetch=fetch)
        self.assertTrue(series.is_adult(24942))
        self.assertFalse(series.is_adult(348))
        self.assertFalse(series.is_adult(None))


if __name__ == "__main__":
    unittest.main()
