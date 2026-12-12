"""A DVD whose play-all holds more episodes than the separate titles: it is cut up by itself."""

import tempfile
from pathlib import Path
from types import SimpleNamespace

from discrip import pipeline, playlist, series
from discrip.robot import parse_info
from tests.helpers import FIXTURES, make_config, make_disc, make_title

CFG = make_config(Path(tempfile.mkdtemp()))


def _guess(info):
    sc = SimpleNamespace(info=info, kind="dvd", mount=None, db=None)
    plans, _ = series.plan_episodes(info, CFG.series, 1, 1, None)
    return sc, plans, pipeline.guess_play_all_count(CFG, sc, plans)


def test_real_disc_play_all_of_7_and_one_lone_episode():
    # One Piece S1 disc 1: 2:51 play-all (7 eps), 2:28 (episodes 2-7), 0:24 (episode 1 alone)
    info = parse_info((FIXTURES / "dvd_play_all_one_episode.txt").read_text(encoding="utf-8").splitlines())
    sc, plans, count = _guess(info)
    assert count == 7
    new, parts = pipeline._split_into(CFG, sc, plans, count, 1, 1, "guess")
    eps = [p for p in new if p.include and p.kind == "episode"]
    assert [p.episode for p in eps] == [1, 2, 3, 4, 5, 6, 7]
    assert all(isinstance(p.title, playlist.TitlePart) and p.title.parent_id == 0 for p in eps)


def test_ordinary_disc_with_play_all_is_left_alone():
    # 4 separate episodes plus a play-all of those 4: nothing to cut
    info = make_disc([make_title(0, 4 * 1400), *[make_title(i, 1400) for i in range(1, 5)]])
    assert _guess(info)[2] == 0


def test_long_title_not_a_whole_number_of_episodes():
    info = make_disc([make_title(0, int(2.5 * 1400)), make_title(1, 1400)])
    assert _guess(info)[2] == 0


def test_too_few_chapters_to_cut():
    info = make_disc([make_title(0, 5 * 1400, chapters=3), make_title(1, 1400)])
    assert _guess(info)[2] == 0


# --------------------------------------------------------------------------- movie or TV from the name

import json


def _fetch(movie, tv):
    def fetch(url, data, headers, timeout):
        return json.dumps({"results": tv if "/search/tv" in url else movie}).encode()
    return fetch


def test_label_names_a_season():
    assert series.label_season("ONE_PIECE_S1_P1_D1") == 1
    assert series.label_season("FRIENDS_SEASON_3_DISC_2") == 3
    assert series.label_season("BREAKING_BAD_S01D2") == 1
    assert series.label_season("SPIDERMAN_2") is None
    assert series.label_season("STAR_WARS_EPISODE_IV") is None
    assert series.show_from_label("ONE_PIECE_S1_P1_D1") == "One Piece"
    assert series.show_from_label("SUPERNATURAL_S12_DISC1") == "Supernatural"


def test_tmdb_exact_name_wins_over_popularity():
    f = _fetch([{"title": "Friends with Benefits", "popularity": 90}], [{"name": "Friends", "popularity": 50}])
    assert series.tmdb_kind("key", "Friends", f) == "tv"
    assert series.tmdb_kind("", "Friends", f) == ""


def test_this_disc_is_a_series_by_its_name():
    info = parse_info((FIXTURES / "dvd_play_all_one_episode.txt").read_text(encoding="utf-8").splitlines())
    assert series.detect_mode(info, None, CFG.series).mode == "movie"          # the titles alone don't say
    kind, why = series.name_kind("ONE_PIECE_S1_P1_D1")
    g = series.detect_mode(info, None, CFG.series, name_kind=kind, name_reason=why)
    assert g.mode == "series"


def test_movie_name_stays_a_movie():
    info = make_disc([make_title(0, 6000)])
    f = _fetch([{"title": "The Matrix", "popularity": 60}], [{"name": "The Matrix Reloaded Show", "popularity": 5}])
    kind, why = series.name_kind("THE_MATRIX", "key", f)
    assert kind == "movie"
    assert series.detect_mode(info, None, CFG.series, name_kind=kind, name_reason=why).mode == "movie"


def test_clear_label_needs_no_series_question():
    info = parse_info((FIXTURES / "dvd_play_all_one_episode.txt").read_text(encoding="utf-8").splitlines())
    kind, why = series.name_kind("ONE_PIECE_S1_P1_D1")
    assert not series.detect_mode(info, None, CFG.series, name_kind=kind, name_reason=why).confirm
    f = _fetch([], [{"name": "One Piece", "popularity": 50}])
    kind, why = series.name_kind("ONE_PIECE", "key", f)          # TMDB only: still asked
    assert series.detect_mode(info, None, CFG.series, name_kind=kind, name_reason=why).confirm


def test_first_disc_of_a_season():
    assert series.label_starts_season("ONE_PIECE_S1_P1_D1")
    assert series.label_starts_season("SUPERNATURAL_S12")
    assert not series.label_starts_season("ONE_PIECE_S1_P1_D2")
    assert not series.label_starts_season("ONE_PIECE_S1_P2_D1")
    assert series.label_disc("BREAKING_BAD_S01D2") == 2


def test_movie_part_two_is_searched_with_its_part():
    seen = []

    def fetch(url, data, headers, timeout):
        seen.append(url)
        if "Part+2" in url:
            return json.dumps({"results": [{"title": "Breaking Dawn Part 2", "popularity": 40}]
                               if "/search/movie" in url else []}).encode()
        return json.dumps({"results": [{"name": "Breaking Dawn", "popularity": 5}] if "/search/tv" in url else []}).encode()
    assert series._part_word("Breaking Dawn Pt2") == "Breaking Dawn Part 2"
    assert series.name_kind("BREAKING_DAWN_PT2", "key", fetch)[0] == "movie"
    assert series.label_season("DUNE_PART_2") is None and series.label_season("KILL_BILL_VOL_2") is None


def test_movie_labels_never_name_a_season():
    for label in ["HARRY_POTTER_DEATHLY_HALLOWS_PART_2", "DUNE_PART_TWO", "DUNE_PT_2", "DUNE_P2", "KILL_BILL_VOL_1",
                  "GUARDIANS_GALAXY_VOL_3", "BREAKING_DAWN_PT2", "JOHN_WICK_CHAPTER_2", "STAR_WARS_EPISODE_IV",
                  "THE_GODFATHER_PART_II", "SE7EN", "S1M0NE", "SEASON_OF_THE_WITCH", "SERIES_7_THE_CONTENDERS",
                  "SPEED_2", "SUPER_8", "AVATAR_DISC_1", "LOTR_FOTR_D2", "TERMINATOR_2_SE"]:
        assert series.label_season(label) is None, label


def test_movie_with_a_tv_name_stays_a_movie():
    # Fargo, Westworld, Snowpiercer...: TMDB finds the show, the disc holds a feature film
    tv = _fetch([], [{"name": "Fargo", "popularity": 80}])
    kind, why = series.name_kind("FARGO", "key", tv)
    assert kind == "tv"
    plain = make_disc([make_title(0, 6500), make_title(1, 120), make_title(2, 600)])
    g = series.detect_mode(plain, None, CFG.series, name_kind=kind, name_reason=why)
    assert (g.mode, g.confirm) == ("movie", False)
    featurette = make_disc([make_title(0, 6500), make_title(1, 1500)])       # a 25 min making-of
    g = series.detect_mode(featurette, None, CFG.series, name_kind=kind, name_reason=why)
    assert (g.mode, g.confirm) == ("movie", True)                              # asked, movie suggested


def test_kyle_xy_labels():
    # real labels: a comma before the disc number, region/language codes at the end
    assert series.label_season("KyleXY_S1,Disc3_DES") == 1
    assert series.label_disc("KyleXY_S1,Disc3_DES") == 3
    assert series.show_from_label("KyleXY_S1,Disc3_DES") == "KyleXY"
    assert series.show_from_label("KyleXY_S2_D1_GBR_DES") == "KyleXY"
    assert series.show_from_label("Kyle_XY_S1_D2_DES") == "Kyle XY"
    assert series.same_show("KyleXY", "Kyle XY") and not series.same_show("Kyle", "Kyle XY")
    f = _fetch([], [{"name": "Kyle XY", "popularity": 20}])
    assert series.tmdb_show_name("key", "KyleXY", f) == "Kyle XY"
    assert series.tmdb_show_name("", "KyleXY", f) == "KyleXY"


def test_firefly_without_season_in_label_is_a_series():
    kind, why = series.name_kind("FIREFLY- DISC 1", "key", _fetch([], [{"name": "Firefly", "popularity": 30}]))
    disc = make_disc([make_title(0, 2520), make_title(1, 5160), make_title(2, 2580), make_title(3, 2580)])
    g = series.detect_mode(disc, None, CFG.series, name_kind=kind, name_reason=why)
    assert (g.mode, g.confirm) == ("series", False)


def test_short_film_with_a_show_name_suggests_movie():
    # 'ONE_PIECE' on a disc holding one 55 min film: TMDB finds the show, the disc says film
    kind, why = series.name_kind("ONE_PIECE", "key", _fetch([], [{"name": "One Piece", "popularity": 80}]))
    disc = make_disc([make_title(0, 3300), make_title(1, 120)])
    g = series.detect_mode(disc, None, CFG.series, name_kind=kind, name_reason=why)
    assert (g.mode, g.confirm) == ("movie", True)


def test_tv_disc_without_season_in_label_suggests_series():
    info = parse_info((FIXTURES / "dvd_play_all_one_episode.txt").read_text(encoding="utf-8").splitlines())
    kind, why = series.name_kind("ONE_PIECE", "key", _fetch([], [{"name": "One Piece", "popularity": 80}]))
    g = series.detect_mode(info, None, CFG.series, name_kind=kind, name_reason=why)
    assert (g.mode, g.confirm) == ("series", True)                             # the 2:51 title is 7 episodes


def test_dvd_rip_length_may_be_off_a_little():
    # the One Piece play-all: scanned 10293 s, ripped 10335 s
    assert abs(10335 - 10293) <= pipeline.rip_tolerance("dvd", 10293)
    assert pipeline.rip_tolerance("dvd", 1468) == 14.68
    assert pipeline.rip_tolerance("dvd", 300) == 10.0
    assert pipeline.rip_tolerance("bluray", 6447) == 6447 * 0.005
    assert pipeline.rip_tolerance(None, 0) == 5.0


import unittest  # noqa: E402


def _disc(label, minutes):
    return make_disc([make_title(i, m * 60) for i, m in enumerate(minutes)], label)


HEROES = dict(session_active=True, session_labels=["G51_52495D1", "G51_52495D2"], show="heroes")


class FilmWhileASeriesIsActiveTests(unittest.TestCase):
    def test_film_disc_while_a_series_is_active_is_a_film(self):
        """Ripping Heroes, then a film: no "rip it as a series?" for a disc that isn't one of its discs."""
        for label, minutes in (("JD_MTM_EURO", [80, 26, 13, 8, 5]),        # the film (80 min) and a 26-min extra
                               ("STORMVARSEL_SCN", [95, 6, 5]),
                               ("I_JOMFRUENS_TEGN", [88, 3])):
            g = series.detect_mode(_disc(label, minutes), None, CFG.series, **HEROES)
            self.assertEqual((g.mode, g.confirm), ("movie", False), (label, g))

    def test_discs_of_the_series_stay_series(self):
        g = series.detect_mode(_disc("G51_52495D3", [86, 43, 5]), None, CFG.series, **HEROES)    # its box's label
        self.assertEqual((g.mode, g.confirm), ("series", True))
        for label, minutes in (("ONE_PIECE_S1_P1_D1", [171, 24]), ("FIREFLYUS_D1", [86, 43])):   # names a disc
            self.assertEqual(series.detect_mode(_disc(label, minutes), None, CFG.series, **HEROES).mode, "series")

    def test_next_disc_of_the_box_with_few_titles_isnt_asked(self):
        """HIMYM_S1_D3 after D1 and D2, scanned while the drive wasn't ready (3 of its 14 titles): still
        the series, not "rip it as a series? (no = movie)"."""
        g = series.detect_mode(_disc("HIMYM_S1_D3", [21, 1]), None, CFG.series, session_active=True,
                               session_labels=["HIMYM_S1_D1", "HIMYM_S1_D2"], show="How I Met Your Mother")
        self.assertEqual((g.mode, g.confirm), ("series", False))

    def test_one_very_long_title_alone_is_asked(self):
        """Nothing but a 3-hour title: maybe every episode in one; a film is suggested, but asked."""
        g = series.detect_mode(_disc("SOMETHING", [180, 4]), None, CFG.series, **HEROES)
        self.assertEqual((g.mode, g.confirm), ("movie", True))

    def test_same_box(self):
        self.assertTrue(series.same_box("G51_52495D2", ["G51_52495D1"]))
        self.assertTrue(series.same_box("KyleXY_S2_D2_GBR_DES", [], "Kyle XY"))
        self.assertFalse(series.same_box("JD_MTM_EURO", ["G51_52495D1"], "heroes"))


# --------------------------------------------------------------------------- every episode in one long title

def test_a_tv_shows_disc_of_one_long_title_is_asked_as_a_series():
    # Murder Drones: one 2:52 title of 8 chapters; TMDB says TV show
    info = make_disc([make_title(0, 10321, chapters=8), make_title(1, 60), make_title(2, 30)],
                     label="MURDER_DRONES_DISC_1")
    guess = series.detect_mode(info, None, CFG.series, name_kind="tv", name_reason="TMDB: 'Murder Drones' is a TV show")
    assert (guess.mode, guess.confirm) == ("series", True)
    assert "may hold every episode" in guess.reason


def test_a_tv_name_on_a_long_title_without_chapters_stays_a_film():
    info = make_disc([make_title(0, 10321, chapters=1)], label="MURDER_DRONES")
    assert series.detect_mode(info, None, CFG.series, name_kind="tv", name_reason="TMDB").mode == "movie"


def test_one_long_title_is_cut_by_tmdbs_episode_lengths():
    info = make_disc([make_title(0, 10321, chapters=8), make_title(1, 60)])
    sc = SimpleNamespace(info=info, kind="bluray", mount=None, db=None)
    plans, _ = series.plan_episodes(info, CFG.series, 1, 1, None)
    assert pipeline.guess_play_all_count(CFG, sc, plans) == 0                  # nothing to measure by
    assert pipeline.guess_play_all_count(CFG, sc, plans, [22, 21, 22, 21, 22, 21, 22, 23]) == 8
    new, _ = pipeline._split_into(CFG, sc, plans, 8, 1, 1, "guess")
    assert [p.episode for p in new if p.include and p.kind == "episode"] == list(range(1, 9))


def test_tmdb_lengths_that_dont_fit_cut_nothing():
    info = make_disc([make_title(0, 10321, chapters=8)])
    sc = SimpleNamespace(info=info, kind="bluray", mount=None, db=None)
    plans, _ = series.plan_episodes(info, CFG.series, 1, 1, None)
    assert pipeline.guess_play_all_count(CFG, sc, plans, [44] * 8) == 0       # 4 of 44 min, but 8 chapters


def test_a_tv_series_imdb_number_in_wrong_film_says_it_is_a_series():
    def fetch(url, data, headers, timeout):
        assert "/find/tt11834052" in url
        return json.dumps({"movie_results": [], "tv_results": [
            {"id": 114410, "name": "Murder Drones", "original_name": "Murder Drones", "first_air_date": "2021-10-29",
             "original_language": "en"}]}).encode()
    cfg = make_config(Path(tempfile.mkdtemp()))
    cfg.tmdb.api_key = "k"
    found = pipeline.film_candidates(cfg, "https://www.imdb.com/title/tt11834052/", fetch)
    assert [(c["name"], c["year"], c["mark"]) for c in found] == [("Murder Drones", 2021, "tv")]


def load_tests(loader, tests, pattern):
    """unittest runs the plain test_ functions here too (not only pytest)."""
    import unittest
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn) and not isinstance(fn, type):
            tests.addTest(unittest.FunctionTestCase(fn))
    return tests
