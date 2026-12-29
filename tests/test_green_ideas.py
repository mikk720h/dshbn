"""Shortest first, move to top, film only, short cartoons, a disc still loading, and which season a disc is."""

import json
import tempfile
import unittest
import urllib.parse
from dataclasses import replace
from pathlib import Path
from unittest import mock

from discrip import identify, pipeline, series
from discrip.jobqueue import EncodeQueue, Job
from discrip.robot import DRIVE_EMPTY_CLOSED, DRIVE_EMPTY_OPEN, DRIVE_INSERTED, DRIVE_LOADING, Drive
from tests import test_pipeline
from tests.helpers import make_config, make_disc, make_title
from tests.test_window_fit import HAVE_QT, WindowFitTests as _Window


class QueueOrderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.q = EncodeQueue(Path(tmp.name) / "q.json")
        self.jobs = [self.q.add(Job(n, n, "p", "n", label=n, expected_duration=d, status=s)) for n, d, s in (
            ("done", 5, "done"), ("film", 7000, "pending"), ("e1", 1500, "pending"), ("?", None, "pending"),
            ("e2", 1200, "pending"))]

    def turn(self, shortest=False):
        return [j.label for j in self.q.in_turn(shortest)]

    def test_shortest_first(self):
        self.assertEqual(self.turn(), ["film", "e1", "?", "e2"])
        self.assertEqual(self.turn(True), ["e2", "e1", "film", "?"])
        self.assertEqual(self.q.next_pending(True).label, "e2")

    def test_move_to_top(self):
        self.q.move_to_top([self.jobs[3].id, self.jobs[4].id])
        self.assertEqual(self.turn(), ["?", "e2", "film", "e1"])
        self.assertEqual(self.q.jobs[0].label, "done")
        self.assertEqual(self.turn(True), ["?", "e2", "e1", "film"])          # before the shorter ones too
        self.q.move_to_top([self.jobs[1].id])
        self.assertEqual(self.turn(True)[:2], ["film", "?"])                  # the last one you moved is first
        self.q.move_to_top([self.jobs[0].id])                                 # finished: nothing to do
        self.assertEqual([j.label for j in EncodeQueue(self.q.path).in_turn(True)][:2], ["film", "?"])


class ShortCartoonTests(unittest.TestCase):
    SC = make_config(Path(tempfile.gettempdir())).series

    def test_a_disc_of_cartoons(self):
        shorts = [make_title(i, 380 + 7 * i, size=1000 + i) for i in range(18)]
        disc = make_disc([make_title(30, sum(t.duration for t in shorts))] + shorts + [make_title(40, 45)], "TOM_D1")
        limit = series.short_episode_limit(disc, self.SC)
        self.assertTrue(300 < limit <= 380, limit)
        plans, _ = series.plan_episodes(disc, replace(self.SC, min_episode_seconds=limit), 1, 1)
        eps = series.included_episodes(plans)
        self.assertEqual([p.episode for p in eps], list(range(1, 19)))
        self.assertNotIn(30, [p.title.id for p in eps])                       # the play-all

    def test_other_discs_stay_as_they_are(self):
        extras = [make_title(10 + i, 400) for i in range(5)]
        self.assertEqual(series.short_episode_limit(make_disc([make_title(i, 2500 + i) for i in range(4)] + extras),
                                                    self.SC), 0)
        self.assertEqual(series.short_episode_limit(make_disc(extras[:2]), self.SC), 0)


SEASONS = {1: [24, 21, 22, 23, 21], 2: [44, 41, 47, 42, 45], 3: [50, 52, 58, 51, 53]}


def tmdb(url, data, headers, timeout):
    parts = urllib.parse.urlsplit(url).path.split("/")
    if "search" in parts:
        return json.dumps({"results": [{"id": 7, "name": "Show", "original_name": "Show"}]}).encode()
    if "season" in parts:
        return json.dumps({"episodes": [{"episode_number": i, "runtime": m}
                                        for i, m in enumerate(SEASONS[int(parts[-1])], 1)]}).encode()
    return json.dumps({"id": 7, "seasons": [{"season_number": n} for n in (0, 1, 2, 3)]}).encode()


class WhichSeasonTests(unittest.TestCase):
    def test_tmdb(self):
        self.assertEqual(series.guess_season("k", "Show", [47 * 60 + 9, 42 * 60, 45 * 60 - 20], None, tmdb), (2, 3, "TMDB"))
        self.assertIsNone(series.guess_season("k", "Show", [47 * 60], None, tmdb))              # one is too little
        self.assertIsNone(series.guess_season("k", "Show", [33 * 60, 35 * 60], None, tmdb))     # fits none
        with mock.patch.dict(SEASONS, {2: [22] * 5, 1: [22] * 5}):
            self.assertIsNone(series.guess_season("k", "Show", [22 * 60, 22 * 60], None, tmdb))  # all alike

    def test_thediscdb(self):
        lengths = {(1, 1): [1300], (1, 2): [1310], (2, 1): [1290], (2, 2): [1350]}
        self.assertEqual(series.guess_season("", "Show", [1290, 1350], lengths), (2, 1, "TheDiscDB"))


class LoadingDiscTests(unittest.TestCase):
    def wait(self, *states, first=DRIVE_LOADING):
        drives = [Drive(0, s, 0, "Drive", "", "D:") for s in states]
        with mock.patch.object(identify, "resolve_drive", side_effect=drives), \
                mock.patch.object(identify.time, "sleep"):
            return identify.wait_for_disc(None, "disc:0", Drive(0, first, 0, "Drive", "", "D:")).state

    def test_waits_until_it_is_there(self):
        self.assertEqual(self.wait(DRIVE_LOADING, DRIVE_INSERTED), DRIVE_INSERTED)
        self.assertEqual(self.wait(DRIVE_LOADING, DRIVE_INSERTED, first=DRIVE_EMPTY_CLOSED), DRIVE_INSERTED)
        self.assertEqual(self.wait(first=DRIVE_EMPTY_OPEN), DRIVE_EMPTY_OPEN)       # an open tray: nothing to wait for

    def test_gives_up(self):
        with mock.patch.object(identify, "SETTLE_WAIT", 0):
            self.assertEqual(self.wait(first=DRIVE_EMPTY_CLOSED), DRIVE_EMPTY_CLOSED)


class FilmOnlyTests(test_pipeline.Base):
    def test_film_only_asks_nothing_about_the_rest(self):
        with mock.patch.object(pipeline, "find_other_films") as other:
            res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(film_only=True),
                                    test_pipeline.ScriptedUI())
        other.assert_not_called()
        self.assertEqual(len(res.jobs), 1)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowTests(_Window):
    def test_buttons(self):
        win = self.open()
        win.worker.stop()
        win.worker.join(5)
        win.shortest_act.setChecked(True)
        self.assertTrue(win.cfg.behavior.shortest_first)
        self.assertIn("shortest_first = true", win.cfg.source.read_text())
        jobs = [win.queue.add(Job(n, n, "p", "n", label=n, expected_duration=d)) for n, d in (("a", 90), ("b", 50))]
        win.refresh_queue()
        self.assertIn("1 encode before it", win.queue_table.item(0, 0).toolTip())
        self.assertIn("Next in line", win.queue_table.item(1, 0).toolTip())
        win.move_to_top([jobs[0].id])
        self.assertIn("Next in line", win.queue_table.item(0, 0).toolTip())
        with mock.patch.object(win, "poll_drives"):
            win.on_drives([Drive(0, DRIVE_LOADING, 0, "Drive", "", "D:")])
        self.assertIn("loading", win.drive_status.text())
        self.assertTrue(win.film_only_btn.isCheckable())
        self.close(win)


for _cls, _base in ((WindowTests, _Window), (FilmOnlyTests, FilmOnlyTests.__mro__[1])):
    for _name in [n for n in dir(_base) if n.startswith("test_")]:
        setattr(_cls, _name, None)
del _cls, _base


if __name__ == "__main__":
    unittest.main()
