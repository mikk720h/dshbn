"""The "This film contains..." line at the start of a subtitle track is taken out of the finished file."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip import subcheck, warnline
from discrip.tools import Tool
from tests.stubs.pgs import make_sup

SRT = ("1\n00:00:05,000 --> 00:00:07,000\nThis film contains\nflashing lights\n\n"
       "2\n00:00:20,000 --> 00:00:22,000\n<i>Good morning</i>\n\n3\n00:00:30,000 --> 00:00:32,000\n12\n")


class WarningTextTests(unittest.TestCase):
    def test_warnings(self):
        for text in ("THIS FILM CONTAINS SCENES OF\nVIOLENCE", "This fiIm contains strong language.",
                     "Warning: this motion picture contains flashing lights", "Denne film indeholder vold",
                     "Filmen kan indeholde stødende sprog", "Denne filmen inneholder sterke scener",
                     "Denna film innehåller våld"):
            self.assertTrue(warnline.is_warning(text), text)

    def test_talk_is_not_a_warning(self):
        for text in ("This film contains my father.", "He said the film was violent.", "Good morning", "",
                     "I was at the cinema last night with Anna, and this film contains violence"):
            self.assertFalse(warnline.is_warning(text), text)

    def test_a_warning_over_two_lines(self):
        self.assertEqual(warnline.warning_lines(["This film contains", "violence and nudity", "Hello"]), {0, 1})
        self.assertEqual(warnline.warning_lines(["Subtitles by X", "This film contains violence", "Hello"]), {1})
        self.assertEqual(warnline.warning_lines(["This film contains", "Hello"]), set())


class TakeOutTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_srt(self):
        f = self.dir / "a.srt"
        f.write_text(SRT, encoding="utf-8")
        lines = warnline.first_lines(f, "eng", None)
        self.assertEqual(lines[:2], ["This film contains flashing lights", "Good morning"])
        self.assertEqual(warnline.without_lines(f, warnline.warning_lines(lines)), f)
        left = f.read_text(encoding="utf-8")
        self.assertNotIn("film", left)
        self.assertIn("<i>Good morning</i>", left)
        self.assertIn("00:00:30,000", left)

    def test_bluray_pictures(self):
        f = self.dir / "a.sup"
        f.write_bytes(make_sup(4, fades=1))                # the first line fades too: its fade goes with it
        self.assertEqual(warnline.without_lines(f, {0}), f)
        events = subcheck.parse_sup(f.read_bytes())
        self.assertEqual([round(e.start) for e in events], [14, 18, 22])
        self.assertTrue(all(e.render().rgba for e in events))

    def test_dvd_pictures(self):
        idx = self.dir / "a.idx"
        idx.write_text("palette: 000000\ntimestamp: 00:00:05:000, filepos: 000000000\n"
                       "timestamp: 00:00:20:000, filepos: 000000800\n", encoding="utf-8")
        self.assertEqual(warnline.without_lines(self.dir / "a.sub", {0}), idx)
        self.assertEqual(idx.read_text(encoding="utf-8").count("timestamp:"), 1)
        self.assertIn("00:00:20:000", idx.read_text(encoding="utf-8"))

    def test_a_track_of_only_the_warning_is_left_alone(self):
        f = self.dir / "a.sup"
        f.write_bytes(make_sup(1))
        self.assertIsNone(warnline.without_lines(f, {0}))


class FileTests(unittest.TestCase):
    def test_never_raises_and_only_mkv(self):
        self.assertEqual(warnline.drop_warnings(None, Path("a.mkv")), 0)
        self.assertEqual(warnline.drop_warnings(Tool("mkvmerge", ("mkvmerge",)), Path("a.mp4")), 0)
        with mock.patch.object(warnline, "_drop", side_effect=OSError("no")):
            self.assertEqual(warnline.drop_warnings(Tool("mkvmerge", ("mkvmerge",)), Path("a.mkv")), 0)

    @unittest.skipUnless(shutil.which("mkvmerge") and shutil.which("mkvextract"), "needs MKVToolNix")
    def test_a_real_file_keeps_everything_else(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        (d / "a.srt").write_text(SRT, encoding="utf-8")
        (d / "b.srt").write_text("1\n00:00:20,000 --> 00:00:22,000\nGodmorgen\n", encoding="utf-8")
        tool, film = Tool("mkvmerge", (shutil.which("mkvmerge"),)), d / "film.mkv"
        subprocess.run([*tool.argv, "-q", "-o", str(film), "--language", "0:eng", "--track-name", "0:Full",
                        "--default-track-flag", "0:no", "--forced-display-flag", "0:yes", str(d / "a.srt"),
                        "--language", "0:dan", str(d / "b.srt")], check=True)

        def look():
            return [(p["language"], p.get("track_name"), p["default_track"], p["forced_track"])
                    for p in (t["properties"] for t in subcheck.subtitle_tracks(tool, film))]
        before = look()
        self.assertEqual(warnline.drop_warnings(tool, film), 1)
        self.assertEqual(look(), before)
        subprocess.run([shutil.which("mkvextract"), "-q", str(film), "tracks", f"0:{d / 'out.srt'}"], check=True)
        self.assertNotIn("film contains", (d / "out.srt").read_text(encoding="utf-8"))
        self.assertIn("Good morning", (d / "out.srt").read_text(encoding="utf-8"))
        self.assertEqual(warnline.drop_warnings(tool, film), 0)          # nothing left to take out
        self.assertEqual([p.name for p in d.glob("*warning-tmp*")], [])


if __name__ == "__main__":
    unittest.main()
