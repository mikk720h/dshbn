"""Several programs on one hard drive: whole files are read as little as possible (Lost season 6, 31 Dec: an encode
waited 7 to 18 minutes for a look at the subtitles, while the rip was being cut on the same drive)."""

import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from discrip import diskturn, epcheck, hearing, mkvsubs, subcheck, vobsub, warnline
from discrip.tools import Tool
from tests.stubs.pgs import make_sup

REAL = shutil.which("mkvmerge") and shutil.which("mkvextract") and shutil.which("ffmpeg")


class TurnTests(unittest.TestCase):
    def test_a_check_lets_the_cut_go_first(self):
        seen = []
        with diskturn.first():
            t = threading.Thread(target=lambda: (diskturn.wait(), seen.append(1)))
            t.start()
            time.sleep(0.2)
            self.assertEqual(seen, [])
        t.join(5)
        self.assertEqual(seen, [1])

    def test_it_never_waits_for_ever(self):
        with diskturn.first():
            diskturn.wait(0.05)


@unittest.skipUnless(REAL, "needs MKVToolNix and ffmpeg")
class RealFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.dir, True)
        cls.tool = Tool("mkvmerge", (shutil.which("mkvmerge"),))
        d = cls.dir
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=12:d=2400", "-c:v", "mpeg2video",
                        "-g", "12", str(d / "v.mkv")], check=True)
        (d / "a.sup").write_bytes(make_sup(500))
        (d / "b.sup").write_bytes(make_sup(300, start=11.0, fades=1))
        (d / "c.sup").write_bytes(make_sup(200, start=300.0))
        for name, cues in (("done", "iframes"), ("rip", "none")):      # MakeMKV lists only the picture in its index
            args = [x for f, lang in (("a", "eng"), ("b", "eng"), ("c", "dan"))
                    for x in ("--cues", "0:" + ("all" if cues != "none" else "none"), "--language", f"0:{lang}", str(d / f"{f}.sup"))]
            subprocess.run([*cls.tool.argv, "-q", "-o", str(d / f"{name}.mkv"), str(d / "v.mkv"), *args], check=True)
        cls.done, cls.rip = d / "done.mkv", d / "rip.mkv"
        cls.numbers = [t["properties"]["number"] for t in subcheck.subtitle_tracks(cls.tool, cls.done)]

    def starts(self, sup):
        return [round(e.start, 2) for e in subcheck.parse_sup(sup)]

    def test_all_tracks_at_once_by_the_index(self):
        got = mkvsubs.pgs_tracks(self.done, self.numbers)
        for n, f in zip(self.numbers, "abc"):
            self.assertEqual(self.starts(got[n]), self.starts((self.dir / f"{f}.sup").read_bytes()))
        early = mkvsubs.pgs_tracks(self.done, self.numbers, 180)
        self.assertEqual(self.starts(early[self.numbers[0]]), [s for s in self.starts(got[self.numbers[0]]) if s < 180])
        self.assertEqual(early[self.numbers[2]], b"")
        self.assertIsNone(mkvsubs.pgs_tracks(self.rip, self.numbers))

    def test_a_stretch_of_a_rip(self):
        real, read = open, [0]

        def counting(*a, **kw):
            f = real(*a, **kw)
            whole = f.read
            wrapped = mock.MagicMock(wraps=f)
            wrapped.__enter__.return_value = wrapped
            wrapped.read = lambda n: (lambda b: (read.__setitem__(0, read[0] + len(b)), b)[1])(whole(n))
            self.addCleanup(f.close)
            return wrapped
        with mock.patch.object(mkvsubs, "open", counting, create=True):
            got = mkvsubs.pgs_part(self.rip, self.numbers, 800, 1520)
        for n, f in zip(self.numbers, "abc"):
            want = [s for s in self.starts((self.dir / f"{f}.sup").read_bytes()) if 800 <= s < 1520]
            self.assertEqual([s for s in self.starts(got[n]) if s < 1519], [s for s in want if s < 1519])
        self.assertLess(read[0], self.rip.stat().st_size * 0.4)      # 12 of its 40 minutes

    def test_the_checks_after_an_encode_never_read_the_whole_file(self):
        with mock.patch.object(subcheck.proc, "capture", side_effect=self.no_extract(subcheck.proc.capture)), \
                mock.patch.object(warnline, "first_lines", lambda f, *a: ["Hello"] if f.stat().st_size else []), \
                mock.patch.object(vobsub, "find_tesseract", return_value=Path("t")):
            self.assertEqual(subcheck.line_counts(self.tool, self.done), {1: 500, 2: 300, 3: 200})
            self.assertEqual(warnline.drop_warnings(self.tool, self.done), 0)
        self.assertEqual(subcheck.line_counts(self.tool, self.rip), {1: 500, 2: 300, 3: 200})        # as before

    def test_dvd_subtitles_are_counted_by_the_index(self):
        """Lost S06E14: 11 minutes of reading to count them, and the next files waited for it."""
        from discrip import playlist
        dvd = self.dir / "dvd.mkv"                       # written by ffmpeg's own library, as HandBrake does
        subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(self.done), "-map", "0", "-c:v", "copy", "-c:s", "dvdsub",
                        str(dvd)], check=True)
        with mock.patch.object(mkvsubs, "times", return_value=None):
            slow = playlist.count_subtitles(self.tool, dvd)
        playlist._COUNTED.clear()
        with mock.patch.object(subcheck.proc, "capture", side_effect=self.no_extract(subcheck.proc.capture)):
            fast = playlist.count_subtitles(self.tool, dvd)
            self.assertEqual(subcheck.vobsub_counts(self.tool, dvd), {t.number: t.lines for t in fast})
        self.assertEqual([(t.id, t.lang, t.codec, t.number) for t in fast],
                         [(t.id, t.lang, t.codec, t.number) for t in slow])
        for a, b in zip(fast, slow):
            self.assertAlmostEqual(a.sample, b.sample, places=2)
            self.assertIn(b.lines - a.lines, (0, 1))     # mkvextract adds the moment the last one goes away
        self.assertGreater(min(t.lines for t in fast), 100)
        self.assertIsNone(mkvsubs.times(self.rip, self.numbers))         # a rip is read as before

    def no_extract(self, real):
        def run(cmd, *a, **kw):
            self.assertNotIn("mkvextract", str(cmd[0]))
            self.assertNotIn("--split", cmd)
            return real(cmd, *a, **kw)
        return run

    def test_one_look_per_disc(self):
        looked = []

        def words(track, lang, tess):
            looked.append(track.name)
            self.assertGreater(track.stat().st_size, 0)
            return ["[door slams]"] * 20 if track.name == "s1.sup" else ["Hello."] * 20
        hearing._by_disc.clear()
        with mock.patch.object(hearing, "_texts", words), mock.patch.object(vobsub, "find_tesseract", return_value=Path("t")), \
                mock.patch.object(hearing.tracknames, "name_hearing"), \
                mock.patch.object(warnline.proc, "capture", side_effect=self.no_extract(warnline.proc.capture)):
            for _ in range(2):
                self.assertEqual(hearing.look(self.tool, self.rip, None, ["dan", "eng"], "disc A"), ([2, 1, 3], [1]))
            self.assertEqual(sorted(looked), ["s1.sup", "s2.sup"])
            hearing.look(self.tool, self.rip, None, ["dan", "eng"], "disc B")
            self.assertEqual(len(looked), 4)

    def test_the_episode_check_reads_a_rip_once_for_both_languages(self):
        runs = []
        from discrip import proc
        capture = proc.capture

        def run(cmd, *a, **kw):
            runs.extend(["extract"] if "mkvextract" in str(cmd[0]) else [])
            return capture(cmd, *a, **kw)
        with mock.patch.object(proc, "capture", run), mock.patch.object(vobsub, "sup_pictures", lambda b: self.starts(b)), \
                mock.patch.object(vobsub, "read_text", lambda pics, lang: f"{lang} {len(pics)}"):
            self.assertEqual(epcheck.subtitle_text(self.tool, self.rip), "dan 200")
            self.assertEqual(epcheck.subtitle_text(self.tool, self.rip, only="eng"), "eng 500")
            self.assertEqual(runs, ["extract"])
            self.assertEqual(epcheck.subtitle_text(self.tool, self.done, only="eng"), "eng 500")
            self.assertEqual(runs, ["extract"])


if __name__ == "__main__":
    unittest.main()
