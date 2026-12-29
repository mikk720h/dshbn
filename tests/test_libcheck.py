"""Duplicate films, odd episodes, which disc a file came from, a library that doesn't answer, undo Forget this disc."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from discrip import libcheck, library, pipeline
from discrip.jobqueue import EncodeQueue, Job
from discrip.series import Session, SessionStore


class LibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def _file(self, name, size=1000):
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "wb") as fh:
            fh.truncate(size)
        return p

    def test_twice(self):
        for f in ("Alien (1979) [imdbid-tt1] [tmdbid-348]/a.mkv", "Alien (1979)/a.mkv", "Alien 3 (1992) [tmdbid-8077]/a.mkv",
                  "Heat (1995)/a.mkv", "Heat (1986)/a.mkv", "Rip/a.mkv"):
            self._file(f)
        items = library.scan(self.dir)
        self.assertEqual(sorted(i.title for i in items if i.twins), ["Alien (1979)", "Alien (1979)"])
        self.assertEqual(next(i for i in items if i.twins).look_text(), "You have this film twice")

    def test_odd_one_out(self):
        for n in range(1, 9):
            self._file(f"Lost/Lost S01E{n:02d}.mkv", 100 if n == 5 else 1000)
            self._file(f"Mix/Mix S01E{n:02d}.mkv", 200 if n > 4 else 1000)       # half DVD, half Blu-ray
        self._file("Lost/Lost S01E09-E10.mkv", 2000)
        items = {i.name: i for i in library.scan(self.dir)}
        self.assertEqual([p.name for p in items["Lost"].small], ["Lost S01E05.mkv"])
        self.assertEqual(items["Lost"].look_text(), "S1 E05 is much smaller than the others")
        self.assertEqual(items["Mix"].small, [])

    def test_odd_length(self):
        jobs = [Job(str(n), str(n), "p", "n", label=f"Lost S01E{n:02d} T", kind="episode",
                    expected_duration=700 if n == 3 else 2520) for n in range(1, 6)]
        usual = libcheck.season_lengths(jobs)[("Lost", 1)]
        self.assertIn("11 min, the others about 42", libcheck.odd_length(jobs[2], usual))
        self.assertEqual(libcheck.odd_length(jobs[0], usual), "")
        self.assertEqual(libcheck.season_lengths(jobs[:3]), {})

    def test_which_disc(self):
        f = Path("Lost - S01E05 - T.mkv")
        self.assertIsNone(libcheck.which_disc(self.dir, f, (), "Lost"))
        store = SessionStore(self.dir)
        store.save(Session("Lost", 1, discs={"K": {"label": "LOST_S1_D2", "episodes": [5, 6], "when": "2026-12-01"}}))
        self.assertEqual(libcheck.which_disc(self.dir, f, (), "Lost"), ("LOST_S1_D2", "2026-12-01"))
        libcheck.remember_disc(self.dir, f, "LOST_D2B", "2026-12-29")
        self.assertEqual(libcheck.which_disc(self.dir, f), ("LOST_D2B", "2026-12-29"))
        self.assertEqual(libcheck.disc_label(self.dir, "K"), "LOST_S1_D2")

    def test_answers(self):
        self.assertTrue(libcheck.answers(self.dir / "not" / "made" / "yet"))
        self.assertTrue(libcheck.answers(None))
        with mock.patch("os.scandir", side_effect=PermissionError):
            self.assertFalse(libcheck.answers(self.dir))
        with mock.patch("os.scandir", side_effect=lambda p: time.sleep(2)):
            self.assertFalse(libcheck.answers(self.dir, 0.1))

    def test_the_question(self):
        ui = mock.Mock()
        with mock.patch.object(libcheck, "silent_folders", return_value=[Path("/z/tv")]):
            for answer, go_on in ((True, True), (False, False), (None, True)):
                ui.confirm.return_value = answer
                self.assertEqual(pipeline._library_answers(None, ui), go_on)
        with mock.patch.object(libcheck, "silent_folders", return_value=[]):
            ui.reset_mock()
            self.assertTrue(pipeline._library_answers(None, ui))
            ui.confirm.assert_not_called()

    def test_undo_forget(self):
        cfg = NS(state_dir=self.dir, cache_dir=self.dir)
        entry = {"label": "LOST_D1", "episodes": [1]}
        (self.dir / "known_discs.json").write_text(json.dumps({"label:LOST_D1": entry}))
        store = SessionStore(self.dir)
        disc = {"label": "LOST_D1", "episodes": [1, 2], "when": "x"}
        store.save(Session("Lost", 1, discs={"label:LOST_D1": disc}))
        queue = EncodeQueue(self.dir / "queue.json")
        job = queue.add(Job("a", "a", "p", "n", disc_key="label:LOST_D1", title_key="t1"))
        self.assertIsNone(pipeline.forgotten_disc(cfg))
        with mock.patch.object(pipeline.identify, "forget_scan", return_value=False):
            self.assertEqual(len(pipeline.forget_disc(cfg, queue, "label:LOST_D1")), 3)
        self.assertFalse(store.load("Lost-S01.json").has_disc("label:LOST_D1"))
        self.assertEqual(pipeline.undo_forget(cfg, queue), "LOST_D1")
        self.assertEqual(json.loads((self.dir / "known_discs.json").read_text()), {"label:LOST_D1": entry})
        self.assertEqual(store.load("Lost-S01.json").discs["label:LOST_D1"], disc)
        self.assertEqual((job.disc_key, job.title_key), ("label:LOST_D1", "t1"))
        self.assertEqual(pipeline.undo_forget(cfg, queue), "")


if __name__ == "__main__":
    unittest.main()
