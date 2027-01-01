"""A title of the disc added to the queue while the disc rips."""

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from discrip import makemkv, pipeline, series
from discrip.addtitles import AddTitles
from discrip.titlepick import KnownDiscs
from tests import test_gui
from tests.test_gui import HAVE_QT
from tests.test_pipeline import DVD_SERIES, SERIES_DISC, Base, ScriptedUI, ep

FILM_DISC = {"name": "Alien", "volume": "ALIEN", "titles": [
    {**ep("Film", 0, "00800.mpls", "1"), "duration": "1:57:00"}, ep("Bonus", 20, "00801.mpls", "2"),
    ep("Trailer", 3, "00802.mpls", "3")]}


class AddingUI(ScriptedUI):
    """Calls `at[n]()` when the nth title starts to rip."""

    def __init__(self, at, **kw):
        super().__init__(review=True, **kw)
        self.at, self.started, self.details = at, [], {}

    def review_episodes(self, plans, *a):
        self.plans = plans
        return super().review_episodes(plans, *a)

    def disc_details(self, details):
        self.details.update(details)

    def rip_started(self, label, index, total):
        self.started.append((label, index, total))
        if len(self.started) in self.at:
            self.at.pop(len(self.started))(self)


class AddToSeriesTests(Base):
    def setUp(self):
        super().setUp()
        self.use_disc(SERIES_DISC)
        self.store = series.SessionStore(self.cfg.state_dir)
        self.store.start("Matador", 1)
        self.adds = AddTitles()

    def title(self, ui, tid):
        return next(t for t in ui.details["titles"] if t.id == tid)

    def add(self, tid, episode=None):
        return lambda ui: self.assertTrue(self.adds.add_to_series(ui.plans, self.title(ui, tid), 1, episode))

    def rip(self, at, **opts):
        self.ui = AddingUI(at)
        return pipeline.rip_disc(self.cfg, self.tools, self.queue,
                                 pipeline.RipOptions(add_titles=self.adds, **opts), self.ui)

    def test_as_an_extra_after_the_others(self):
        res = self.rip({2: self.add(5)})
        self.assertEqual([j.kind for j in res.jobs], ["episode"] * 4 + ["extra"])
        self.assertEqual(Path(res.jobs[-1].dst).parent.name, "Extras")
        self.assertEqual(self.ui.started[-1][1:], (5, 5))
        self.assertFalse(res.flagged)
        self.assertEqual(self.store.active().next_episode, 5)            # an extra has no number
        self.assertFalse(self.adds.add_film_title(self.title(self.ui, 4)))   # the rip is over

    def test_as_an_episode(self):
        res = self.rip({4: self.add(5, 5)})
        self.assertIn("S01E05", res.jobs[-1].label)
        self.assertEqual(self.store.active().next_episode, 6)
        self.assertEqual(self.store.active().discs["label:MATADOR_D1"]["episodes"], [1, 2, 3, 4, 5])
        known = KnownDiscs(self.cfg.state_dir / "known_discs.json").get(None, "MATADOR_D1")
        self.assertEqual(len(known["episodes"]), 5)

    def test_taken_out_again(self):
        def both(ui):
            self.add(5)(ui)
            was = [dict(vars(p)) for p in ui.plans]
            self.add(4, 9)(ui)
            self.assertTrue(self.adds.undo(4, ui.plans))
            self.assertEqual([dict(vars(p)) for p in ui.plans], was)
            self.assertTrue(self.adds.undo(5, ui.plans))
            self.assertFalse(self.adds.undo(0, ui.plans))               # the disc's own
        self.assertEqual(len(self.rip({1: both}).jobs), 4)

    def test_one_that_fails_leaves_the_disc_done(self):
        real = pipeline._rip_once

        def rip(cfg, tools, sc, title, raw_dir, *a, **kw):
            if title.id == 5:
                (raw_dir / "half.mkv").write_bytes(b"x")
                raise makemkv.MakeMKVError("bad")
            return real(cfg, tools, sc, title, raw_dir, *a, **kw)
        with mock.patch.object(pipeline, "_rip_once", rip):
            res = self.rip({1: self.add(5, 5)})
        self.assertEqual(len(res.jobs), 4)
        self.assertIn("title 5", res.flagged)
        self.assertEqual(self.store.active().next_episode, 5)
        self.assertFalse(list((self.dir / "rips").rglob("half.mkv")))

    def test_kept_when_the_disc_came_out(self):
        real, failed = pipeline._rip_once, []

        def rip(cfg, tools, sc, title, *a, **kw):
            if title.id == 2 and not failed:
                failed.append(1)
                raise makemkv.MakeMKVError("gone")
            return real(cfg, tools, sc, title, *a, **kw)
        with mock.patch.object(pipeline, "_rip_once", rip), \
                mock.patch.object(pipeline, "_disc_came_out", return_value=True), \
                mock.patch.object(pipeline, "_disc_back", return_value=True):
            res = self.rip({2: self.add(5)})
        self.assertEqual([j.title_key.split("|")[0] for j in res.jobs],
                         [f"0000{n}.mpls" for n in (1, 2, 3, 4, 6)])

    def test_dvd_added_during_the_one_run_is_not_ripped_again(self):
        self.use_disc(DVD_SERIES)
        log = self.dir / "calls.jsonl"
        with mock.patch.dict(os.environ, {"FAKE_MAKEMKV_LOG": str(log)}):
            res = self.rip({1: self.add(5)})
        rips = [c for c in map(json.loads, log.read_text().splitlines()) if "mkv" in c]
        self.assertEqual((len(rips), len(res.jobs)), (1, 5))


class AddToFilmTests(Base):
    def test_an_extra_in_the_films_folder(self):
        self.use_disc(FILM_DISC)
        adds = AddTitles()

        def add(ui):
            self.assertEqual(ui.details["film_titles"], [0])
            for _ in range(2):                                            # twice is once
                self.assertTrue(adds.add_film_title(ui.details["titles"][1]))
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(
            name="Alien", year=1979, mode="movie", add_titles=adds), AddingUI({1: add}))
        self.assertEqual([j.kind for j in res.jobs], ["movie", "extra"])
        film, extra = (Path(j.dst) for j in res.jobs)
        self.assertEqual(extra, film.parent / "Extras" / "Title 1.mkv")
        for j in res.jobs:                                                # Wrong film: the extra moves along
            pipeline.rename_film(self.cfg, self.queue, j, "Alien (1979)", {"name": "Aliens", "year": 1986})
        film, extra = (Path(j.dst) for j in res.jobs)
        self.assertEqual(film.name, "Aliens (1986).mkv")
        self.assertEqual(extra, film.parent / "Extras" / "Title 1.mkv")
        self.assertEqual(res.jobs[1].label, "Aliens (1986) - Title 1")


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class MenuTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: test_gui.GuiTests.setUpClass.__func__(cls))
    setUp = test_gui.GuiTests.setUp
    tearDown = test_gui.GuiTests.tearDown

    def ripping(self, plans, **details):
        win = self.win
        win._disc = {"label": "D", "name": "D", "stage": "rip", "jobs": [], "since": "2099-01-01 00:00:00"}
        win._disc_plans, win._disc_details = plans, {"titles": [p.title for p in plans], **details}
        win._add_titles = AddTitles()
        win.rip_thread = mock.Mock(is_alive=lambda: False)
        self.addCleanup(setattr, win, "rip_thread", None)
        win.disc_show_all.setChecked(True)
        win._refresh_disc_tab([])
        return win

    def menu(self, tid):
        from PySide6.QtWidgets import QMenu
        menu = QMenu()
        row = next(r for r in self.win._disc_rows if r["tid"] == tid)
        self.win._fill_disc_menu(menu, row)
        self.addCleanup(menu.deleteLater)
        self._menu = menu
        return {a.text(): a for a in menu.actions()}

    def status(self, tid):
        return next(r["status"] for r in self.win._disc_rows if r["tid"] == tid)

    def titles(self):
        from discrip.robot import Title
        return [Title(n, {9: "0:45:00", 16: f"0000{n}.mpls"}) for n in range(4)]

    def test_series(self):
        t = self.titles()
        plans = [series.EpisodePlan(t[0], False, 1, note="skipped: play all"), series.EpisodePlan(t[1], True, 1, 1),
                 series.EpisodePlan(t[2], True, 1, 2)]
        self.ripping(plans)
        self.assertFalse(self.menu("t01")["It is in the queue already"].isEnabled())
        with mock.patch("discrip.gui.mainwindow.QInputDialog.getInt", side_effect=[(2, True), (3, True)]) as ask:
            self.menu("t00")["Add to the queue as an episode…"].trigger()
        self.assertEqual(ask.call_count, 2)                              # 2 is another title's number
        self.assertEqual(plans[0].code, "S01E03")
        self.assertEqual(self.status("t00"), "Waiting")                  # first in the list, last to rip
        self.assertTrue(self.status("t01").startswith("Ripping"))
        self.menu("t00")["Take it out of the queue again"].trigger()
        self.assertEqual(self.status("t00"), "left out")
        self.menu("t00")["Add to the queue as an extra of this season"].trigger()
        self.assertEqual(plans[0].kind, "extra")

    def test_film(self):
        t = self.titles()
        win = self.ripping([], titles=t, film_titles=[1])
        self.assertEqual([r["tid"] for r in win._disc_rows], ["", "t00", "t02", "t03"])
        self.menu("t02")["Add to the queue"].trigger()
        self.assertEqual(self.status("t02"), "Waiting")
        win.rip_thread = None
        self.assertEqual([a.isEnabled() for a in self.menu("t03").values()], [False])


if __name__ == "__main__":
    unittest.main()
