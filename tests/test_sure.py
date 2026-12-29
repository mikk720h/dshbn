"""How sure the name is, film box sets known by themselves, and the minutes on the back of the case."""

import json
import os
import time
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from discrip import filmbox, filmguess, lookup, pipeline, sure
from discrip.jobqueue import Job
from discrip.lookup import Found
from discrip.series import Session
from tests import test_filmguess
from tests.test_window_fit import HAVE_QT, WindowFitTests as _Window

ALIENS = {348: ("Alien", 1979, 117), 679: ("Aliens", 1986, 137), 8077: ("Alien³", 1992, 114),
          8078: ("Alien Resurrection", 1997, 109), 9999: ("Alien: Someday", 2999, None)}
OTHERS = {601: ("Heat", 1995, 170), 602: ("Heat", 1986, 101), 603: ("Heat", 2013, 117)}


def record(i):
    name, year, minutes = {**ALIENS, **OTHERS}[i]
    return {"id": i, "title": name, "original_title": name, "original_language": "en", "release_date": f"{year}-05-25",
            "runtime": minutes, "belongs_to_collection": {"id": 8091, "name": "Alien Collection"} if i in ALIENS else None}


def fetch(url, data, headers, timeout):
    parts = urllib.parse.urlsplit(url)
    what, last = parts.path.split("/")[-2:]
    if what == "collection":
        return json.dumps({"parts": [record(i) for i in ALIENS]}).encode()
    if what == "search":
        q = dict(urllib.parse.parse_qsl(parts.query))["query"].lower()
        return json.dumps({"results": [record(i) for i in {**ALIENS, **OTHERS} if q in record(i)["title"].lower()]}).encode()
    return json.dumps(record(int(last))).encode()


class HowSureTests(unittest.TestCase):
    def word(self, clue, **kw):
        return sure.film(clue, **{"named": True, "minutes": 117, "seconds": 117 * 60, **kw}).word

    def test_films(self):
        self.assertEqual(self.word("name"), sure.SURE)
        self.assertEqual(self.word("name", seconds=112 * 60), sure.SURE)              # a European DVD runs faster
        self.assertEqual(self.word("name", seconds=125 * 60), sure.FAIRLY)
        self.assertEqual(self.word("local title"), sure.FAIRLY)
        self.assertEqual(self.word("initials"), sure.GUESS)
        self.assertEqual(self.word("no length", minutes=None), sure.GUESS)
        self.assertEqual(self.word("name", doubted=True), sure.GUESS)
        self.assertEqual(self.word("thediscdb", minutes=None), sure.SURE)
        self.assertEqual(self.word("before", short=True), sure.GUESS)
        self.assertEqual(self.word("before", named=False), sure.GUESS)
        self.assertEqual(self.word("you", named=False), sure.SURE)
        self.assertIn("Alien Collection", sure.film("box", named=True, box="Alien Collection").text)

    def test_shows(self):
        s = Session("Firefly", 1, tmdb_id=1437)
        self.assertEqual(sure.show(s, "FIREFLY_S1_D1", db=False).word, sure.FAIRLY)
        self.assertEqual(sure.show(s, "DVD_VIDEO", db=False).word, sure.FAIRLY)
        self.assertEqual(sure.show(s, "FIREFLY", db=True).word, sure.SURE)
        self.assertEqual(sure.show(s, "FIREFLY", db=False, provisional=True).word, sure.GUESS)
        self.assertEqual(sure.show(Session("Firefly", 1), "FIREFLY", db=False).word, sure.GUESS)


class BoxTests(test_filmguess.FilmGuessTests):
    """The setup of the film name tests; its own tests run there."""

    def settle_disc(self, label, minutes, found=None, key="D2", answer=None):
        asked = []

        class Ui(pipeline.UI):
            def ask_film(self, label, duration, why, guesses):
                asked.append(guesses())
                return answer
        return filmguess.settle(self.cfg, Ui(), NS(label=label), found, minutes * 60, key, fetch), asked

    def first_disc(self):
        return filmbox.remember(self.cfg, 348, "D1", "ALIEN_BOX_D1", fetch)

    def test_the_next_disc_of_the_box(self):
        self.assertEqual([f["name"] for f in self.first_disc()["films"]],
                         ["Alien", "Aliens", "Alien³", "Alien Resurrection"])                 # not the one to come
        out, asked = self.settle_disc("DISC_2", 137)
        self.assertEqual((out.name, out.year, out.clue, asked), ("Aliens", 1986, "box", []))
        self.assertEqual(filmguess.Clues(self.cfg.state_dir).clue("D2"), "box")

    def test_asked_when_two_films_fit(self):
        self.first_disc()
        out, asked = self.settle_disc("DISC_3", 111)                   # Alien³ or Resurrection
        self.assertIsNone(out)
        self.assertEqual({g["name"] for g in asked[0]}, {"Alien³", "Alien Resurrection"})
        filmbox.remember(self.cfg, 8077, "D3", "DISC_3", fetch)
        self.assertEqual(self.settle_disc("DISC_4", 111, key="D4")[0].name, "Alien Resurrection")

    def test_another_film_in_between(self):
        self.first_disc()
        self.assertEqual(len(self.settle_disc("HOME_ALONE", 137)[1]), 1)                      # its name says another film
        right = Found("Heat", 1995, "movie", 170, "TMDB")
        self.assertEqual(self.settle_disc("HEAT", 170, right), (right, []))

    def test_an_unsure_name_that_is_in_the_box(self):
        self.first_disc()
        out, asked = self.settle_disc("XYZ", 137, Found("Aliens", 1986, "movie", None, "IMDb", clue="no length"))
        self.assertEqual((out.name, out.clue, asked), ("Aliens", "box", []))

    def test_wrong_once_then_it_asks(self):
        self.first_disc()
        self.settle_disc("DISC_2", 137)
        filmguess.Clues(self.cfg.state_dir).corrected("D2", "Heat")
        self.assertEqual(len(self.settle_disc("DISC_3", 137, key="D3")[1]), 1)

    def test_wrong_film_and_a_day_later(self):
        self.first_disc()
        self.assertEqual(filmbox.remember(self.cfg, 601, "D1", "ALIEN_BOX_D1", fetch), {})     # it was Heat after all
        self.assertEqual(filmbox.load(self.cfg), {})
        self.first_disc()
        with mock.patch("time.time", return_value=time.time() + 25 * 3600):
            self.assertEqual(filmbox.load(self.cfg), {})

    def test_your_answer_is_known_next_time(self):
        self.settle_disc("DISC_9", 60, answer={"name": "Heat", "year": 1995}, key="D9")
        self.assertEqual(filmguess.Clues(self.cfg.state_dir).clue("D9"), "you")

    def test_labels(self):
        box = self.first_disc()
        for label in ("DVD_VIDEO", "", "DISC_2", "LOGICAL_VOLUME_ID", "ALIEN3_D1"):
            self.assertTrue(filmbox.belongs(label, box), label)
        for label in ("HOME_ALONE", "THE_THING_D2"):
            self.assertFalse(filmbox.belongs(label, box), label)

    def test_minutes_on_the_case(self):
        found = pipeline.film_candidates(self.cfg, "Heat", fetch, minutes=97)                  # 101 min, faster
        self.assertEqual([(c["year"], c.get("minutes"), c.get("fits")) for c in found if not c.get("mark")],
                         [(1986, 101, True)])
        found = pipeline.film_candidates(self.cfg, "Heat", fetch, minutes=300)
        self.assertEqual(sum(1 for c in found if not c.get("mark")), 3)                        # none: all of them
        self.assertFalse(any(c.get("fits") for c in found))
        self.assertEqual(found, sorted(found, key=lambda c: c.get("mark") == "typed"))


for _name in [n for n in dir(test_filmguess.FilmGuessTests) if n.startswith("test_")]:
    setattr(BoxTests, _name, None)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowTests(_Window):
    def test_disc_card_and_queue(self):
        win = self.open()
        win._on_details({"format": "DVD"})
        win._on_identified("Jd Mtm", None, "movie")
        self.assertTrue(win.disc_sure.isHidden())
        win._on_details({"sure": sure.GUESS, "sure_why": "it comes from <initials>"})
        self.assertFalse(win.disc_sure.isHidden())
        self.assertIn("&lt;initials&gt;", win.disc_sure.text())
        win._picked_by_you()
        self.assertIn("you picked it", win.disc_sure.text())
        guess, known = (Job(src="r.mkv", dst=str(Path(self.dir) / "f.mkv"), preset_file="", preset_name="", label="F", sure=s)
                        for s in ("A guess: only the initials", "Sure: TheDiscDB knows this exact disc"))
        cells, _, tips = win._queue_cells(guess)
        self.assertIn("a guess", cells[1])
        self.assertIn("only the initials", tips[1])
        cells, _, tips = win._queue_cells(known)
        self.assertEqual(cells[1], "F")
        self.assertIn("TheDiscDB", tips[1])
        self.close(win)

    def test_minutes_field(self):
        from discrip.gui.newview import WrongShowDialog
        asked = []
        heat = {"id": 602, "name": "Heat", "year": 1986, "original": "", "poster_path": "", "overview": "",
                "minutes": 101, "fits": True}
        dlg = WrongShowDialog("Heat", lambda q, minutes=None: asked.append((q, minutes)) or [heat], lambda p: b"", kind="movie")
        dlg.minutes.setText("97")
        dlg.look()
        end = time.time() + 5
        while (len(asked) < 2 or "97 minutes" not in dlg.status.text()) and time.time() < end:
            self.app.processEvents()
        self.assertIn(("Heat", 97), asked)
        self.assertIn("101 min", dlg.list.item(0).text())
        self.assertIn("about 97 minutes", dlg.status.text())
        dlg.show_found([{**heat, "fits": False}])
        self.assertIn("No film found is known to run 97", dlg.status.text())
        dlg.close()
        show = WrongShowDialog("Heat", lambda q: [], lambda p: b"")
        self.assertTrue(show.minutes.isHidden())
        show.close()


for _name in [n for n in dir(_Window) if n.startswith("test_")]:
    setattr(WindowTests, _name, None)


if __name__ == "__main__":
    unittest.main()
