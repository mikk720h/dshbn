import tempfile
import unittest
from pathlib import Path

from discrip.naming import (clean_label, edition_label, format_name, id_tag, movie_name, movie_path,
                            plan_movie_outputs, safe_name, strip_id, unique_path)
from tests.helpers import make_title


class CleanLabelTests(unittest.TestCase):
    def test_labels(self):
        cases = {
            "THE_MATRIX": "The Matrix",
            "ALIEN_WW": "Alien",
            "ROCKY_II_DISC1": "Rocky II",
            "STAR_WARS_EPISODE_IV_BD": "Star Wars Episode IV",
            "LORD_OF_THE_RINGS_D2": "Lord of the Rings",
            "JAGTEN_NORDIC": "Jagten",
            "Some Mixed Case": "Some Mixed Case",
            "": "",
        }
        for label, want in cases.items():
            self.assertEqual(clean_label(label), want, label)


class SafeNameTests(unittest.TestCase):
    def test_plan_cases(self):
        self.assertEqual(safe_name("Mission: Impossible"), "Mission - Impossible")
        self.assertEqual(safe_name("What If...?"), "What If")
        self.assertEqual(safe_name("AC/DC"), "AC-DC")
        self.assertEqual(safe_name("Name ending."), "Name ending")
        self.assertEqual(safe_name("Trailing space "), "Trailing space")
        self.assertEqual(safe_name("CON"), "_CON")
        self.assertEqual(safe_name("nul.mkv"), "_nul.mkv")
        self.assertEqual(safe_name('Say "Hi" <now> | ok*'), "Say 'Hi' now ok")
        self.assertEqual(safe_name("..."), "Untitled")

    def test_unicode_kept(self):
        self.assertEqual(safe_name("Blinkende Lygter: Æblegrød på Ø"), "Blinkende Lygter - Æblegrød på Ø")


class FormatTests(unittest.TestCase):
    def test_year_dropped_when_unknown(self):
        self.assertEqual(format_name("{title} ({year})", "Alien", 1979), "Alien (1979)")
        self.assertEqual(format_name("{title} ({year})", "Alien", None), "Alien")
        self.assertEqual(format_name("{title} [{year}]", "Alien", ""), "Alien")

    def test_movie_name_priority(self):
        t = "{title} ({year})"
        self.assertEqual(movie_name(t, label="THE_MATRIX")[0], "The Matrix")
        self.assertEqual(movie_name(t, db_name="Alien", db_year=1979, label="ALIEN_WW")[0], "Alien (1979)")
        self.assertEqual(movie_name(t, override="Alien (1979)", db_name="X", db_year=2000)[0], "Alien (1979)")
        self.assertEqual(movie_name(t, override="Jagten", db_name="X", db_year=2000)[0], "Jagten")
        self.assertEqual(movie_name(t, override="Jagten", year_override=2012)[0], "Jagten (2012)")

    def test_paths(self):
        self.assertEqual(movie_path(Path("/m"), "Mission: Impossible (1996)", "mkv"),
                         Path("/m/Mission - Impossible (1996)/Mission - Impossible (1996).mkv"))
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "X.mkv"
            self.assertEqual(unique_path(p), p)
            p.write_text("")
            self.assertEqual(unique_path(p), Path(d) / "X - 2.mkv")

    def test_editions(self):
        self.assertEqual(edition_label("Alien 1979 Theatrical Release", "Alien", 1979), "Theatrical Release")
        self.assertEqual(edition_label("Alien Director's Cut", "Alien", 1979), "Director's Cut")
        t1, t2 = make_title(1, 7000), make_title(2, 6900)
        out = plan_movie_outputs(Path("/m"), "Alien (1979)", "mkv", [t1, t2], {1: "Theatrical Release"})
        self.assertEqual([p.name for _, p in out], ["Alien (1979) - Theatrical Release.mkv", "Alien (1979) - title 2.mkv"])
        self.assertEqual({p.parent for _, p in out}, {Path("/m/Alien (1979)")})



class FolderIdTests(unittest.TestCase):
    def test_tags(self):
        self.assertEqual(id_tag("jellyfin", 348), " [tmdbid-348]")
        self.assertEqual(id_tag("plex", 348), " {tmdb-348}")
        self.assertEqual((id_tag("none", 348), id_tag("jellyfin", None)), ("", ""))
        self.assertEqual(id_tag("jellyfin", 348, "tt0078748"), " [imdbid-tt0078748] [tmdbid-348]")
        self.assertEqual(id_tag("plex", 348, "tt0078748"), " {imdb-tt0078748} {tmdb-348}")
        self.assertEqual(id_tag("jellyfin", None, "tt0078748"), " [imdbid-tt0078748]")
        self.assertEqual(id_tag("none", 348, "tt0078748"), "")
        for name in ("Alien (1979) [tmdbid-348]", "Alien (1979) {tmdb-348}", "Alien (1979)",
                     "Alien (1979) [imdbid-tt0078748] [tmdbid-348]", "Alien (1979) {imdb-tt0078748} {tmdb-348}"):
            self.assertEqual(strip_id(name), "Alien (1979)")

    def test_folder_gets_the_tag_file_does_not(self):
        out = plan_movie_outputs(Path("M"), "Alien (1979)", "mkv", [make_title(0, 7000)], {}, " [tmdbid-348]")
        self.assertEqual(out[0][1], Path("M") / "Alien (1979) [tmdbid-348]" / "Alien (1979).mkv")


class FilmImdbIdTests(unittest.TestCase):
    def cfg(self, key="", style="jellyfin"):
        from types import SimpleNamespace as NS
        return NS(behavior=NS(folder_ids=style), tmdb=NS(api_key=key), imdb=NS(enabled=True), cache_dir=Path("."))

    def test_from_tmdb(self):
        from discrip.pipeline import film_imdb_id
        seen = []

        def fetch(url, *a):
            seen.append(url)
            return '{"imdb_id": "tt0078748"}'
        self.assertEqual(film_imdb_id(self.cfg("KEY"), "Alien", 1979, 348, fetch), "tt0078748")
        self.assertIn("/movie/348/external_ids", seen[0])

    def test_from_imdb_files_needs_the_same_year(self):
        from unittest import mock
        from discrip import imdb, pipeline
        hits = [imdb.ImdbTitle("tt9999999", "movie", "Alien", 2025, 100, 50),
                imdb.ImdbTitle("tt0078748", "movie", "Alien", 1979, 117, 900000)]
        with mock.patch.object(imdb, "search", return_value=hits):
            self.assertEqual(pipeline.film_imdb_id(self.cfg(), "Alien", 1979, None), "tt0078748")
            self.assertEqual(pipeline.film_imdb_id(self.cfg(), "Alien", 1990, None), "")
            self.assertEqual(pipeline.film_imdb_id(self.cfg(), "Alien", None, None), "")
            self.assertEqual(pipeline.film_imdb_id(self.cfg(style="none"), "Alien", 1979, None), "")


class LabelInitialsTests(unittest.TestCase):
    def test_initials_or_words(self):
        from discrip.naming import label_initials
        self.assertEqual(label_initials("JD_MTM_EURO"), "JDMTM")       # EURO: a region, not a word of the title
        self.assertEqual(label_initials("LOTR_FOTR_DISC1"), "LOTRFOTR")
        self.assertEqual(clean_label("STORMVARSEL_SCN"), "Stormvarsel")   # SCN: Scandinavian
        for words in ("THE_MATRIX", "ALIEN", "HEROES", "UP", "STAR_WARS_1977", ""):
            self.assertEqual(label_initials(words), "", words)


if __name__ == "__main__":
    unittest.main()
