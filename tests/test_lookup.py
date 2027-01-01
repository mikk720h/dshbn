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
    "tt0721110\ttvEpisode\tUnaired Pilot\tUnaired Pilot\t0\t1995\t\\N\t24\tAnimation",
    "tt0721111\ttvEpisode\tAngel Attack\tShito, Shuurai\t0\t1995\t\\N\t24\tAnimation",
    "tt0721112\ttvEpisode\tEpisode #1.2\tEpisode #1.2\t0\t1995\t\\N\t24\tAnimation",
    "tt0721113\ttvEpisode\tTake care of yourself\tTake care of yourself\t0\t1995\t\\N\t24\tAnimation",
    "tt5555555\ttvSeries\tObscure Show\tObscure Show\t0\t2001\t2002\t30\tDrama",
    "tt5555556\ttvEpisode\tPilot\tPilot\t0\t2001\t\\N\t30\tDrama",
    "tt2461736\ttvSpecial\tJeff Dunham: Minding the Monsters\tJeff Dunham: Minding the Monsters\t0\t2012\t\\N\t80\tComedy",
    "tt1143143\ttvSpecial\tJeff Dunham: Spark of Insanity\tJeff Dunham: Spark of Insanity\t0\t2007\t\\N\t80\tComedy",
    "tt7777777\tvideo\tJust Don't Mess The Machine\tJust Don't Mess The Machine\t0\t2003\t\\N\t131\tAction",
]
BASICS += ["tt0079817\tmovie\tRocky II\tRocky II\t0\t1979\t\\N\t119\tDrama",
           "tt0114746\tmovie\tTwelve Monkeys\tTwelve Monkeys\t0\t1995\t\\N\t129\tSciFi"]
RATINGS = ["tconst\taverageRating\tnumVotes", "tt0084787\t8.2\t480000", "tt0905372\t6.2\t140000",
           "tt0169858\t8.1\t60000", "tt0112159\t8.5\t90000", "tt5555555\t5.0\t12",
           "tt2461736\t7.3\t3100", "tt7777777\t4.0\t40"]
EPISODES = ["tconst\tparentTconst\tseasonNumber\tepisodeNumber",
            "tt0721110\ttt0112159\t1\t0",            # IMDb's "episode 0" (an unaired pilot): not a real episode
            "tt0721111\ttt0112159\t1\t1", "tt0721112\ttt0112159\t1\t2", "tt0721113\ttt0112159\t1\t3",
            "tt5555556\ttt5555555\t1\t1"]


def gz(lines):
    return gzip.compress(("\n".join(lines) + "\n").encode("utf-8"))


def fake_files(url):
    return gz(BASICS if "basics" in url else EPISODES if "episode" in url else RATINGS)


class NumbersInTitlesTests(unittest.TestCase):
    """'Rocky 2' is 'Rocky II': a title's number is matched however it is written."""

    def test_other_ways_to_write_it(self):
        self.assertEqual(imdb.other_numbers("Rocky 2"), ["Rocky II", "Rocky Two"])
        self.assertIn("ROCKY II", imdb.other_numbers("ROCKY_2"))
        self.assertIn("Rocky II", imdb.other_numbers("Rocky2"))
        self.assertIn("The Godfather Part 2", imdb.other_numbers("The Godfather Part II"))
        self.assertEqual(imdb.other_numbers("Twelve Monkeys"), ["12 Monkeys"])       # no title begins with XII
        for title in ("Alien", "V for Vendetta", "I, Robot", "1984", "Se7en", ""):
            self.assertEqual(imdb.other_numbers(title), [], title)

    def test_same_title(self):
        self.assertTrue(imdb.same_title("Two Broke Girls", "2 Broke Girls"))
        self.assertTrue(imdb.same_title("Rocky II", "Rocky 2"))
        self.assertFalse(imdb.same_title("Rocky II", "Rocky III"))
        self.assertFalse(imdb.same_title("Rocky", "Rocky II"))
        self.assertFalse(imdb.same_title("", ""))

    def test_film_found_on_imdb_and_tmdb(self):
        cfg = make_config(Path(tempfile.mkdtemp()))
        imdb.build_index(imdb.index_path(cfg.cache_dir), fake_files)
        cfg = replace(cfg, imdb=replace(cfg.imdb, enabled=True), tmdb=replace(cfg.tmdb, api_key=""))
        film = lookup.find_movie(cfg, "Rocky 2", 119 * 60)
        self.assertEqual((film.name, film.year), ("Rocky II", 1979))
        self.assertEqual(lookup.find_movie(cfg, "12 Monkeys", 129 * 60).name, "Twelve Monkeys")
        self.assertIsNone(lookup.find_movie(cfg, "Rocky 2", 60 * 60))              # the length still has to fit

        def tmdb(url, *_):
            if "/search/movie" in url:
                return json.dumps({"results": [{"id": 1367, "title": "Rocky II", "release_date": "1979-06-15"}]})
            return json.dumps({"runtime": 119})
        cfg = replace(cfg, imdb=replace(cfg.imdb, enabled=False), tmdb=replace(cfg.tmdb, api_key="k"))
        self.assertEqual(lookup.find_movie(cfg, "Rocky 2", 119 * 60, tmdb).name, "Rocky II")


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

    def test_episode_titles_as_imdb_writes_them(self):
        self.assertTrue(imdb.has_episodes(self.cache))
        name, titles = imdb.episode_titles(self.cache, "Neon Genesis Evangelion", 1, 1995)
        self.assertEqual(name, "Neon Genesis Evangelion")
        self.assertEqual(titles, {1: "Shito, Shuurai", 3: "Take care of yourself"})   # "Episode #1.2": no title
        every = imdb.every_episode(self.cache, "Neon Genesis Evangelion", 1995)
        self.assertEqual({n for s, n in every if s == 1 and n}, set(titles))
        self.assertEqual(imdb.every_episode(self.cache, "Neon Genesis Evangelion", 1980), {})
        _, english = imdb.episode_titles(self.cache, "Neon Genesis Evangelion", 1, style="english")
        self.assertEqual(english, {1: "Angel Attack", 3: "Take care of yourself"})
        _, both = imdb.episode_titles(self.cache, "Neon Genesis Evangelion", 1, style="both")
        self.assertEqual(both, {1: "Shito, Shuurai (Angel Attack)", 3: "Take care of yourself"})   # once when the same
        self.assertEqual(imdb.episode_title("Take care of yourself", "Take Care of Yourself", "both"),
                         "Take care of yourself")
        self.assertEqual(imdb.style_for("imdb-both"), "both")
        self.assertEqual(imdb.episode_titles(self.cache, "Neon Genesis Evangelion", 2), ("", {}))
        self.assertEqual(imdb.episode_titles(self.cache, "Obscure Show", 1), ("", {}))   # too few votes: not kept
        self.assertEqual(imdb.episode_titles(self.cache, "Neon Genesis Evangelion", 1, 2010), ("", {}))

    def test_old_index_without_episodes_is_built_again(self):
        import sqlite3
        db = sqlite3.connect(imdb.index_path(self.cache))
        db.execute("DROP TABLE episodes")
        db.commit()
        db.close()
        self.assertFalse(imdb.has_episodes(self.cache))
        self.assertTrue(imdb.ensure_index(self.cache, background=False, fetch=fake_files))
        self.assertTrue(imdb.has_episodes(self.cache))

    def test_tv_specials_and_videos_found_by_initials(self):
        hit = imdb.search(self.cache, "Jeff Dunham: Minding the Monsters")[0]
        self.assertEqual((hit.kind, hit.year, hit.minutes), ("movie", 2012, 80))     # a tvSpecial counts as a film
        self.assertEqual([t.imdb_id for t in imdb.by_initials(self.cache, "JDMTM", 80)], ["tt2461736"])  # not the 131 min one
        self.assertEqual([t.imdb_id for t in imdb.by_initials(self.cache, "JDMTM", 130)], ["tt7777777"])
        self.assertEqual(imdb.by_initials(self.cache, "JDSOI", 40), [])               # wrong length
        self.assertIn("LOTRFOTR", imdb.initials("The Lord of the Rings: The Fellowship of the Ring"))

    def test_index_of_an_older_version_is_built_again(self):
        import sqlite3
        self.assertEqual(imdb.index_version(self.cache), imdb.INDEX_VERSION)
        db = sqlite3.connect(imdb.index_path(self.cache))
        db.execute("DROP TABLE meta")
        db.commit()
        db.close()
        self.assertEqual(imdb.index_version(self.cache), 1)
        self.assertTrue(imdb.ensure_index(self.cache, background=False, fetch=fake_files))
        self.assertEqual(imdb.index_version(self.cache), imdb.INDEX_VERSION)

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

    def test_disc_label_of_initials(self):
        from types import SimpleNamespace as NS
        from discrip.pipeline import backup_name
        imdb.build_index(imdb.index_path(self.cfg.cache_dir), fake_files)
        pick = NS(titles=[NS(duration=80 * 60 + 4)])
        found = backup_name(self.cfg, NS(label="JD_MTM_EURO"), pick)
        self.assertEqual((found.name, found.year), ("Jeff Dunham: Minding the Monsters", 2012))
        self.assertIsNone(backup_name(self.cfg, NS(label="JD_MTM_EURO"), NS(titles=[NS(duration=45 * 60)])))
        self.assertIsNone(backup_name(self.cfg, NS(label="QX_ZZZ"), pick))

    def test_wrong_film_list_and_rename(self):
        from types import SimpleNamespace as NS
        from discrip import pipeline
        imdb.build_index(imdb.index_path(self.cfg.cache_dir), fake_files)
        found = pipeline.film_candidates(self.cfg, "Jeff Dunham: Minding the Monsters")
        self.assertEqual([(c["name"], c.get("imdb"), c.get("mark")) for c in found],
                         [("Jeff Dunham: Minding the Monsters", "tt2461736", None)])   # IMDb's; the typed name is the same
        typed = pipeline.film_candidates(self.cfg, "My Home Video (2020)")
        self.assertEqual([(c["name"], c["year"], c["mark"]) for c in typed], [("My Home Video", 2020, "typed")])
        out = Path(self.cfg.paths.output_dir)
        old = out / "Jd Mtm Euro" / "Jd Mtm Euro.mkv"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"x")
        job = NS(dst=str(old), label="Jd Mtm Euro", status="done", kind="movie", place={})
        queue = NS(update=lambda j, **kw: [setattr(j, k, v) for k, v in kw.items()])
        pipeline.rename_film(self.cfg, queue, job, "Jd Mtm Euro", found[0])
        self.assertEqual(Path(job.dst).parent.name, "Jeff Dunham - Minding the Monsters (2012) [imdbid-tt2461736]")
        self.assertEqual(Path(job.dst).name, "Jeff Dunham - Minding the Monsters (2012).mkv")
        self.assertTrue(Path(job.dst).is_file())
        self.assertFalse(old.parent.exists())                                     # the old folder is gone

    def test_wrong_film_is_remembered_for_the_disc(self):
        from types import SimpleNamespace as NS
        from discrip import pipeline
        from discrip.titlepick import KnownDiscs
        known = KnownDiscs(self.cfg.state_dir / "known_discs.json")
        job = NS(disc_key="F5321B71584177A3DF3E4FE06A110B22", title_key="|5685")
        pipeline.remember_film(self.cfg, job, {"name": "Flagermusen", "year": 1966})
        entry = known.get("F5321B71584177A3DF3E4FE06A110B22", "STORMVARSEL_SCN")
        self.assertEqual((entry["name"], entry["year"], entry["titles"]),
                         ("Flagermusen", 1966, [{"source_file": "", "duration": 5685}]))
        known.put(None, "TWO_FILMS", {"name": "A", "year": 1990, "titles": [{"source_file": "1", "duration": 10}],
                                      "films": [{"source_file": "2", "duration": 20, "name": "", "year": None}]})
        pipeline.remember_film(self.cfg, NS(disc_key="label:TWO_FILMS", title_key="2|20"), {"name": "B", "year": 1991})
        entry = known.get(None, "TWO_FILMS")
        self.assertEqual((entry["name"], entry["films"][0]["name"], entry["label"]), ("A", "B", "TWO_FILMS"))

    def test_danish_adult_film_by_its_danish_name(self):
        """I_JOMFRUENS_TEGN: TMDB marks the film "adult" (left out of a normal search) and calls it
        'Danish Pastries'; it is found anyway and named by its Danish original title."""
        from discrip import series
        film = {"id": 24937, "title": "Danish Pastries", "original_title": "I Jomfruens tegn",
                "original_language": "da", "release_date": "1973-07-23", "adult": True, "popularity": 1}

        def fetch(url, data, headers, timeout):
            if "/search/movie" in url:
                return json.dumps({"results": [film] if "include_adult=true" in url else []}).encode()
            return json.dumps({"runtime": 92}).encode()
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        found = lookup.find_movie(cfg, "I Jomfruens Tegn", 88 * 60, fetch)
        self.assertEqual((found.name, found.year), ("I Jomfruens tegn", 1973))
        listed = series.tmdb_candidates("k", "movie", "I Jomfruens tegn", fetch, langs=["dan", "eng"])
        self.assertEqual((listed[0]["name"], listed[0]["original"]), ("I Jomfruens tegn", "Danish Pastries"))
        self.assertEqual(series.tmdb_search("k", "movie", "I Jomfruens tegn", 1973, fetch)["id"], 24937)
        self.assertEqual(series.local_name("Akira", "アキラ", "ja", ["dan", "eng"]), "Akira")
        self.assertEqual(series.local_name("Danish Pastries", "I Jomfruens tegn", "da", []), "Danish Pastries")

    def test_names_are_never_japanese(self):
        """Japanese among the languages (for anime audio) named a film ドラゴンボールZ 復活の「F」: a film goes
        by its English title, whatever your languages; only a Danish film keeps its own."""
        from discrip import series
        english, japanese = "Dragon Ball Z: Resurrection 'F'", "ドラゴンボールZ 復活の「F」"
        film = {"id": 303857, "title": english, "original_title": japanese, "original_language": "ja",
                "release_date": "2015-04-18", "popularity": 9}
        untranslated = {**film, "title": japanese}

        def tmdb(record):
            def fetch(url, data=None, headers=None, timeout=None):
                if "/alternative_titles" in url:
                    return json.dumps({"titles": [{"iso_3166_1": "JP", "title": japanese},
                                                  {"iso_3166_1": "FR", "title": "La Résurrection de F"},
                                                  {"iso_3166_1": "US", "title": english}]}).encode()
                if "/search/" in url:
                    return json.dumps({"results": [record]}).encode()
                if "/find/" in url:
                    return json.dumps({"movie_results": [record]}).encode()
                return json.dumps({**record, "runtime": 94}).encode()
            return fetch
        langs = ["dan", "eng", "jpn"]
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"),
                      languages=replace(self.cfg.languages, audio=langs, subtitles=["dan", "eng"]))
        self.assertEqual(lookup.find_movie(cfg, "Dragon Ball Z Resurrection F", 94 * 60, tmdb(film)).name, english)
        for record in (film, untranslated):           # TMDB without an English title: one of its other titles
            with self.subTest(title=record["title"]):
                fetch = tmdb(record)
                self.assertEqual(series.tmdb_candidates("k", "movie", "Dragon Ball", fetch, langs=langs)[0]["name"], english)
                self.assertEqual(series.tmdb_by_imdb("k", "movie", "tt3819668", fetch, langs)[0]["name"], english)
                self.assertEqual(series.readable_name("k", "movie", japanese, 2015, langs, fetch), english)
        self.assertEqual(series.readable_name("k", "movie", "Blinkende lygter", 2000, langs, tmdb(film)), "Blinkende lygter")
        self.assertEqual(series.local_name("Flickering Lights", "Blinkende lygter", "da", langs), "Blinkende lygter")
        self.assertEqual(series.local_name("Let the Right One In", "Låt den rätte komma in", "sv", ["swe"]),
                         "Let the Right One In")

    def test_imdb_when_tmdb_knows_nothing(self):
        imdb.build_index(imdb.index_path(self.cfg.cache_dir), fake_files)

        def fetch(url, data, headers, timeout):
            return json.dumps({"results": []}).encode()
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        found = lookup.find_movie(cfg, "The Thing", 109 * 60, fetch)
        self.assertEqual((found.year, found.source), (1982, "IMDb"))
        self.assertEqual(lookup.imdb_kind(cfg, "Neon Genesis Evangelion")[0], "tv")

    def test_episode_titles_from_imdb_over_thediscdb(self):
        from discrip import series
        from tests.helpers import make_title
        imdb.build_index(imdb.index_path(self.cfg.cache_dir), fake_files)
        cfg = replace(self.cfg, series=replace(self.cfg.series, episode_titles="imdb"))
        s = series.Session("Neon Genesis Evangelion", 1, year=1995)
        self.assertTrue(series.fill_titles(s, cfg))
        self.assertEqual(s.titles_source, "imdb")
        mk = lambda n, title="", src="": series.EpisodePlan(make_title(n, 1440), True, 1, n, title, title_from=src)
        e1, e2, e3, typed = mk(1, "Angel Attack", "thediscdb"), mk(2, "The Beast", "thediscdb"), mk(3), \
            mk(3, "My own", "user")
        series.apply_known_titles([e1, e2, e3, typed], s)
        self.assertEqual((e1.episode_title, e1.title_from), ("Shito, Shuurai", "imdb"))
        self.assertEqual(e2.episode_title, "The Beast")            # IMDb has no title: TheDiscDB's stays
        self.assertEqual(e3.episode_title, "Take care of yourself")   # no other original title on IMDb
        cfg_en = replace(cfg, series=replace(cfg.series, episode_titles="imdb-english"))
        self.assertTrue(series.fill_titles(s, cfg_en))              # the choice changed: looked up again
        self.assertEqual((s.titles_source, s.episode_titles["1"]), ("imdb-english", "Angel Attack"))
        self.assertEqual(typed.episode_title, "My own")             # typed by you: always stays
        double = series.EpisodePlan(make_title(9, 2880), True, 1, 1, episode_last=3)
        series.apply_known_titles([double], s)
        self.assertEqual(double.episode_title, "Angel Attack")       # (English now) E2 has no title: not "a / / c"
        # the default: TheDiscDB's titles stay, IMDb is not asked
        s2 = series.Session("Neon Genesis Evangelion", 1)
        self.assertFalse(series.fill_titles(s2, self.cfg))          # no TMDB key either
        self.assertEqual(s2.episode_titles, {})

    def test_imdb_can_be_switched_off(self):
        imdb.build_index(imdb.index_path(self.cfg.cache_dir), fake_files)
        cfg = replace(self.cfg, imdb=replace(self.cfg.imdb, enabled=False))
        self.assertIsNone(lookup.find_movie(cfg, "The Thing", 109 * 60))
        self.assertEqual(lookup.imdb_kind(cfg, "The Thing"), ("", ""))



class NameKeyTests(unittest.TestCase):
    def test_dc_showcase_names(self):
        self.assertIn(imdb.key("Batman Death in the Family"), imdb.keys("DC Showcase - Batman: Death in the Family"))
        self.assertIn(imdb.key("Adam Strange"), imdb.keys("DC Showcase: Adam Strange"))


if __name__ == "__main__":
    unittest.main()
