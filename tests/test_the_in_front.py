"""A disc called 'Tudors' is the show The Tudors."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import pipeline, series


def tmdb(*names):
    results = [{"id": n, "name": name, "first_air_date": "2007-04-01", "poster_path": "/x.jpg", "vote_count": 10 - n}
               for n, name in enumerate(names, 1)]
    return lambda url, *a, **k: json.dumps({"results": results})


class TheInFrontTests(unittest.TestCase):
    def test_same_show(self):
        self.assertTrue(series.same_show("Tudors", "The Tudors"))
        self.assertTrue(series.same_show("The Tudors", "TUDORS"))
        self.assertFalse(series.same_show("The Tudors", "The Borgias"))
        self.assertFalse(series.same_show("The", ""))
        self.assertFalse(series.same_show("Theodore", "Odore"))

    def test_found_on_tmdb(self):
        fetch = tmdb("The Tudors", "Inside the Tudors")
        self.assertEqual(series.known_show("Tudors Season 2", "k", fetch=fetch), "The Tudors")
        self.assertEqual(series.tmdb_search("k", "tv", "Tudors", fetch=fetch)["id"], 1)

    def test_a_show_called_just_that_wins(self):
        fetch = tmdb("The House", "House")
        self.assertEqual(series.known_show("HOUSE_S1", "k", fetch=fetch), "House")
        self.assertEqual(series.tmdb_search("k", "tv", "House", fetch=fetch)["id"], 2)

    def test_films_keep_the_strict_rule(self):
        results = [{"id": 1, "title": "The Ring"}, {"id": 2, "title": "Ring of Fire"}]
        self.assertIsNone(series.tmdb_search("k", "movie", "Ring", fetch=lambda *a, **k: json.dumps({"results": results})))

    def test_a_session_begun_under_the_short_name_gets_the_right_one(self):
        with tempfile.TemporaryDirectory() as d:
            store = series.SessionStore(Path(d))
            old = store.start("Tudors", 2)
            cfg = SimpleNamespace(tmdb=SimpleNamespace(api_key="k"))
            sc = SimpleNamespace(label="Tudors Season 2", db=None)
            with mock.patch.object(series, "known_show", return_value="The Tudors"):
                new, _ = pipeline._series_session(cfg, None, sc, store, old)
                self.assertEqual((new.show, new.season, new.next_episode), ("The Tudors", 2, 1))
                self.assertEqual([s.show for s in store.all()], ["The Tudors"])
                new.discs["x"] = {"label": "D1", "episodes": [1]}
                new.show = "Tudors"                    # something was ripped into it: left alone
                self.assertIs(pipeline._series_session(cfg, None, sc, store, new)[0], new)


if __name__ == "__main__":
    unittest.main()
