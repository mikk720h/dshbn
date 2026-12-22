"""Naming a film TheDiscDB doesn't know: Danish titles, three guesses, and learning from Wrong film."""

import json
import os
import tempfile
import unittest
import urllib.parse
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from discrip import filmguess, lookup, pipeline, series
from discrip.config import load_config
from discrip.lookup import Found
from tests.helpers import FIXTURES

FILMS = {497: {"id": 497, "title": "The Green Mile", "original_title": "The Green Mile", "original_language": "en",
               "release_date": "1999-12-10", "runtime": 189, "popularity": 50, "poster_path": "/g.jpg"},
         8: {"id": 8, "title": "Green Miles", "original_title": "Green Miles", "original_language": "en",
             "release_date": "2004-01-01", "runtime": 90, "popularity": 1},
         9: {"id": 9, "title": "Flickering Lights", "original_title": "Blinkende lygter", "original_language": "da",
             "release_date": "2000-11-03", "runtime": 109, "popularity": 5}}
SHOW = {"id": 5, "name": "The Bridge", "original_name": "Bron/Broen", "original_language": "sv"}


def fetch(url, data, headers, timeout):
    parts = urllib.parse.urlsplit(url)
    q = dict(urllib.parse.parse_qsl(parts.query))
    if parts.path.endswith("/search/movie"):
        if q.get("language") == "da-DK":
            hits = [{**FILMS[497], "title": "Den grønne mil"}] if q["query"] == "Den Grønne Mil" else []
        else:
            hits = [f for f in FILMS.values() if q["query"].lower() in f["title"].lower()]
        return json.dumps({"results": hits}).encode()
    if parts.path.endswith("/search/tv"):
        hits = [{**SHOW, "name": "Broen"}] if q.get("language") == "da-DK" and q["query"] == "Broen" else []
        return json.dumps({"results": hits}).encode()
    kind, tid = parts.path.split("/")[-2:]
    return json.dumps(SHOW if kind == "tv" else FILMS[int(tid)]).encode()


class FilmGuessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"DISCRIP_HOME": str(self.dir)})
        env.start()
        self.addCleanup(env.stop)
        (self.dir / "config.toml").write_text(
            "[paths]\nrip_dir = 'r'\noutput_dir = 'm'\n[handbrake]\n"
            f"preset_file = '{FIXTURES / 'handbrake' / 'my-preset.json'}'\npreset_name = 'My Preset'\n")
        cfg, _ = load_config(self.dir / "config.toml")
        self.cfg = replace(cfg, tmdb=replace(cfg.tmdb, api_key="k"), imdb=replace(cfg.imdb, enabled=False))

    def test_danish_title_without_the_danish_letters(self):
        found = lookup.find_movie(self.cfg, "Den Groenne Mil", 189 * 60, fetch)
        self.assertEqual((found.name, found.year, found.clue), ("The Green Mile", 1999, filmguess.LOCAL))
        self.assertIsNone(lookup.find_movie(self.cfg, "Den Groenne Mil", 90 * 60, fetch))     # another length

    def test_danish_show(self):
        self.assertEqual(series.known_show("BROEN_S1_D1", "k", self.cfg, fetch), "The Bridge")
        self.assertEqual(series._tmdb_show_match("k", "Broen", fetch), "")       # Danish isn't one of your languages

    def test_guesses_put_the_right_length_first(self):
        got = filmguess.guesses(self.cfg, "GREEN_MILE_DISC", 189 * 60, fetch=fetch)
        self.assertEqual([(g["name"], g["minutes"]) for g in got], [("The Green Mile", 189), ("Green Miles", 90)])
        mine = Found("Green Miles", 2004, "movie", 90, "TMDB")
        got = filmguess.guesses(self.cfg, "GREEN_MILE", 189 * 60, mine, fetch=fetch)
        self.assertEqual((got[0]["name"], got[0]["mark"], got[0]["id"]), ("Green Miles", "now", 8))
        self.assertEqual(len(got), 2)                                            # its own guess isn't there twice

    def settle(self, found, answer=None, key="A"):
        asked = []

        class Ui(pipeline.UI):
            def ask_film(self, label, duration, why, guesses):
                asked.append(why)
                return answer
        out = filmguess.settle(self.cfg, Ui(), NS(label="GREEN_MILE"), found, 189 * 60, key, fetch)
        return out, asked

    def test_only_asked_when_unsure(self):
        sure = Found("The Green Mile", 1999, "movie", 189, "TMDB")
        self.assertEqual(self.settle(sure), (sure, []))
        out, asked = self.settle(None, {"name": "Green Miles", "year": 2004})
        self.assertEqual((out.name, out.year, len(asked)), ("Green Miles", 2004, 1))
        self.assertIsNone(self.settle(None)[0])                                  # Watch: named after the disc
        self.assertEqual(len(self.settle(replace(sure, minutes=None, clue=filmguess.NO_LENGTH))[1]), 1)

    def test_wrong_film_teaches_the_clue(self):
        guess = Found("Green Miles", 2004, "movie", 189, "IMDb", clue=filmguess.INITIALS)
        self.assertEqual(self.settle(guess)[1], [])
        job = NS(disc_key="A", title_key="0.mpls|100")
        pipeline.remember_film(self.cfg, job, {"name": "The Green Mile", "year": 1999})
        pipeline.remember_film(self.cfg, job, {"name": "The Green Mile", "year": 1999})     # counted once
        clues = filmguess.Clues(self.cfg.state_dir)
        self.assertEqual(clues._load()["wrong"], {filmguess.INITIALS: 1})
        out, asked = self.settle(guess, key="B")
        self.assertIn("wrong before", asked[0])
        self.assertEqual(out, guess)                                             # nobody answered: still used
        self.assertFalse(clues.doubted(filmguess.NAME))

    def test_one_mistake_among_many_names_changes_nothing(self):
        clues = filmguess.Clues(self.cfg.state_dir)
        for i in range(20):
            clues.named(str(i), filmguess.NAME, "X")
        for i in range(3):
            clues.corrected(str(i), "Y")
        self.assertFalse(clues.doubted(filmguess.NAME))                          # 3 of 20
        self.assertEqual(clues.corrected("5", "X"), "")                          # the same film: no mistake


try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None


@unittest.skipUnless(QApplication, "PySide6 not installed")
class FilmDialogTests(unittest.TestCase):
    def test_click_picks(self):
        self.app = QApplication.instance() or QApplication([])
        from discrip.gui.filmdialog import FilmGuessDialog
        films = [{"name": "The Green Mile", "year": 1999, "minutes": 189, "poster_path": "", "mark": "now"},
                 {"name": "Green Miles", "year": 2004, "minutes": 90, "poster_path": ""}]
        d = FilmGuessDialog("GREEN_MILE", 189 * 60, "Why.", films, find=lambda q: [], image=lambda p: b"")
        self.assertIn("the length fits", d.cards[0].text())
        self.assertIn("another length", d.cards[1].text())
        self.assertIsNone(d.choice())
        d.cards[1].click()
        self.assertEqual(d.choice()["year"], 2004)


if __name__ == "__main__":
    unittest.main()
