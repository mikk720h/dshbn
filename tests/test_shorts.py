"""Bonus short films on a movie disc: Paperman on Wreck-It Ralph."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from discrip import shorts
from discrip.thediscdb import DbDisc, DbTitle
from tests.helpers import make_config, make_disc, make_title

MOVIES = {
    82690: {"id": 82690, "title": "Wreck-It Ralph", "release_date": "2012-11-01", "runtime": 101,
            "production_companies": [{"id": 6125, "name": "Walt Disney Animation Studios"}]},
    140420: {"id": 140420, "title": "Paperman", "release_date": "2012-11-02", "runtime": 7},
    82424: {"id": 82424, "title": "Tangled Ever After", "release_date": "2012-01-13", "runtime": 6},
    99999: {"id": 99999, "title": "Frozen Fever", "release_date": "2015-03-13", "runtime": 8},
}


def tmdb(calls=None):
    def fetch(url, data, headers, timeout):
        if calls is not None:
            calls.append(url)
        if "/search/movie" in url:
            q = url.split("query=")[1].split("&")[0].replace("+", " ").lower()
            return json.dumps({"results": [m for m in MOVIES.values() if m["title"].lower() == q]}).encode()
        if "/discover/movie" in url:
            assert "with_companies=6125&" in url and "2011-01-01" in url and "2013-12-31" in url
            return json.dumps({"results": [MOVIES[82690], MOVIES[140420], MOVIES[82424]]}).encode()
        mid = int(url.split("/movie/")[1].split("?")[0])
        return json.dumps(MOVIES[mid]).encode()
    return fetch


class Asker:
    def __init__(self, answer=None, text=None):
        self.answer, self.text, self.asked = answer, text, []

    def confirm(self, q, default=True):
        self.asked.append(q)
        return self.answer

    def ask_text(self, q, default=""):
        self.asked.append(q)
        return self.text


class ShortFilmTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name), tmdb={"api_key": "a" * 32})
        self.main = make_title(0, 101 * 60, source="00800.mpls", segments=[1, 2, 3])
        self.paperman = make_title(1, 6 * 60 + 53, source="00801.mpls", segments=[10])
        self.trailer = make_title(2, 130, source="00802.mpls", segments=[11])
        self.doc = make_title(3, 25 * 60, source="00803.mpls", segments=[12])     # a documentary
        self.scene = make_title(4, 5 * 60, source="00804.mpls", segments=[2])     # a piece of the film
        self.info = make_disc([self.main, self.paperman, self.trailer, self.doc, self.scene], "WRECK_IT_RALPH")
        self.sc = SimpleNamespace(info=self.info, db=None, label="WRECK_IT_RALPH")
        self.pick = SimpleNamespace(titles=[self.main])

    def test_studio_short_by_length(self):
        ui = Asker()
        films = shorts.short_films(self.cfg, ui, self.sc, self.pick, "Wreck-It Ralph", 2012, {0}, tmdb())
        self.assertEqual([(f.title.id, f.name, f.year) for f in films], [(1, "Paperman", 2012)])
        self.assertEqual(ui.asked, [])                     # automatic: nothing asked

    def test_same_length_the_one_released_with_the_film_wins(self):
        # 6:30 fits Paperman (7 min) and Tangled Ever After (6 min) alike; Paperman came out a day
        # after Wreck-It Ralph, Tangled Ever After ten months earlier
        self.paperman.attrs[9] = "0:06:30"
        films = shorts.short_films(self.cfg, Asker(), self.sc, self.pick, "Wreck-It Ralph", 2012, {0}, tmdb())
        self.assertEqual([f.name for f in films], ["Paperman"])

    def test_named_by_thediscdb(self):
        self.sc.db = DbDisc(content_hash="X", media_title="Wreck-It Ralph", media_type="Movie", year=2012, titles=[
            DbTitle(0, "00800.mpls", 101 * 60, 1, "Wreck-It Ralph", "MainMovie"),
            DbTitle(1, "00801.mpls", 6 * 60 + 53, 1, "Paperman (Theatrical Short)", "Extra"),
            DbTitle(3, "00803.mpls", 25 * 60, 1, "Bit by Bit: Making the Worlds", "Extra")])
        calls = []
        found = shorts.find(self.cfg, self.sc, self.main, "Wreck-It Ralph", 2012, {0}, tmdb(calls))
        self.assertEqual([(t.id, s.name, len(fit)) for t, s, fit in found], [(1, "Paperman", 1)])
        self.assertFalse(any("/discover/" in c for c in calls))   # every short title was named: no guessing

    def test_a_disc_of_several_shorts_matches_the_closest_lengths_first(self):
        # a 14-minute title must not take the 15-minute short from the 15-minute title
        a = make_title(5, 14 * 60 + 10, source="00805.mpls", segments=[20])
        b = make_title(6, 15 * 60 + 5, source="00806.mpls", segments=[21])
        info = make_disc([self.main, a, b], "X")
        dc = [shorts.Short(1, "Phantom Stranger", 2020, 15, -10), shorts.Short(2, "Sgt. Rock", 2019, 14, -300)]
        found = shorts._by_length([a, b], dc, set())
        self.assertEqual([(t.id, s.name) for t, s, _ in found], [(5, "Sgt. Rock"), (6, "Phantom Stranger")])
        late = [shorts.Short(3, "Next Year's Short", 2021, 15, 400)]
        self.assertEqual(shorts._by_length([b], late, set()), [])       # released after the disc: never
        self.assertTrue(info)

    def test_a_collection_lines_up_with_release_order(self):
        # Pixar's 1-minute test films (Beach Chair, Flags and Waves) sit in between, by date and length
        catalog = [shorts.Short(1, "André and Wally B.", 1984, 2), shorts.Short(2, "Luxo Jr.", 1986, 2),
                   shorts.Short(3, "Beach Chair", 1986, 1), shorts.Short(4, "Flags and Waves", 1986, 1),
                   shorts.Short(5, "Red's Dream", 1987, 4), shorts.Short(6, "Tin Toy", 1988, 5),
                   shorts.Short(7, "Making Nemo", 2003, 23)]
        titles = [make_title(i, sec, source=f"{i + 1:05d}.mpls") for i, sec in
                  enumerate((112, 128, 247, 300, 23 * 60 + 30 + 600))]       # the last: a 33-min documentary
        got = shorts.align(titles, catalog)
        self.assertEqual([got[i].name for i in range(4)], ["André and Wally B.", "Luxo Jr.", "Red's Dream", "Tin Toy"])
        self.assertNotIn(4, got)                                # fits nothing in order: left unnamed

    def test_collection_words(self):
        self.assertTrue(shorts.looks_like_collection("Pixar Short Films Collection Volume 1"))
        self.assertTrue(shorts.looks_like_collection("DC Showcase Original Shorts Collection"))
        self.assertFalse(shorts.looks_like_collection("Wreck-It Ralph"))

    def test_off_or_no_tmdb(self):
        off = make_config(Path(self.tmp.name), tmdb={"api_key": "a" * 32}, behavior={"find_short_films": False})
        none = make_config(Path(self.tmp.name))
        for cfg in (off, none):
            self.assertEqual(shorts.find(cfg, self.sc, self.main, "Wreck-It Ralph", 2012, {0}, tmdb()), [])

    def test_candidates_skip_trailers_and_film_pieces(self):
        self.assertEqual([t.id for t in shorts.candidates(self.info, self.main, {0})], [1, 3])


if __name__ == "__main__":
    unittest.main()
