"""Reading a picture subtitle as text, each line with its own time, without Subtitle Edit."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip import subtranslate, vobsub
from tests.stubs.pgs import picture_sup

try:
    from PIL import Image, ImageDraw, ImageFont
    FONT = ImageFont.truetype("DejaVuSans.ttf", 46)
except (ImportError, OSError):
    FONT = None


def sup(lines):
    """A Blu-ray subtitle track: [(start, words)], each two seconds long."""
    out = b""
    for start, words in lines:
        im = Image.new("L", (1200, 160), 0)
        ImageDraw.Draw(im).multiline_text((20, 10), words, fill=255, font=FONT)
        px = im.point(lambda v: 1 if v > 128 else 0).tobytes()
        out += picture_sup(1200, 160, px, {1: 235}, start)
    return out


class TidyTests(unittest.TestCase):
    def test_the_letter_i(self):
        self.assertEqual(vobsub._tidy("l'm here, | know.\n\n lf  lam late"), "I'm here, I know.\nIf I am late")
        self.assertEqual(vobsub._tidy("Et lam", "dan"), "Et lam")

    def test_letters_it_takes_for_others(self):
        for read, right in (("...50 what?", "...so what?"), ("...50 dollars.", "...50 dollars."), ("Room 50.", "Room 50."),
                            ("hetween us, hefore", "between us, before"), ("Itisn't", "It isn't"), ("=No.", "-No."),
                            ("llludium", "Illudium"), ("WWhat? Wiil he?", "What? Will he?"), ("He's here.", "He's here.")):
            self.assertEqual(vobsub._tidy(read), right)

    def test_how_long_a_dvd_picture_stays(self):
        stop = bytes([0, 176, 0, 9, 2, 0xFF])                   # 176 * 1024 / 90000 s
        spu = bytes([0, 15, 0, 4]) + bytes([0, 0, 0, 9, 0xFF]) + stop
        self.assertAlmostEqual(vobsub.spu_seconds(spu), 2.0025, places=3)
        self.assertEqual(vobsub.spu_seconds(b""), 0.0)


class SpeakerTests(unittest.TestCase):
    def test_two_speakers_keep_a_line_each_and_short_words_are_right(self):
        asked = []

        def fetch(_url, body, *_):
            import json
            import urllib.parse
            lines = urllib.parse.parse_qs(body.decode())["q"][0].split("\n")
            asked.extend(lines)
            return json.dumps([[["\n".join("\u200bd:" + x for x in lines)]]]).encode()
        cues = [subtranslate.Cue("a", "b", t) for t in ("-Have you been\nusing it?\n-No.", "Are you\nkidding?", "-Hi.")]
        got = subtranslate.translate_cues(cues, "eng", "dan", fetch=fetch)
        self.assertEqual(asked, ["Have you been using it?", "No.", "Are you joking?", "-Hi."])
        self.assertEqual([c.text for c in got], ["- d:Have you been using it?\n- Nej.", "d:Are you joking?", "d:-Hi."])

    def test_a_sound_beside_talk_is_left_out(self):
        from discrip.opensubs import spoken
        self.assertEqual(spoken("-[QUACKS]\n-DAFFY: Hey, kid."), "Hey, kid.")
        self.assertEqual(spoken("[DAFFY GRUNTS\nAND SCREECHING]"), "")


@unittest.skipUnless(FONT and shutil.which("tesseract"), "needs Pillow and Tesseract")
class ReadTests(unittest.TestCase):
    LINES = [(10.0, "I'll be there."), (13.5, "It's all my fault,\nI should have told you."), (14.5, "Okay."), (90.0, "Who are you?")]

    def test_words_and_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "a.sup"
            f.write_bytes(sup(self.LINES))
            seen = []
            got = vobsub.track_lines(f, progress=lambda n, of: seen.append((n, of)))
        self.assertEqual([w for _, _, w in got], [w for _, w in self.LINES])
        self.assertEqual([(round(a, 1), round(b, 1)) for a, b, _ in got], [(10.0, 12.0), (13.5, 14.5), (14.5, 16.5), (90.0, 92.0)])
        self.assertEqual(seen, [(4, 4)])

    def test_a_tracks_language_is_read_without_subtitle_edit(self):
        from discrip import sublang
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "t3.sup"
            f.write_bytes(sup(self.LINES))
            (Path(tmp) / "t4.sup").write_bytes(b"PG broken")
            seen = []
            sublang._read(vobsub.find_tesseract(), [f, f.with_name("t4.sup")], Path(tmp), lambda n, of: seen.append((n, of)))
            self.assertIn("I should have told you.", (Path(tmp) / "t3.srt").read_text(encoding="utf-8"))
        self.assertEqual(seen, [(0, 2), (1, 2), (2, 2)])

    def test_subtitle_edit_isnt_started(self):
        def extract(cmd, **_):
            Path(cmd[-1].split(":", 1)[1]).write_bytes(sup(self.LINES))
            return mock.Mock(returncode=0)
        real = vobsub.proc.capture
        edit = mock.Mock()
        tool = mock.Mock(cmd=lambda *a: ["mkvextract", *map(str, a)])
        track = subtranslate.Track(1, 2, "eng", "HDMV PGS")
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch("discrip.tracknames.mkvtoolnix_tool", return_value=tool), \
                mock.patch("discrip.proc.capture", lambda cmd, **k: extract(cmd) if cmd[0] == "mkvextract" else real(cmd, **k)):
            out = subtranslate.to_srt(None, edit, Path("film.mkv"), track, Path(tmp))
            cues = subtranslate.parse_srt(out.read_text(encoding="utf-8"))
        self.assertEqual((cues[1].start, cues[1].text), ("00:00:13,500", self.LINES[1][1]))
        edit.cmd.assert_not_called()


if __name__ == "__main__":
    unittest.main()
