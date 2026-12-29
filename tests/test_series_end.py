"""Start a series ends by itself when every episode of the show is in the library."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import seasonhelp, series
from tests import test_newdisc


def tmdb(*seasons):
    data = {"seasons": [{"season_number": n, "episode_count": c, "air_date": d} for n, c, d in seasons]}
    return lambda *a, **k: json.dumps(data)


class ShowCompleteTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.store = series.SessionStore(Path(d.name))
        self.cfg = SimpleNamespace(tmdb=SimpleNamespace(api_key="k"))
        self.session = self.store.start("The Tudors", 2)
        self.session.tmdb_id = 2942
        self.store.save(self.session)
        self.library = {1: {1, 2, 3}, 2: {1, 2}}
        p = mock.patch.object(series, "library_episodes", lambda cfg, show, season, *a: set(self.library.get(season, ())))
        p.start()
        self.addCleanup(p.stop)

    def ask(self, *seasons):
        return seasonhelp.show_complete(self.cfg, self.store, self.session, tmdb(*seasons))

    S1, S2 = (1, 3, "2007-04-01"), (2, 2, "2008-03-30")

    def test_every_season_is_in(self):
        self.assertIs(self.ask((0, 9, "2007-01-01"), self.S1, self.S2), True)      # specials don't count
        self.assertIs(self.ask(self.S1, self.S2, (3, 8, None), (4, 8, "2999-01-01")), True)      # not out yet

    def test_something_is_missing(self):
        self.assertIs(self.ask(self.S1, self.S2, (3, 8, "2009-04-05")), False)
        self.library[1] = {1, 3}
        self.assertIs(self.ask(self.S1, self.S2), False)

    def test_the_discs_say_how_many_there_are(self):
        self.session.episode_titles = {"1": "A", "2": "B", "3": "C"}
        self.store.save(self.session)
        self.assertIs(self.ask(self.S1, self.S2), False)

    def test_a_season_moved_away_counts_by_its_discs(self):
        del self.library[1]
        self.assertIs(self.ask(self.S1, self.S2), False)
        one = self.store.start("The Tudors", 1)
        one.discs = {"a": {"episodes": [1, 2]}, "b": {"episodes": [3]}}
        self.store.save(one)
        self.assertIs(self.ask(self.S1, self.S2), True)

    def test_it_cannot_be_told(self):
        def down(*a, **k):
            raise OSError("offline")
        self.assertIsNone(seasonhelp.show_complete(self.cfg, self.store, self.session, down))
        self.assertIsNone(self.ask())
        self.session.tmdb_id = None
        self.assertIsNone(self.ask(self.S1))


@unittest.skipUnless(test_newdisc.HAVE_QT, "PySide6 isn't installed")
class SeriesEndTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: test_newdisc.NewDiscTests.setUpClass.__func__(cls))
    setUp = test_newdisc.NewDiscTests.setUp
    tearDown = test_newdisc.NewDiscTests.tearDown
    wait = test_newdisc.NewDiscTests.wait
    settle = test_newdisc.NewDiscTests.settle

    def begin(self, answer):
        win = self.win
        win._store().start("The Tudors", 4)
        p = mock.patch.object(seasonhelp, "show_complete", side_effect=lambda *a: answer[0])
        self.looked = p.start()
        self.addCleanup(p.stop)
        with mock.patch.object(win, "start_rip"):
            win.series_btn.setChecked(True)
        win._series_follows = ("The Tudors", 4)

    def jobs(self, *statuses, show="The Tudors"):
        jobs = [SimpleNamespace(status=s, label=f"{show} S04E{n:02d} X") for n, s in enumerate(statuses, 1)]
        return mock.patch.object(self.win, "queue", SimpleNamespace(jobs=jobs))

    def test_it_ends_once_the_last_encode_is_done(self):
        win = self.win
        self.begin([True])
        with mock.patch.object(win, "notify") as told:
            for status in ("pending", "running", "held"):
                with self.jobs("done", status):
                    win._check_series_end()
            with mock.patch.object(type(win), "busy", return_value=True):
                win._check_series_end()
            self.assertFalse(self.looked.called)
            with self.jobs("done", "done"):
                win._check_series_end()
                self.wait(lambda: not win.series_on)
            self.assertIn("The Tudors", told.call_args.args[1])
        self.assertEqual(win.series_btn.text(), "Start a series")

    def test_an_incomplete_show_goes_on_and_is_looked_at_again_after_more_encodes(self):
        win, answer = self.win, [False]
        self.begin(answer)
        with self.jobs("done"):
            win._check_series_end()
            self.wait(lambda: win._show_check is None)
            win._check_series_end()
            self.assertEqual(self.looked.call_count, 1)
        self.assertTrue(win.series_on)
        answer[0] = True
        with self.jobs("done", "done"):
            win._check_series_end()
            self.wait(lambda: not win.series_on)

    def test_no_answer_is_asked_again_later(self):
        win = self.win
        self.begin([None])
        with self.jobs("done"):
            win._check_series_end()
            self.wait(lambda: win._show_check is None)
            win._check_series_end()
            self.assertEqual(self.looked.call_count, 1)
            self.assertGreater(win._show_check_after, time.monotonic() + 500)
        self.assertTrue(win.series_on)

    def test_a_disc_that_waits_or_went_in_meanwhile_keeps_it_on(self):
        win = self.win
        self.begin([True])
        with self.jobs("done"), mock.patch.object(win, "look_for_update"):
            win.wait_box.setChecked(True)
            win._disc_done = ""                            # a disc in the drive that waits for the update
            win._check_series_end()
            self.assertFalse(self.looked.called)
            with mock.patch.object(win, "start_rip"):
                win.wait_box.setChecked(False)
            win._check_series_end()
            win._series_follows = None                     # another show's disc was ripped while it looked
            self.wait(lambda: win._show_check is None)
        self.assertTrue(win.series_on)


if __name__ == "__main__":
    unittest.main()
