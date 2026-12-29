"""The second pile of green ideas (29 Dec): what a disc is and what it is called."""

import json
import re
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import nameslater, pipeline, seasonhelp, series, shorts, whatkind
from discrip.jobqueue import Job
from discrip.series import ModeGuess, Session
from tests.helpers import make_disc, make_title
from tests.test_pipeline import Base


class Tmdb:
    """A small TMDB: films and shows by name."""

    def __init__(self, films=(), shows=(), collections=()):
        self.films, self.shows, self.collections, self.down, self.urls = films, shows, collections, False, []

    def __call__(self, url, data=None, headers=None, timeout=10):
        self.urls.append(url)
        if self.down:
            raise urllib.error.URLError("no internet")
        parts = urllib.parse.urlsplit(url)
        path, q = parts.path[3:], dict(urllib.parse.parse_qsl(parts.query)).get("query", "").lower()
        if path == "search/movie":
            out = {"results": [{"id": f["id"], "title": f["title"], "release_date": f"{f['year']}-01-01",
                                "popularity": 5} for f in self.films if q in f["title"].lower()]}
        elif path == "search/tv":
            out = {"results": [{"id": s["id"], "name": s["name"], "first_air_date": "1990-01-01"}
                               for s in self.shows if q == s["name"].lower()]}
        elif path == "search/collection":
            out = {"results": [{"id": c["id"], "name": c["name"]} for c in self.collections]}
        elif m := re.fullmatch(r"movie/(\d+)", path):
            f = next(f for f in self.films if f["id"] == int(m[1]))
            out = {"id": f["id"], "title": f["title"], "runtime": f["min"], "release_date": f"{f['year']}-01-01"}
        elif m := re.fullmatch(r"collection/(\d+)", path):
            c = next(c for c in self.collections if c["id"] == int(m[1]))
            out = {"parts": [{"id": f["id"], "title": f["title"], "release_date": f"{f['year']}-01-01"}
                             for f in self.films if f["id"] in c["films"]]}
        elif m := re.fullmatch(r"tv/(\d+)", path):
            s = next(s for s in self.shows if s["id"] == int(m[1]))
            out = {"id": s["id"], "number_of_episodes": sum(map(len, s["seasons"])),
                   "seasons": [{"season_number": n} for n in range(1, len(s["seasons"]) + 1)]}
        elif m := re.fullmatch(r"tv/(\d+)/season/(\d+)", path):
            s = next(s for s in self.shows if s["id"] == int(m[1]))
            out = {"episodes": [{"episode_number": i, "name": f"E{i}", "runtime": r, "air_date": "1990-01-01"}
                                for i, r in enumerate(s["seasons"][int(m[2]) - 1], 1)]}
        else:
            out = {}
        return json.dumps(out).encode()


def use(case, tmdb):
    for target in ("discrip.series._urllib_fetch", "discrip.thediscdb._urllib_fetch", "discrip.shorts._urllib_fetch"):
        p = mock.patch(target, tmdb)
        p.start()
        case.addCleanup(p.stop)


def disc(label, *minutes):
    return make_disc([make_title(i, int(m * 60)) for i, m in enumerate(minutes)], label)


class KindBase(Base):
    def setUp(self):
        super().setUp()
        self.cfg.tmdb.api_key = "k"
        self.cfg.imdb.enabled = False


class MiniSeriesTests(KindBase):
    def test_long_parts_are_a_series(self):
        t = Tmdb(shows=[{"id": 7, "name": "Shogun", "seasons": [[120, 92, 95]]}])
        guess, longest = whatkind.mini_series(self.cfg, disc("SHOGUN", 121, 92, 94), t)
        self.assertEqual((guess.mode, guess.confirm), ("series", False))
        self.assertGreater(longest, 121 * 60)
        guess, _ = whatkind.mini_series(self.cfg, disc("SHOGUN", 121, 92, 94, 307), t)       # and all in one title
        self.assertEqual(guess.mode, "series")

    def test_films_stay_films(self):
        t = Tmdb(shows=[{"id": 7, "name": "Shogun", "seasons": [[120, 92, 95]]}])
        self.assertIsNone(whatkind.mini_series(self.cfg, disc("SHOGUN", 100, 130), t))
        self.assertIsNone(whatkind.mini_series(self.cfg, disc("SHOGUN", 120), t))
        self.assertIsNone(whatkind.mini_series(self.cfg, disc("ALIEN", 120, 92), t))
        t = Tmdb(shows=[{"id": 7, "name": "Sherlock Long", "seasons": [[90] * 10]}])
        self.assertIsNone(whatkind.mini_series(self.cfg, disc("SHERLOCK_LONG", 90, 90), t))

    def test_the_whole_way(self):
        use(self, Tmdb(shows=[{"id": 7, "name": "Shogun", "seasons": [[120, 92, 95]]}]))
        sc = SimpleNamespace(info=disc("SHOGUN", 121, 92, 94), db=None, label="SHOGUN")
        guess, cfg, _ = pipeline._what_kind(self.cfg, sc, None, "auto")
        self.assertEqual(guess.mode, "series")
        self.assertEqual(len(series.episode_candidates(sc.info, cfg.series)), 3)
        session = Session("Shogun", 1, episode_runtimes=[120, 92, 95])                    # its next disc
        _, cfg, _ = pipeline._what_kind(self.cfg, sc, session, "auto")
        self.assertEqual(len(series.episode_candidates(sc.info, cfg.series)), 3)


class SettleTests(KindBase):
    ASK = ModeGuess("movie", True, "?")

    def test_the_film_settles_it(self):
        t = Tmdb(films=[{"id": 1, "title": "Fargo", "year": 1996, "min": 98}])
        got = whatkind.settle(self.cfg, disc("FARGO", 98, 20), self.ASK, fetch=t)
        self.assertEqual((got.mode, got.confirm), ("movie", False))
        self.assertTrue(whatkind.settle(self.cfg, disc("FARGO", 130, 20), self.ASK, fetch=t).confirm)

    def test_the_season_settles_it(self):
        t = Tmdb()
        got = whatkind.settle(self.cfg, disc("FARGO", 98, 50, 51), self.ASK, lambda: (1, 1, "TMDB"), t)
        self.assertEqual((got.mode, got.confirm), ("series", False))

    def test_both_or_neither_is_asked(self):
        t = Tmdb(films=[{"id": 1, "title": "Fargo", "year": 1996, "min": 98}])
        self.assertTrue(whatkind.settle(self.cfg, disc("FARGO", 98, 50, 51), self.ASK, lambda: (1, 1, "TMDB"), t).confirm)
        t.down = True
        self.assertTrue(whatkind.settle(self.cfg, disc("FARGO", 98), self.ASK, fetch=t).confirm)

    def test_a_row_of_equal_titles_is_a_series_but_not_a_bonus_disc(self):
        ask = ModeGuess("series", True, "3 titles of similar length")
        self.assertFalse(whatkind.settle(self.cfg, disc("DISC_X", 42, 43, 42), ask, fetch=Tmdb()).confirm)
        self.assertTrue(whatkind.settle(self.cfg, disc("ALIEN_BONUS", 42, 43, 42), ask, fetch=Tmdb()).confirm)
        self.assertTrue(whatkind.settle(self.cfg, disc("DISC_X", 42, 43, 42, 117), ask, fetch=Tmdb()).confirm)


class ShortsTests(KindBase):
    FILMS = [{"id": 1, "title": "A Grand Day Out", "year": 1989, "min": 23},
             {"id": 2, "title": "The Wrong Trousers", "year": 1993, "min": 29},
             {"id": 3, "title": "A Close Shave", "year": 1995, "min": 31},
             {"id": 4, "title": "The Curse of the Were-Rabbit", "year": 2005, "min": 85}]
    BOX = [{"id": 9, "name": "Wallace & Gromit Collection", "films": [1, 2, 3, 4]}]

    def scan(self, label, *minutes):
        return SimpleNamespace(info=disc(label, *minutes), db=None, label=label)

    def test_each_short_gets_its_name(self):
        t = Tmdb(self.FILMS, collections=self.BOX)
        sc = self.scan("WALLACE_AND_GROMIT", 23.4, 29.2, 30.5)
        found = shorts.series_of_shorts(self.cfg, sc, t)
        coll = shorts.collection(self.cfg, sc, fetch=t, known=found)
        self.assertEqual([(f.name, f.year) for f in coll.films],
                         [("A Grand Day Out", 1989), ("The Wrong Trousers", 1993), ("A Close Shave", 1995)])

    def test_another_disc(self):
        t = Tmdb(self.FILMS, collections=self.BOX)
        self.assertEqual(shorts.series_of_shorts(self.cfg, self.scan("WALLACE_AND_GROMIT", 7, 7, 7, 7), t), [])
        self.assertEqual(shorts.series_of_shorts(self.cfg, self.scan("WALLACE", 23, 29, 31), t), [])
        self.assertEqual(shorts.series_of_shorts(self.cfg, self.scan("WALLACE_AND_GROMIT", 85, 23, 29), t), [])


class NameLaterTests(KindBase):
    def test_named_when_tmdb_is_back(self):
        t = Tmdb([{"id": 348, "title": "Alien", "year": 1979, "min": 117}])
        use(self, t)
        dst = Path(self.cfg.paths.output_dir) / "Alien" / "Alien.mkv"
        job = self.queue.add(Job("a.mkv", str(dst), "p", "n", label="Alien", expected_duration=117 * 60,
                                 disc_key="d", title_key="t", name_later={"display": "Alien", "query": "Alien"}))
        t.down = True
        self.assertEqual(nameslater.look_again(self.cfg, self.queue, t), 0)
        self.assertTrue(job.name_later)
        t.down = False
        self.assertEqual(nameslater.look_again(self.cfg, self.queue, t), 1)
        self.assertEqual(job.label, "Alien (1979)")
        self.assertIn("tmdbid-348", job.dst)
        self.assertFalse(job.name_later)

    def test_a_film_of_another_length_is_not_taken(self):
        t = Tmdb([{"id": 348, "title": "Alien", "year": 1979, "min": 60}])
        job = self.queue.add(Job("a.mkv", "Alien/Alien.mkv", "p", "n", label="Alien", expected_duration=117 * 60,
                                 name_later={"display": "Alien", "query": "Alien"}))
        self.assertEqual(nameslater.look_again(self.cfg, self.queue, t), 0)
        self.assertEqual(job.label, "Alien")

    def test_the_rip_marks_it(self):
        t = Tmdb()
        t.down = True
        use(self, t)
        with mock.patch.object(nameslater, "answers", lambda cfg: False):
            from tests.test_pipeline import ScriptedUI
            r = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(mode="movie"), ScriptedUI())
        self.assertEqual(r.jobs[0].name_later["display"], r.jobs[0].label)


class AllSeasonsTests(KindBase):
    def test_every_season_is_fetched_once(self):
        t = Tmdb(shows=[{"id": 77, "name": "Firefly", "seasons": [[45] * 3, [44] * 3]}])
        seasonhelp._fetched.clear()
        s = Session("Firefly", 1, tmdb_id=77)
        self.assertTrue(seasonhelp.fetch_show(self.cfg, s, t))
        self.assertTrue(any("season/2" in u for u in t.urls))
        self.assertFalse(seasonhelp.fetch_show(self.cfg, s, t))
        seasonhelp._fetched.clear()
        t.down = True
        self.assertFalse(seasonhelp.fetch_show(self.cfg, s, t))
        self.assertNotIn(77, seasonhelp._fetched)


del KindBase, Base

if __name__ == "__main__":
    unittest.main()
