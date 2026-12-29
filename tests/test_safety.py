"""Free space before ripping, the playback check, learned encode speed and the rip speed meter."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from discrip import jobqueue, pipeline, playcheck
from discrip.gui.newview import RipSpeed, fmt_speed

GB = 1024 ** 3


class SpaceTests(unittest.TestCase):
    def test_a_title_that_doesnt_fit_stops_before_ripping(self):
        title = SimpleNamespace(id=3, size_bytes=30 * GB)
        with self.assertRaises(pipeline.NoSpaceError) as cm:
            pipeline.check_space(Path("W:/rips"), title, free=12 * GB)
        self.assertIn("needs 30.0 GB", str(cm.exception))
        self.assertIn("12.0 GB free", str(cm.exception))
        self.assertIsInstance(cm.exception, OSError)          # Watch flags the disc and goes on
        pipeline.check_space(Path("W:/rips"), title, free=40 * GB)             # room enough
        pipeline.check_space(Path("W:/rips"), SimpleNamespace(id=1, size_bytes=0), free=1)   # size unknown

    def test_looks_up_the_free_space_of_a_folder_not_made_yet(self):
        with tempfile.TemporaryDirectory() as tmp:
            pipeline.check_space(Path(tmp) / "rips" / "disc", SimpleNamespace(id=1, size_bytes=1000))


class PlaybackTests(unittest.TestCase):
    def test_a_file_with_no_picture_in_the_middle(self):
        grab = lambda at: [] if 1000 < at < 2000 else [(1, 2, 3)]       # noqa: E731
        self.assertEqual(playcheck.check_plays(Path("x.mkv"), 2600, grab=grab), ["the middle"])
        self.assertEqual(playcheck.check_plays(Path("x.mkv"), 2600, grab=lambda at: [(1, 2, 3)]), [])
        self.assertIsNone(playcheck.check_plays(Path("x.mkv"), None, grab=grab))     # length unknown

    def test_points_stay_inside_the_file(self):
        pts = dict(playcheck.points(2565.6))
        self.assertEqual(pts["the start"], 30)
        self.assertAlmostEqual(pts["the end"], 2535.6)
        self.assertLess(dict(playcheck.points(100))["the end"], 100)


class DvdSubtitleTests(unittest.TestCase):
    def test_dvd_subtitles_are_not_called_empty(self):
        """Kyle XY: every DVD episode was flagged 'subtitle 1, 2 is empty' (bars red) because the
        VobSub tracks aren't read by the PGS check and counted as 0 lines."""
        from unittest import mock
        from discrip import subcheck
        reports = [subcheck.TrackReport(1, 2, "eng"), subcheck.TrackReport(2, 3, "dan"),     # VobSub: not read
                   subcheck.TrackReport(3, 4, "eng", read=True)]                            # an empty PGS track
        with mock.patch.object(subcheck, "check_file", return_value=reports):
            self.assertEqual(subcheck.line_counts(None, Path("x.mp4")), {3: 0})
            job = SimpleNamespace(flag="")
            jobqueue._check_subtitles_not_empty(job, subcheck.line_counts(None, Path("x.mp4")), Path("x.mp4"))
            self.assertEqual(job.flag, "subtitle 3 is empty in the finished file")
            reports.pop()
            job.flag = ""
            jobqueue._check_subtitles_not_empty(job, subcheck.line_counts(None, Path("x.mp4")), Path("x.mp4"))
            self.assertEqual(job.flag, "")                     # DVD subtitles only: nothing to flag


class EncodeSpeedTests(unittest.TestCase):
    def test_the_usual_speed_of_a_preset(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(jobqueue.learned_rate(Path(tmp), "My Preset"))
            for r in (0.30, 0.31, 0.90, 0.29):                  # one slow encode doesn't move it much
                jobqueue.record_speed(Path(tmp), "My Preset", r)
            self.assertEqual(jobqueue.learned_rate(Path(tmp), "My Preset"), 0.31)
            self.assertIsNone(jobqueue.learned_rate(Path(tmp), "Other"))
            for _ in range(20):
                jobqueue.record_speed(Path(tmp), "My Preset", 0.5)
            self.assertEqual(jobqueue.learned_rate(Path(tmp), "My Preset"), 0.5)     # only the last few


class RipSpeedTests(unittest.TestCase):
    def test_measures_the_file_makemkv_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = [0.0]
            meter = RipSpeed(tmp, clock=lambda: now[0])
            self.assertIsNone(meter.sample())                    # nothing being written
            f = Path(tmp) / "disc" / "title_t00.mkv"
            f.parent.mkdir()
            f.write_bytes(b"x" * 1000)
            meter.sample()
            now[0] = 4.0
            f.write_bytes(b"x" * 33_001_000)                     # 33 MB in 4 s
            self.assertAlmostEqual(meter.sample(), 8_250_000)
            self.assertEqual(fmt_speed(8_250_000), "8.2 MB/s")
            self.assertEqual(fmt_speed(25_000_000), "25 MB/s")
            self.assertEqual(fmt_speed(100), "stalled")
            self.assertEqual(fmt_speed(None), "")

    def test_measures_makemkvs_progress_when_it_is_known(self):
        """Windows may report a file being written at its old size: MakeMKV's progress is used instead."""
        with tempfile.TemporaryDirectory() as tmp:
            now, done = [0.0], [(0, 100_000_000)]
            meter = RipSpeed(tmp, clock=lambda: now[0], progress=lambda: done[0])
            meter.sample()
            now[0], done[0] = 5.0, (0, 141_000_000)                 # 41 MB in 5 s, no file growth at all
            self.assertAlmostEqual(meter.sample(), 8_200_000)
            now[0], done[0] = 6.0, (1, 1_000_000)                    # the next title: counting starts again
            self.assertIsNone(meter.sample())


if __name__ == "__main__":
    unittest.main()
