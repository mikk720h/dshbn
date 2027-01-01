import json
import tempfile
import unittest
from pathlib import Path

from discrip import series
from discrip.config import SeriesConfig
from discrip.series import (EpisodePlan, Session, SessionStore, detect_mode, episode_name, episode_path,
                            plan_episodes, tmdb_fill_titles)
from discrip.thediscdb import DbDisc, DbTitle
from tests.helpers import make_config, make_disc, make_title

SC = SeriesConfig()


def series_disc(label="MATADOR_S1_D1"):
    """4 episodes (playlists 1-4), a 'play all' (5), two extras, a duplicate, a trailer."""
    eps = [make_title(i, d, source=f"0000{i + 1}.mpls", segments=[10 * (i + 1), 10 * (i + 1) + 1])
           for i, d in enumerate([2650, 2700, 2580, 2720])]
    play_all = make_title(4, sum(t.duration for t in eps), source="00005.mpls",
                          segments=[s for t in eps for s in t.segments])
    extras = [make_title(5, 600, chapters=1, source="00006.mpls", segments=[90]),
              make_title(6, 420, chapters=1, source="00007.mpls", segments=[91])]
    dup = make_title(7, 2650, source="00008.mpls", segments=[10, 11])
    trailer = make_title(8, 40, chapters=1, source="00009.mpls", segments=[99])
    return make_disc(eps + [play_all] + extras + [dup, trailer], label)


class DetectTests(unittest.TestCase):
    def test_series_guess_needs_confirm(self):
        g = detect_mode(series_disc(), None, SC)
        self.assertEqual((g.mode, g.confirm), ("series", True))

    def test_session_active_no_confirm(self):
        self.assertFalse(detect_mode(series_disc(), None, SC, session_active=True).confirm)

    def test_movie_disc(self):
        disc = make_disc([make_title(0, 7200), make_title(1, 600)])
        self.assertEqual(detect_mode(disc, None, SC).mode, "movie")

    def test_db_and_flag_win(self):
        self.assertEqual(detect_mode(series_disc(), DbDisc("H", "X", 2000, "Movie"), SC).mode, "movie")
        disc = make_disc([make_title(0, 7200)])
        self.assertEqual(detect_mode(disc, DbDisc("H", "X", 2000, "Series"), SC).mode, "series")
        self.assertEqual(detect_mode(series_disc(), None, SC, "movie").mode, "movie")


class PlanTests(unittest.TestCase):
    def test_dvd_episodes_with_the_same_cell_map_are_not_duplicates(self):
        # a DVD numbers each title's own cells: four different episodes all say "1-9,10" (here 1,2)
        eps = [make_title(i, d, source="", segments=[1, 2]) for i, d in enumerate([2530, 2550, 2504, 2465])]
        copy = make_title(4, 2531, source="", segments=[1, 2], size=eps[0].size_bytes)   # the same video as 0
        plans, _ = plan_episodes(make_disc(eps + [copy], "SHOW_D2"), SC, 1, 5)
        self.assertEqual([p.code for p in series.included_episodes(plans)], ["S01E05", "S01E06", "S01E07", "S01E08"])
        self.assertEqual([p.note for p in plans if p.title.id == 4], ["skipped: duplicate of 0"])

    def test_two_episodes_of_the_same_length_are_both_kept(self):
        # same cell map, same length to the second, but a different size: two episodes, not a copy
        a = make_title(0, 2530, source="", segments=[1, 2], size=1_883_561_984)
        b = make_title(1, 2530, source="", segments=[1, 2], size=1_901_297_664)
        plans, _ = plan_episodes(make_disc([a, b], "SHOW_D3"), SC, 1, 1)
        self.assertEqual([p.code for p in series.included_episodes(plans)], ["S01E01", "S01E02"])

    def test_left_out_titles_of_an_episodes_length_are_flagged(self):
        ep = make_title(0, 2530, source="", segments=[1, 2])
        copy = make_title(1, 2531, source="", segments=[1, 2], size=ep.size_bytes)   # a real copy
        missed = make_title(2, 2465, source="", segments=[1, 2])      # 41 min: wrongly left out
        bonus = make_title(3, 600, source="", segments=[5, 6])        # 10 min: an extra, fine
        plans = [EpisodePlan(ep, True, 1, 5),
                 EpisodePlan(copy, False, 1, kind="extra", note="skipped: duplicate of 0"),
                 EpisodePlan(missed, False, 1, kind="extra", note="skipped: duplicate of 0"),
                 EpisodePlan(bonus, False, 1, kind="extra", note="extra")]
        twin = make_title(4, 2530, source="", segments=[1, 2], size=ep.size_bytes + 4096)   # same length,
        plans.append(EpisodePlan(twin, False, 1, kind="extra", note="skipped: duplicate of 0"))  # other size
        odd = series.left_out_episodes(plans, [43, 44, 42, 41, 43])
        self.assertEqual([p.title.id for p in odd], [2, 4])
        self.assertIn("check: 41 min is an episode's length on TMDB", plans[2].note)
        self.assertEqual(series.left_out_episodes(plans, []), [])     # no TMDB lengths: nothing to check

    def test_heuristic_plan(self):
        plans, source = plan_episodes(series_disc(), SC, 1, 1)
        self.assertEqual(source, "heuristic")
        eps = series.included_episodes(plans)
        self.assertEqual([(p.title.id, p.code) for p in eps], [(0, "S01E01"), (1, "S01E02"), (2, "S01E03"), (3, "S01E04")])
        notes = {p.title.id: p.note for p in plans}
        self.assertEqual(notes[4], "skipped: play all")
        self.assertEqual(notes[7], "skipped: duplicate of 0")
        self.assertEqual(notes[5], "extra (short)")
        self.assertNotIn(8, notes)  # 40 s trailer not even listed
        self.assertFalse(any(p.include for p in plans if p.kind == "extra"))

    def test_rip_extras(self):
        plans, _ = plan_episodes(series_disc(), SeriesConfig(rip_extras=True), 1, 1)
        self.assertEqual(sorted(p.title.id for p in plans if p.include and p.kind == "extra"), [5, 6])

    def test_thediscdb_fixes_out_of_order_disc(self):
        disc = series_disc()
        # On this disc playlist 00001 is really episode 3, 00003 is episode 1
        order = {"00001.mpls": 3, "00002.mpls": 2, "00003.mpls": 1, "00004.mpls": 4}
        db = DbDisc("H", "Matador", 1978, "Series", titles=[
            DbTitle(i, src, disc.titles[i].duration, 0, f"Episode {n}", "Episode", season=1, episode=n)
            for i, (src, n) in enumerate(order.items())
        ] + [DbTitle(9, "00006.mpls", 600, 0, "Making of", "Extra", season=1)])
        plans, source = plan_episodes(disc, SC, 1, 1, db)
        self.assertEqual(source, "thediscdb")
        eps = series.included_episodes(plans)
        self.assertEqual([(p.title.source_file, p.code, p.episode_title) for p in eps],
                         [("00003.mpls", "S01E01", "Episode 1"), ("00002.mpls", "S01E02", "Episode 2"),
                          ("00001.mpls", "S01E03", "Episode 3"), ("00004.mpls", "S01E04", "Episode 4")])
        extra = next(p for p in plans if p.kind == "extra")
        self.assertEqual((extra.episode_title, extra.include), ("Making of", False))

    def test_review_edits_fix_out_of_order_without_db(self):
        plans, _ = plan_episodes(series_disc(), SC, 1, 1)
        series.move(plans, 2, 1, 1)                 # title 2 is really the first episode
        eps = series.included_episodes(plans)
        self.assertEqual([(p.title.id, p.episode) for p in eps], [(2, 1), (0, 2), (1, 3), (3, 4)])
        series.toggle(plans, 3, 1)                  # untick the last one
        self.assertEqual([p.title.id for p in series.included_episodes(plans)], [2, 0, 1])
        series.set_title(plans, 2, "Pilot")
        self.assertEqual(plans[0].episode_title, "Pilot")
        series.set_episode(plans, 0, 1)             # clash with title 2
        self.assertTrue(series.validate_plan(plans))


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SessionStore(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_numbering_continues_across_discs_and_restarts(self):
        s = self.store.start("Matador", 1)
        plans, _ = plan_episodes(series_disc("MATADOR_D1"), SC, s.season, s.next_episode)
        s.record_disc("HASH1", "MATADOR_D1", [p.episode for p in series.included_episodes(plans)])
        self.store.save(s)
        # "restart": load from disk
        s2 = SessionStore(Path(self.tmp.name)).active()
        self.assertEqual(s2.next_episode, 5)
        plans2, _ = plan_episodes(series_disc("MATADOR_D2"), SC, s2.season, s2.next_episode)
        self.assertEqual([p.code for p in series.included_episodes(plans2)], ["S01E05", "S01E06", "S01E07", "S01E08"])

    def test_same_disc_twice(self):
        s = self.store.start("Matador", 1)
        s.record_disc("HASH1", "MATADOR_D1", [1, 2, 3, 4])
        self.store.save(s)
        self.assertTrue(self.store.active().has_disc("HASH1"))
        self.assertFalse(self.store.active().has_disc("HASH2"))

    def test_episode_codes_in_file_names(self):
        self.assertEqual(series.file_episodes("S1.E4 ∙ Shindig.mkv"), (1, [4]))
        self.assertEqual(series.file_episodes("Firefly - S01E01-E02 Serenity.mkv"), (1, [1, 2]))
        self.assertEqual(series.file_episodes("Firefly 1x04.mp4"), (1, [4]))
        self.assertEqual(series.file_episodes("S1.E0-E1 ∙ Serenity.mkv"), (1, [0, 1]))
        self.assertIsNone(series.file_episodes("Spider-Man 2002.mkv"))
        self.assertIsNone(series.file_episodes("Season 01.nfo"))

    def test_missing_episodes_from_the_library(self):
        cfg = make_config(Path(self.tmp.name))
        s = self.store.start("Firefly", 1)
        s.episode_titles = {str(n): f"Title {n}" for n in range(1, 15)}
        s.episode_titles["4"] = "Shindig"
        s.record_disc("D1", "FIREFLYUS_D1", [1, 2, 3, 4])
        folder = series.show_dir(cfg, "Firefly")
        folder.mkdir(parents=True)
        for n in [1, 2, 3, *range(5, 15)]:
            (folder / f"S1.E{n} ∙ Title {n}.mkv").write_bytes(b"x")
        (folder / "S1.E4 ∙ Shindig.incomplete.mkv").write_bytes(b"x")     # not finished: not in the library
        (folder / "S2.E4 ∙ Other season.mkv").write_bytes(b"x")
        self.assertEqual(series.season_length(s), 14)
        self.assertEqual(series.missing_episodes(cfg, s), [4])
        self.assertEqual(series.missing_episodes(cfg, s, {4}), [])       # ripped, waiting to be encoded
        self.assertEqual(series.episode_label(s, 4), "E04 Shindig")
        self.assertEqual(series.disc_with(s, 4), "FIREFLYUS_D1")
        self.assertEqual(series.disc_with(s, 9), "")

    def test_manual_start_episode_and_end(self):
        s = self.store.start("Matador", 2, first_episode=5)
        self.assertEqual(s.next_episode, 5)
        self.assertEqual(self.store.end().show, "Matador")
        self.assertIsNone(self.store.active())
        self.assertEqual(self.store.start("Matador", 2).next_episode, 5)  # resumes the saved session


class NamingTests(unittest.TestCase):
    def test_names(self):
        t = "{show} - S{season:02}E{episode:02} - {episode_title}"
        self.assertEqual(episode_name(t, "Matador", 1, 3, "Ud i den blå luft"), "Matador - S01E03 - Ud i den blå luft")
        self.assertEqual(episode_name(t, "Matador", 1, 3, ""), "Matador - S01E03")
        self.assertEqual(episode_name(t, "Matador", 1, 1, "Part One & Part Two", 2),
                         "Matador - S01E01-E02 - Part One & Part Two")

    def test_imdb_style(self):
        from discrip.series import IMDB_NAMING
        nge = "Neon Genesis Evangelion"
        self.assertEqual(episode_name(IMDB_NAMING, nge, 1, 1, "Shito, Shuurai"), "S1.E1 ∙ Shito, Shuurai")
        self.assertEqual(episode_name(IMDB_NAMING, nge, 1, 12, ""), "S1.E12")             # no title yet
        self.assertEqual(episode_name(IMDB_NAMING, nge, 1, 25, "A & B", 26), "S1.E25-E26 ∙ A & B")
        ep = EpisodePlan(make_title(0, 1440), True, 1, 1, "Shito, Shuurai")
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d), series={"naming": IMDB_NAMING})
            self.assertEqual(episode_path(cfg, nge, ep, "mkv").name, "S1.E1 ∙ Shito, Shuurai.mkv")

    def test_paths(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d))
            ep = EpisodePlan(make_title(0, 2600), True, 1, 3, "What If...?")
            self.assertEqual(episode_path(cfg, "Marvel: Show", ep, "mkv"),
                             Path(d) / "tv" / "Marvel - Show" / "Marvel - Show - S01E03 - What If.mkv")
            extra = EpisodePlan(make_title(5, 600, source="00006.mpls"), True, 1, kind="extra", episode_title="Making of")
            self.assertEqual(episode_path(cfg, "Show", extra, "mkv"),
                             Path(d) / "tv" / "Show" / "Season 01" / "Extras" / "Making of.mkv")
            seasons = make_config(Path(d), series={"season_folders": True})      # the old layout, on request
            self.assertEqual(episode_path(seasons, "Show", ep, "mkv"),
                             Path(d) / "tv" / "Show" / "Season 01" / "Show - S01E03 - What If.mkv")
            self.assertEqual(series.staging_dir(seasons, "Show", 1), Path(d) / "tv" / "Show" / "Season 01" / ".pending-review")
            self.assertEqual(series.staging_dir(cfg, "Show", 2), Path(d) / "tv" / "Show" / ".pending-review" / "S02")

    def test_new_show_folder_gets_year_and_id(self):
        # Jellyfin can't mix up the show with a namesake: 'Matador (1978) [tmdbid-1234]'
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d))
            ep = EpisodePlan(make_title(0, 2600), True, 1, 3, "Title")
            self.assertEqual(episode_path(cfg, "Matador", ep, "mkv", 1978, 1234),
                             Path(d) / "tv" / "Matador (1978) [tmdbid-1234]" / "Matador - S01E03 - Title.mkv")
            self.assertEqual(series.show_dir(cfg, "Matador", 1978), Path(d) / "tv" / "Matador (1978)")
            self.assertEqual(series.show_dir(cfg, "Firefly (2002)", 2002, 1437),
                             Path(d) / "tv" / "Firefly (2002) [tmdbid-1437]")
            plain = make_config(Path(d), behavior={"folder_ids": "none"})
            self.assertEqual(series.show_dir(plain, "Matador", 1978, 1234), Path(d) / "tv" / "Matador")

    def test_a_shows_existing_folder_is_kept(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d))
            (Path(d) / "tv" / "Matador").mkdir(parents=True)               # ripped before this change
            self.assertEqual(series.show_dir(cfg, "Matador", 1978, 1234), Path(d) / "tv" / "Matador")
            tagged = Path(d) / "tv" / "Firefly (2002) [tmdbid-1437]"
            tagged.mkdir()
            self.assertEqual(series.show_dir(cfg, "Firefly"), tagged)       # found without the ids too
            self.assertEqual(series.show_dir(cfg, "firefly", 2002, 1437), tagged)
            for old, new in (("My Name Is Earl", "My Name Is Earl (2005) [tmdbid-2222]"),
                             ("Kyle xy", "Kyle XY (2006) [tmdbid-1890]")):        # renamed outside DiscRip
                (Path(d) / "tv" / new).mkdir()
                self.assertEqual(series.show_dir(cfg, old).name, new)
                self.assertEqual(series.show_dir(cfg, old, None, 2222 if "Earl" in old else 1890).name, new)
            shield = Path(d) / "tv" / "Marvel's Agents of S.H.I.E.L.D. (2013) [tmdbid-1403]"
            shield.mkdir()
            self.assertEqual(series.show_dir(cfg, "Agents of SHIELD", 2013, 1403), shield)    # the same id
            # both ids, in the order films have them; found again by either, or by the old name
            lost = series.show_dir(cfg, "Lost", 2004, 4607, "tt0411008")
            self.assertEqual(lost.name, "Lost (2004) [imdbid-tt0411008] [tmdbid-4607]")
            only_tmdb = lost.with_name("Lost (2004) [tmdbid-4607]")
            only_tmdb.mkdir()
            self.assertEqual(series.show_dir(cfg, "Lost", 2004, 4607, "tt0411008"), only_tmdb)    # it has one already
            lost.mkdir()
            self.assertEqual(series.show_dir(cfg, "Lost", 2004, 4607, "tt0411008"), lost)
            only_tmdb.rmdir()
            for ids in ((), (2004, 4607), (2004, None, "tt0411008")):
                self.assertEqual(series.show_dir(cfg, "Lost", *ids), lost)
            self.assertFalse(series.same_ids("Lost (2004) [tmdbid-1]", 4607, "tt0411008"))
            # a namesake from another year is another show
            self.assertEqual(series.show_dir(cfg, "Firefly", 2030, 99), Path(d) / "tv" / "Firefly (2030) [tmdbid-99]")
            # renamed to a name with its year: that folder, not the one without (the episodes move)
            self.assertEqual(series.show_dir(cfg, "Matador (1978)"), Path(d) / "tv" / "Matador (1978)")

    def test_show_name_from_its_folder(self):
        self.assertEqual(series.show_name("Matador (1978) [tmdbid-1234]"), "Matador")
        self.assertEqual(series.show_name("Firefly (2002)"), "Firefly (2002)")
        self.assertEqual(series.show_name("Matador"), "Matador")


class TMDBTests(unittest.TestCase):
    def test_lookup_once_and_titles_follow_numbers(self):
        calls = []

        def fetch(url, data, headers, timeout):
            calls.append(url)
            if "/search/tv" in url:
                return json.dumps({"results": [{"id": 42, "name": "Matador"}]}).encode()
            return json.dumps({"episodes": [{"episode_number": n, "name": f"Title {n}"} for n in range(1, 9)]}).encode()

        s = Session("Matador", 1)
        self.assertTrue(tmdb_fill_titles(s, "KEY", fetch))
        self.assertTrue(tmdb_fill_titles(s, "KEY", fetch))
        self.assertEqual(len(calls), 2)          # search + season, then cached
        plans, _ = plan_episodes(series_disc(), SC, 1, 1)
        series.apply_known_titles(plans, s)
        self.assertEqual(plans[0].episode_title, "Title 1")
        series.move(plans, 2, 1, 1)
        series.apply_known_titles(plans, s)
        self.assertEqual([(p.title.id, p.episode_title) for p in series.included_episodes(plans)][:2],
                         [(2, "Title 1"), (0, "Title 2")])

    def test_api_key_or_read_access_token(self):
        seen = []

        def fetch(url, data, headers, timeout):
            seen.append((url, headers.get("Authorization")))
            if "/search/tv" in url:
                return json.dumps({"results": [{"id": 7}]}).encode()
            return json.dumps({"episodes": [{"episode_number": 1, "name": "One"}]}).encode()

        token = "eyJhbGciOiJIUzI1NiJ9." + "a" * 80 + ".signature_part_xyz"         # made up, shaped like TMDB's
        self.assertTrue(series.is_tmdb_token(token))
        self.assertFalse(series.is_tmdb_token("0123456789abcdef0123456789abcdef"))
        self.assertTrue(tmdb_fill_titles(Session("Show", 1), f" {token} ", fetch))
        self.assertTrue(all(auth == f"Bearer {token}" and "api_key" not in url and token not in url
                            for url, auth in seen), seen)                          # never in the address
        seen.clear()
        self.assertTrue(tmdb_fill_titles(Session("Show", 1), "0123456789abcdef0123456789abcdef", fetch))
        self.assertTrue(all(auth is None and "api_key=0123456789abcdef" in url for url, auth in seen), seen)

    def test_original_language(self):
        import json as _json

        def fetch(url, data, headers, timeout):
            if "/search/tv" in url:
                return _json.dumps({"results": [{"id": 7, "original_language": "ja"}]}).encode()
            return _json.dumps({"original_language": "en"}).encode()
        self.assertEqual(series.tmdb_original_language("KEY", "tv", "Eva", 1995, fetch=fetch), "jpn")
        self.assertEqual(series.tmdb_original_language("KEY", "movie", "", tmdb_id=9, fetch=fetch), "eng")
        self.assertEqual(series.tmdb_original_language("", "tv", "Eva", fetch=fetch), "")

        def broken(*a):
            raise OSError("offline")
        self.assertEqual(series.tmdb_original_language("KEY", "tv", "Eva", fetch=broken), "")

    def test_failure_is_not_fatal(self):
        def fetch(*a):
            raise OSError("down")
        self.assertFalse(tmdb_fill_titles(Session("X", 1), "KEY", fetch))


if __name__ == "__main__":
    unittest.main()


class EpisodeLengthTests(unittest.TestCase):
    LENGTHS = {(1, 1): [5186], (1, 2): [2554], (1, 3): [2627], (1, 4): [2631], (1, 5): [2559], (1, 6): [2629],
               (1, 7): [2628], (1, 8): [2630], (1, 9): [2561], (1, 10): [2566]}

    def plans(self, lengths):
        return [EpisodePlan(make_title(i, d), True, 1, i + 1) for i, d in enumerate(lengths)]

    def test_the_one_place_where_the_lengths_fit(self):
        self.assertEqual(series.first_by_lengths(self.plans([2637, 2570]), self.LENGTHS, 1), 8)   # Out of Gas, Ariel
        # a PAL disc plays 4% fast: the pilot and episode 2, shorter
        pal = [round(5186 / series.PAL_SPEEDUP), round(2554 / series.PAL_SPEEDUP)]
        self.assertEqual(series.first_by_lengths(self.plans(pal), self.LENGTHS, 1), 1)

    def test_no_guess_when_it_could_be_several_places(self):
        self.assertIsNone(series.first_by_lengths(self.plans([2630, 2629]), self.LENGTHS, 1))   # 3-4, 6-7, 7-8 ...
        self.assertIsNone(series.first_by_lengths(self.plans([2630]), self.LENGTHS, 1))         # one isn't enough
        self.assertIsNone(series.first_by_lengths(self.plans([1200, 1300]), self.LENGTHS, 1))   # fits nowhere
        self.assertIsNone(series.first_by_lengths(self.plans([2637, 2570]), self.LENGTHS, 2))   # other season
