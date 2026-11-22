import json
import tempfile
import unittest
from pathlib import Path

from discrip import subcheck
from tests.helpers import stub_tool
from tests.stubs.pgs import make_sup


class PgsTests(unittest.TestCase):
    def test_lines_and_fades(self):
        events = subcheck.parse_sup(make_sup(5, fades=2))
        self.assertEqual(len(events), 5)                       # palette-only fades are not new lines
        self.assertEqual([round(e.start, 2) for e in events[:2]], [10.0, 14.0])
        self.assertTrue(all(abs(e.duration - 2.0) < 0.01 for e in events))

    def test_picture(self):
        e = subcheck.parse_sup(make_sup(1, width=40, height=6))[0].render()
        self.assertEqual((e.width, e.height), (40, 6))
        self.assertEqual(e.rgba[:4], bytes((255, 255, 255, 255)))   # white, from Y=235 Cr=Cb=128
        self.assertTrue(subcheck.png_bytes(e.width, e.height, e.rgba).startswith(b"\x89PNG\r\n\x1a\n"))

    def test_rle(self):
        # 2 pixels color 5, 3 transparent, end of line; then a full line of color 7
        data = bytes((5, 5, 0, 3, 0, 0, 0, 0x80 | 5, 7, 0, 0))
        self.assertEqual(subcheck.decode_rle(data, 5, 2), [5, 5, 0, 0, 0, 7, 7, 7, 7, 7])

    def test_check_file_and_page(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "ep.mkv"
            f.write_bytes(b"\x1a\x45\xdf\xa3")
            Path(str(f) + ".tracks.json").write_text(json.dumps({"duration": 1400, "tracks": [
                {"type": "video", "lang": "und"}, {"type": "audio", "lang": "eng"},
                {"type": "subtitles", "lang": "eng", "codec": "PGS", "lines": 22},
                {"type": "subtitles", "lang": "eng", "codec": "PGS", "lines": 404},
                {"type": "subtitles", "lang": "eng", "codec": "PGS", "lines": 510}]}))
            mkvmerge = stub_tool("mkvmerge", "fake_mkvmerge.py")
            reports = subcheck.check_file(mkvmerge, f)
            self.assertEqual([(r.number, r.lines) for r in reports], [(1, 22), (2, 404), (3, 510)])
            self.assertEqual(subcheck.line_counts(mkvmerge, f), {1: 22, 2: 404, 3: 510})
            page = subcheck.write_page(f, reports, Path(d) / "out")
            text = page.read_text(encoding="utf-8")
            self.assertIn("<b>510</b> lines", text)
            self.assertIn("data:image/png;base64,", text)
            self.assertIsNone(subcheck.line_counts(None, f))     # no MKVToolNix: no counts, no crash

    def test_keep_only_some_subtitles(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "ep.mkv"
            f.write_bytes(b"\x1a\x45\xdf\xa3")
            Path(str(f) + ".tracks.json").write_text(json.dumps({"duration": 1400, "tracks": [
                {"type": "video", "lang": "und"}, {"type": "audio", "lang": "eng"},
                *[{"type": "subtitles", "lang": "eng", "codec": "PGS", "lines": n} for n in (22, 404, 378, 510)]]}))
            mkvmerge = stub_tool("mkvmerge", "fake_mkvmerge.py")
            subcheck.keep_subtitles(mkvmerge, f, [4])
            left = json.loads(Path(str(f) + ".tracks.json").read_text())["tracks"]
            self.assertEqual([t.get("lines") for t in left if t["type"] == "subtitles"], [510])
            self.assertEqual([t["type"] for t in left], ["video", "audio", "subtitles"])   # video/audio stay
            self.assertFalse(list(Path(d).glob("*subs-tmp*")))                            # no leftovers
            with self.assertRaises(subcheck.SubCheckError):
                subcheck.keep_subtitles(mkvmerge, f, [3])                                  # only 1 left now
            with self.assertRaises(subcheck.SubCheckError):
                subcheck.keep_subtitles(None, f, [1])                                      # no MKVToolNix
