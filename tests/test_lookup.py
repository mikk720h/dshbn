"""Film names when TheDiscDB doesn't know the disc: TMDB first, IMDb's data files after."""

import gzip
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from discrip import imdb, lookup
from tests.helpers import make_config

BASICS = [
    "tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\tendYear\truntimeMinutes\tgenres",
    "tt0084787\tmovie\tThe Thing\tThe Thing\t0\t1982\t\\N\t109\tHorror",
    "tt0905372\tmovie\tThe Thing\tThe Thing\t0\t2011\t\\N\t103\tHorror",
    "tt0044121\tmovie\tThe Thing from Another World\tThe Thing from Another World\t0\t1951\t\\N\t87\tSciFi",
    "tt0169858\tmovie\tShin seiki Evangelion Gekijô-ban: Air/Magokoro wo, kimi ni\tThe End of Evangelion\t0\t1997\t\\N\t87\tAnimation",
    "tt0112159\ttvSeries\tNeon Genesis Evangelion\tShin seiki evangelion\t0\t1995\t1996\t24\tAnimation",
    "tt9999999\ttvEpisode\tThe Thing\tThe Thing\t0\t2001\t\\N\t44\tDrama",
]
RATINGS = ["tconst\taverageRating\tnumVotes", "tt0084787\t8.2\t480000", "tt0905372\t6.2\t140000",
           "tt0169858\t8.1\t60000", "tt0112159\t8.5\t90000"]


def gz(lines):
    return gzip.compress(("\n".join(lines) + "\n").encode("utf-8"))


def fake_files(url):
    return gz(BASICS if "basics" in url else RATINGS)


class ImdbIndexTests(unittest.TestCase):
    def setUp(self):
        self.cache = Path(tempfile.mkdtemp())
        imdb.build_index(imdb.index_path(self.cache), fake_files)

    def test_search_by_title_and_original_title(self):
        things = imdb.search(self.cache, "THE_THING", "movie")
        self.assertEqual([(t.year, t.minutes) for t in things], [(1982, 109), (2011, 103)])   # most votes first
        self.assertEqual(imdb.search(self.cache, "The End of Evangelion")[0].year, 1997)
        self.assertEqual(imdb.search(self.cache, "Neon Genesis Evangelion")[0].kind, "tv")
        self.assertFalse([t for t in imdb.search(self.cache, "The Thing") if t.minutes == 44])  # no episodes

    def test_no_index_no_answer(self):
        self.assertEqual(imdb.search(Path(tempfile.mkdtemp()), "Alien"), [])

    def test_fresh_index_is_not_downloaded_again(self):
        calls = []
        self.assertTrue(imdb.ensure_index(self.cache, background=False, fetch=lambda u: calls.append(u)))
        self.assertEqual(calls, [])


class LookupTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.cfg = make_config(self.base, imdb={"enabled": True})

    def test_length_picks_the_right_remake(self):
        films = [lookup.Found("The Thing", 2011, "movie", 103, "TMDB", 50),
                 lookup.Found("The Thing", 1982, "movie", 109, "TMDB", 40),
                 lookup.Found("The Thing", 1951, "movie", 87, "TMDB", 10)]
        self.assertEqual(lookup.best(films, 109 * 60 + 30).year, 1982)
        self.assertEqual(lookup.best(films, 87 * 60).year, 1951)
        self.assertIsNone(lookup.best(films, 150 * 60))          # no film of that length: none

    def test_tmdb_first(self):
        def fetch(url, data, headers, timeout):
            if "/search/movie" in url:
                return json.dumps({"results": [
                    {"id": 1, "title": "Alien", "original_title": "Alien", "release_date": "1979-05-25", "popularity": 9},
                    {"id": 2, "title": "Aliens", "original_title": "Aliens", "release_date": "1986-07-18"}]}).encode()
            return json.dumps({"runtime": 117}).encode()
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        found = lookup.find_movie(cfg, "Alien", 117 * 60, fetch)
        self.assertEqual((found.name, found.year, found.source), ("Alien", 1979, "TMDB"))

    def test_name_after_the_colon_counts(self):
        def fetch(url, data, headers, timeout):
            if "/search/movie" in url:
                return json.dumps({"results": [{"id": 7, "title": "Neon Genesis Evangelion: The End of Evangelion",
                                                "original_title": "新世紀エヴァンゲリオン劇場版",
                                                "release_date": "1997-07-19"}]}).encode()
            return json.dumps({"runtime": 87}).encode()
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        self.assertEqual(lookup.find_movie(cfg, "The End of Evangelion", 5209, fetch).year, 1997)
        self.assertIsNone(lookup.find_movie(cfg, "Evangelion", 5209, fetch))

    def test_films_of_a_series_box_by_length(self):
        # what TMDB really returns for "Neon Genesis Evangelion" (disc 5 of the Complete Series box)
        films = {1: ("Neon Genesis Evangelion: The End of Evangelion", "1997", 87),
                 2: ("Neon Genesis Evangelion: Death and Rebirth", "1997", 101),
                 3: ("Neon Genesis Evangelion: Genesis 0:0 - In the Beginning", "1995", 0),
                 4: ("Evangelion: 3.0 You Can (Not) Redo", "2012", 96),
                 5: ("Revival of Evangelion", "1998", 160),
                 6: ("EVANGELION: DEATH (TRUE)²", "1998", 73)}

        def fetch(url, data, headers, timeout):
            if "/search/movie" in url:
                return json.dumps({"results": [{"id": i, "title": t, "release_date": f"{y}-01-01"}
                                               for i, (t, y, _) in films.items()]}).encode()
            return json.dumps({"runtime": films[int(url.rsplit("/", 1)[1].split("?")[0])][2]}).encode()
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        found = lookup.show_films(cfg, "Neon Genesis Evangelion", fetch)
        death = lookup.pick_film(found, 69 * 60)
        end = lookup.pick_film(found, 87 * 60, [death])
        self.assertEqual((death.name, death.year), ("EVANGELION: DEATH (TRUE)²", 1998))
        self.assertEqual((end.name, end.year), ("Neon Genesis Evangelion: The End of Evangelion", 1997))
        self.assertEqual(lookup.pick_film(found, 161 * 60).name, "Revival of Evangelion")
        self.assertIsNone(lookup.pick_film(found, 87 * 60, [end]))     # never the same film twice
        self.assertIsNone(lookup.pick_film(found, 45 * 60))            # nothing that long: no name

    def test_length_match_is_double_checked_on_imdb(self):
        imdb.build_index(imdb.index_path(self.cfg.cache_dir), fake_files)
        end = lookup.Found("Neon Genesis Evangelion: The End of Evangelion", 1997, "movie", 87, "TMDB", 5)
        wrong = lookup.Found("The Thing", 1982, "movie", 86, "TMDB", 9)      # TMDB says 86, IMDb says 109
        unknown = lookup.Found("EVANGELION: DEATH (TRUE)²", 1998, "movie", 73, "TMDB", 1)   # not in the index
        self.assertEqual(lookup.match_show_film(self.cfg, [wrong, end], 87 * 60), (end, True))
        self.assertEqual(lookup.match_show_film(self.cfg, [wrong], 87 * 60), (None, None))
        self.assertEqual(lookup.match_show_film(self.cfg, [unknown], 69 * 60), (unknown, None))
        off = replace(self.cfg, imdb=replace(self.cfg.imdb, enabled=False))
        self.assertEqual(lookup.match_show_film(off, [end], 87 * 60), (end, None))   # no IMDb: not confirmed

    def test_imdb_when_tmdb_knows_nothing(self):
        imdb.build_index(imdb.index_path(self.cfg.cache_dir), fake_files)

        def fetch(url, data, headers, timeout):
            return json.dumps({"results": []}).encode()
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        found = lookup.find_movie(cfg, "The Thing", 109 * 60, fetch)
        self.assertEqual((found.year, found.source), (1982, "IMDb"))
        self.assertEqual(lookup.imdb_kind(cfg, "Neon Genesis Evangelion")[0], "tv")

    def test_imdb_can_be_switched_off(self):
        imdb.build_index(imdb.index_path(self.cfg.cache_dir), fake_files)
        cfg = replace(self.cfg, imdb=replace(self.cfg.imdb, enabled=False))
        self.assertIsNone(lookup.find_movie(cfg, "The Thing", 109 * 60))
        self.assertEqual(lookup.imdb_kind(cfg, "The Thing"), ("", ""))


if __name__ == "__main__":
    unittest.main()
