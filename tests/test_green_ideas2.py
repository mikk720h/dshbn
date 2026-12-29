"""Ideas 25, 35, 38, 43, 44, 45 and 48 of "100 new ideas": read test, own chapters, track names, seasons, plots."""

import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from discrip import playlist, readtest, tracknames
from discrip.gui import seasonrows
from discrip.jobqueue import DONE, FAILED, HELD, PENDING, RUNNING, Job
from discrip.tools import Tool
from tests.test_green_ideas import _Window


class ReadTestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        folder = self.tmp / "VIDEO_TS"
        folder.mkdir()
        for name, mb in (("VIDEO_TS.VOB", 1), ("VTS_01_1.VOB", 60), ("VTS_01_2.VOB", 30)):
            with open(folder / name, "wb") as fh:
                fh.truncate(mb * 1024 * 1024)

    def test_places_are_spread_over_the_video(self):
        spots = readtest.places(readtest.video_files(self.tmp))
        self.assertEqual(len(spots), readtest.SPOTS)
        self.assertEqual({p.name for p, _, _ in spots}, {"VTS_01_1.VOB", "VTS_01_2.VOB"})
        self.assertTrue(all(o % 2048 == 0 for _, o, _ in spots))

    def test_clean_scratched_protected_and_hanging(self):
        self.assertTrue(readtest.run(self.tmp).ok)

        def scratched(path, offset):
            if path.name == "VTS_01_2.VOB":
                raise OSError("read error")
        t = readtest.run(self.tmp, read=scratched)
        self.assertTrue(t.told and t.bad and not t.ok)
        self.assertEqual(readtest.where(t.bad), "the end")

        def protected(path, offset):
            raise OSError("no key")
        self.assertTrue(readtest.run(self.tmp, read=protected).ok)
        with mock.patch.object(readtest, "SLOW", 0.2):
            t = readtest.run(self.tmp, read=lambda p, o: time.sleep(3), limit=0.5)
        self.assertFalse(t.ok)
        self.assertLess(t.seconds, 2)

    def test_the_question(self):
        from discrip import pipeline
        cfg, sc = NS(behavior=NS(read_test=True)), NS(source="disc:0", mount=self.tmp, label="LOST", stats={})
        ui = mock.Mock()
        ui.cancelled.return_value = False
        with mock.patch.object(readtest, "run", return_value=readtest.ReadTest(24, [0.1, 0.9])):
            ui.confirm.return_value = False
            self.assertFalse(pipeline._read_test(cfg, sc, ui))
            self.assertIn("the start and the end", ui.confirm.call_args[0][0])
            ui.confirm.return_value = True
            self.assertTrue(pipeline._read_test(cfg, sc, ui))
            cfg.behavior.read_test = False
            ui.confirm.return_value = False
            self.assertTrue(pipeline._read_test(cfg, sc, ui))


class ChapterTests(unittest.TestCase):
    def test_marks_count_from_the_piece(self):
        marks = [0, 300, 600, 1200, 1201, 1500, 2395]
        self.assertEqual(playlist.piece_chapters(marks, 0, 1200), [0.0, 300, 600])
        self.assertEqual(playlist.piece_chapters(marks, 1200, 2400), [0.0, 300])

    @unittest.skipUnless(shutil.which("mkvmerge") and shutil.which("mkvpropedit"), "needs MKVToolNix")
    def test_a_real_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "a.srt").write_text("".join(f"{i + 1}\n00:{i // 60:02d}:{i % 60:02d},000 --> 00:{i // 60:02d}:"
                                               f"{i % 60:02d},900\nline {i}\n\n" for i in range(1200)))
            (tmp / "c.txt").write_text("".join(f"CHAPTER{n:02d}=00:{m:02d}:00.000\nCHAPTER{n:02d}NAME=Chapter {n:02d}\n"
                                               for n, m in enumerate((0, 5, 10, 15), 1)))
            mk = Tool("mkvmerge", (shutil.which("mkvmerge"),))
            from discrip import proc
            proc.capture(mk.cmd("-o", tmp / "x.mkv", tmp / "a.srt", "--chapters", tmp / "c.txt"))
            parts = [playlist.TitlePart(1000 + i, {}, [], parent_id=0, index=i, start=s, end=e, clip=f"e{i}")
                     for i, (s, e) in enumerate(((0, 600.0), (600.0, None)))]
            out = playlist.split_title(mk, tmp / "x.mkv", parts)
            self.assertEqual([playlist.read_chapters(mk, f) for f in out.values()], [[0.0, 300.0], [0.0, 300.0]])


class TrackNameTests(unittest.TestCase):
    def test_signs(self):
        self.assertEqual(tracknames.signs_only({1: 400, 2: 30, 3: 0, 4: 380}), [2])
        self.assertEqual(tracknames.signs_only({1: 40, 2: 5}), [])            # nothing to hold it up against
        self.assertEqual(tracknames.signs_only(None), [])

    def test_danish(self):
        self.assertEqual(tracknames.danish_audio_name("dan"), "Dansk tale")
        self.assertEqual(tracknames.danish_audio_name("eng", True), "Engelsk kommentarspor")
        self.assertEqual(tracknames.danish_subtitle_name("dan"), "Danske undertekster")
        self.assertEqual(tracknames.danish_subtitle_name("eng", signs=True), "Engelske undertekster (kun skilte)")

    def test_the_edits(self):
        info = [{"type": "audio", "codec": "AAC", "properties": {"language": "dan", "audio_channels": 2}},
                {"type": "audio", "codec": "AAC", "properties": {"language": "eng", "audio_channels": 2,
                                                                 "track_name": "Commentary"}},
                {"type": "subtitles", "properties": {"language": "dan"}},
                {"type": "subtitles", "properties": {"language": "dan"}}]
        calls = []

        def capture(cmd):
            calls.append([str(c) for c in cmd])
            import json
            return NS(returncode=0, stdout=json.dumps({"tracks": info}), stderr="")
        mk = Tool("mkvmerge", ("mkvmerge",))
        with mock.patch.object(tracknames.proc, "capture", capture):
            self.assertEqual(tracknames.name_audio_tracks(mk, Path("x.mkv"), danish=True),
                             ["Dansk tale", "Engelsk kommentarspor"])
            self.assertIn("flag-commentary=1", sum(calls, []))
            calls.clear()
            self.assertEqual(tracknames.name_subtitles(mk, Path("x.mkv"), {1: 500, 2: 20}), [2])
            self.assertIn("name=Signs", sum(calls, []))
            self.assertIn("flag-forced=1", sum(calls, []))
            calls.clear()
            kept = {"audio": [NS(commentary=True), NS(commentary=True)], "subtitle": []}
            tracknames.mark_commentary(mk, Path("x.mkv"), kept)
            self.assertEqual(sum(calls, []).count("name=Commentary"), 1)      # the second has a name already
            calls.clear()
            tracknames.mark_commentary(mk, Path("x.mkv"), {"audio": [NS(commentary=True)], "subtitle": []})
            self.assertEqual(len(calls), 1)                                   # not the scan's tracks: only looked


def _ep(n, status=PENDING, show="Firefly", season=1):
    return Job(f"{show}{season}{n}.mkv", f"/tv/{show}/{season}-{n}.mkv", "p", "n", label=f"{show} S{season:02d}E{n:02d} T",
               kind="episode", status=status, expected_duration=2400)


class SeasonTests(_Window):
    def test_words(self):
        jobs = [_ep(1, DONE), _ep(2, DONE), _ep(3)]
        self.assertEqual(seasonrows.line(jobs), "Firefly season 1: 2 of 3 done")
        self.assertEqual(seasonrows.status_of(jobs), PENDING)
        self.assertEqual(seasonrows.status_of(jobs[:2]), DONE)
        self.assertEqual(seasonrows.status_of([_ep(1, DONE), _ep(2, HELD)]), HELD)
        self.assertEqual(seasonrows.status_of([_ep(1, FAILED), _ep(2, RUNNING)]), FAILED)
        self.assertIn("1 failed", seasonrows.line([_ep(1, DONE), _ep(2, FAILED)]))

    def _names(self, win):
        return [win.queue_table.item(r, 1).text() for r in range(win.queue_table.rowCount())
                if not win.queue_table.isRowHidden(r)]

    def test_the_queue(self):
        win = self.open()
        win.worker.stop()
        win.worker.join(5)
        jobs = [win.queue.add(j) for j in (_ep(1, DONE), _ep(2), Job("f", "f", "p", "n", label="Film"), _ep(3),
                                           _ep(1, show="Lost"), _ep(2, show="Lost"))]
        win.refresh_queue()
        self.assertEqual(self._names(win), ["▸ Firefly season 1: 1 of 3 done", "Film", "Lost S01E01 T", "Lost S01E02 T"])
        win.queue_table.selectRow(0)
        self.assertIsNone(win.selected_job())                       # Remove and Rename can't hit one episode unseen
        self.assertFalse(win.remove_job_btn.isEnabled())
        self.assertEqual([j.id for j in win.selected_jobs()], [jobs[i].id for i in (0, 1, 3)])
        win._move_jobs([jobs[0].id], 6)                             # the whole season is dragged
        self.assertEqual([j.label for j in win.queue.jobs][-3:], [jobs[i].label for i in (0, 1, 3)])
        win._season_clicked(3, 1)
        self.assertEqual(self._names(win)[3:], ["▾ Firefly S01E01 T", "Firefly S01E02 T", "Firefly S01E03 T"])
        win._season_opened = 0
        win._season_clicked(3, 1)
        self.assertEqual(self._names(win)[3:], ["▸ Firefly season 1: 1 of 3 done"])
        win.queue_search.setText("S01E02")
        self.assertEqual(self._names(win), ["Lost S01E02 T", "Firefly S01E02 T"])
        win.queue_search.setText("")
        win.queue_seasons_btn.setChecked(False)
        self.assertEqual(len(self._names(win)), 6)
        self.assertIn("season_on_one_line = false", win.cfg.source.read_text())
        self.close(win)

    def test_the_plot_on_the_poster(self):
        win = self.open()
        win.cfg.tmdb.api_key = "k"
        from PySide6.QtTest import QTest
        from discrip import series
        found = {"release_date": "1979-05-25", "overview": "A crew meets <something>."}
        with mock.patch.object(series, "tmdb_search", return_value=found) as search:
            win._poster_plot(win.rip_poster, "Alien", None, "movie")
            self.assertIn("pick the right one", win.rip_poster.toolTip())
            end = time.monotonic() + 5
            while "crew" not in win.rip_poster.toolTip() and time.monotonic() < end:
                QTest.qWait(50)
            self.assertIn("A crew meets &lt;something&gt;.", win.rip_poster.toolTip())
            self.assertIn("1979", win.rip_poster.toolTip())
            self.assertIn("pick the right one", win.rip_poster.toolTip())
            win._poster_plot(win.enc_poster, "Alien", None, "movie")
            self.assertEqual(search.call_count, 1)
            self.assertNotIn("pick the right one", win.enc_poster.toolTip())
        self.close(win)


for _name in [n for n in dir(_Window) if n.startswith("test_")]:
    setattr(SeasonTests, _name, None)
del _name, _Window


if __name__ == "__main__":
    unittest.main()
