"""v0.5.0: glued region codes in disc names, episode numbers you type, the 20% length check,
posters that must match, Latin-only title tags, the encode queue's shared raw files, and the
subtitle translation."""

import json
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

from discrip import pipeline, series, subtranslate
from discrip.config import ConfigError, parse_config
from tests.helpers import make_title as title
from tests.test_config import MINIMAL


def plan(tid, seconds, episode, last=None, note="guess: disc order"):
    return series.EpisodePlan(title(tid, seconds), True, 1, episode, note=note, episode_last=last)


class GluedRegionTests(unittest.TestCase):
    def test_variants(self):
        self.assertEqual(series.show_variants("FIREFLYUS_D1"), ["Fireflyus", "Firefly"])
        self.assertEqual(series.show_variants("BREAKINGBADUK_D2"), ["Breakingbaduk", "Breakingbad"])
        self.assertEqual(series.show_variants("FIREFLY_US_D1"), ["Firefly"])
        self.assertEqual(series.show_variants("ONE_PIECE_S1_P1_D1"), ["One Piece"])

    def test_known_show_takes_the_name_tmdb_knows(self):
        def fetch(url, data, headers, timeout):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["query"][0]
            return json.dumps({"results": [{"name": "Firefly"}] if q == "Firefly" else []}).encode()
        self.assertEqual(series.known_show("FIREFLYUS_D1", "k" * 32, fetch=fetch), "Firefly")

    def test_a_real_name_stays(self):
        def fetch(url, data, headers, timeout):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["query"][0]
            return json.dumps({"results": [{"name": q}] if q == "Venus" else []}).encode()
        self.assertEqual(series.known_show("VENUS", "k" * 32, fetch=fetch), "Venus")

    def test_a_label_of_initials_gets_the_shows_real_name(self):
        def fetch(url, data, headers, timeout):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["query"][0]
            hit = [{"name": "How I Met Your Mother", "original_name": "How I Met Your Mother"}]
            return json.dumps({"results": hit if q == "Himym" else []}).encode()
        self.assertEqual(series.known_show("HIMYM_S1_D1", "k" * 32, fetch=fetch), "How I Met Your Mother")

    def test_next_disc_of_initials_is_the_same_show(self):
        self.assertTrue(series.same_show("Himym", "How I Met Your Mother"))
        self.assertTrue(series.same_show("How I Met Your Mother", "Himym"))
        self.assertFalse(series.same_show("Himy", "How I Met Your Mother"))
        self.assertFalse(series.same_show("Heroes", "How I Met Your Mother"))

    def test_initials_that_dont_fit_keep_the_label(self):
        fetch = lambda *a: b'{"results": [{"name": "Hello Kitty"}]}'      # noqa: E731
        self.assertEqual(series.known_show("HIMYM_S1_D1", "k" * 32, fetch=fetch), "Himym")

    def test_nothing_known_keeps_the_label(self):
        fetch = lambda *a: b'{"results": []}'      # noqa: E731
        self.assertEqual(series.known_show("FIREFLYUS_D1", "k" * 32, fetch=fetch), "Fireflyus")


class EpisodeNumberTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(series.parse_episode("11"), (11, None))
        self.assertEqual(series.parse_episode("1-2"), (1, 2))
        self.assertEqual(series.parse_episode("E01-E02"), (1, 2))
        self.assertIsNone(series.parse_episode("pilot"))

    def test_a_single_number_undoes_a_double_guess_and_leaves_the_rest(self):
        """Firefly: the 86-minute pilot was guessed as two episodes; you type 1, The Train Job 2."""
        plans = [plan(6, 5202, 1, 2, "guess: two episodes (double length)"), plan(5, 2563, 3), plan(18, 2634, 4)]
        series.set_episode(plans, 6, 1)
        self.assertEqual(plans[0].code, "S01E01")
        self.assertEqual([p.episode for p in plans[1:]], [3, 4])            # untouched
        series.set_episode(plans, 5, 2)
        self.assertEqual(series.validate_plan(plans), [])
        self.assertEqual(series.episode_text(plans[0]), "1")

    def test_air_order(self):
        plans = [plan(6, 5202, 1, 2), plan(5, 2563, 3)]
        series.set_episode(plans, 6, 11)
        series.set_episode(plans, 5, 1)
        self.assertEqual([p.code for p in plans], ["S01E11", "S01E01"])

    def test_range_text(self):
        p = plan(6, 5202, 1, 2)
        self.assertEqual(series.episode_text(p), "1-2")
        series.set_episode([p], 6, 1, 2)
        self.assertEqual(p.code, "S01E01-E02")


class LengthCheckTests(unittest.TestCase):
    def test_a_double_episode_is_not_a_reason_to_doubt_the_others(self):
        plans = [plan(6, 5202, 1, 2), plan(5, 2563, 3), plan(18, 2634, 4), plan(19, 2640, 5), plan(20, 2580, 6)]
        self.assertEqual(series.check_lengths(plans), [])

    def test_small_differences_are_fine(self):
        plans = [plan(i, 2500 + i * 60, i) for i in range(1, 6)]           # 42-47 min
        self.assertEqual(series.check_lengths(plans), [])

    def test_more_than_20_percent_is_noted(self):
        plans = [plan(1, 2600, 1), plan(2, 2580, 2), plan(3, 3400, 3), plan(4, 2620, 4)]
        odd = series.check_lengths(plans)
        self.assertEqual([p.title.id for p in odd], [3])
        self.assertIn("longer", plans[2].note)
        self.assertTrue(plans[2].include)                                  # only a note

    def test_a_double_length_single_suggests_two(self):
        plans = [plan(1, 5200, 1), plan(2, 2580, 2), plan(3, 2600, 3), plan(4, 2620, 4)]
        series.check_lengths(plans)
        self.assertIn("type 1-2", plans[0].note)

    def test_too_few_to_tell(self):
        self.assertEqual(series.check_lengths([plan(1, 2600, 1), plan(2, 5000, 2)]), [])


class PosterTests(unittest.TestCase):
    def fetch_for(self, results):
        calls = []

        def fetch(url, data, headers, timeout):
            calls.append(url)
            if url.startswith((series.TMDB_IMAGES, series.TMDB_POSTERS)):
                return url.encode()
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            year = q.get("year", q.get("first_air_date_year", [None]))[0]
            date = "first_air_date" if "/search/tv" in url else "release_date"
            return json.dumps({"results": [r for r in results if not year or r[date].startswith(year)]}).encode()
        return fetch, calls

    def test_the_film_of_that_name_and_year(self):
        fetch, _ = self.fetch_for([
            {"title": "Aliens", "release_date": "1986-07-18", "poster_path": "/aliens.jpg", "popularity": 90},
            {"title": "Alien", "release_date": "1979-05-25", "poster_path": "/alien.jpg", "popularity": 80}])
        self.assertTrue(series.tmdb_poster("k" * 32, "movie", "Alien", None, fetch).endswith(b"/alien.jpg"))

    def test_a_remake_is_not_taken_for_the_year_asked(self):
        fetch, _ = self.fetch_for([
            {"title": "The Thing", "release_date": "2011-10-14", "poster_path": "/2011.jpg"},
            {"title": "The Thing", "release_date": "1982-06-25", "poster_path": "/1982.jpg"}])
        self.assertTrue(series.tmdb_poster("k" * 32, "movie", "The Thing", 1982, fetch).endswith(b"/1982.jpg"))

    def test_no_poster_rather_than_a_wrong_one(self):
        fetch, _ = self.fetch_for([
            {"name": "Firefly Lane", "first_air_date": "2021-02-03", "poster_path": "/lane.jpg"},
            {"name": "Fireflies", "first_air_date": "2019-01-01", "poster_path": "/flies.jpg"}])
        self.assertEqual(series.tmdb_poster("k" * 32, "tv", "Firefly", None, fetch), b"")


class TitleTagTests(unittest.TestCase):
    def test_non_latin_original_is_left_out(self):
        self.assertFalse(pipeline.differs("新世紀エヴァンゲリオン", "Neon Genesis Evangelion"))
        self.assertTrue(pipeline.differs("Le Fabuleux Destin d'Amélie Poulain", "Amélie"))
        session = SimpleNamespace(show="Neon Genesis Evangelion", original_title="新世紀エヴァンゲリオン")
        self.assertEqual(pipeline._episode_title_tag(session, plan(1, 1400, 1)), "")


class SharedRawTests(unittest.TestCase):
    def test_a_raw_file_another_encode_needs_is_kept(self):
        from discrip.jobqueue import DONE, PENDING, EncodeWorker
        a = SimpleNamespace(id="a", src="x/DISC.mkv", status=DONE)
        b = SimpleNamespace(id="b", src="x/DISC.mkv", status=PENDING)
        worker = SimpleNamespace(queue=SimpleNamespace(jobs=[a, b]))
        self.assertTrue(EncodeWorker._raw_shared(worker, a))
        b.status = DONE
        self.assertFalse(EncodeWorker._raw_shared(worker, a))


SRT = """1
00:00:01,000 --> 00:00:03,000
Take my love,
take my land.

2
00:00:04,000 --> 00:00:06,500
<i>Take me where I cannot stand.</i>
"""


class TranslateTests(unittest.TestCase):
    def test_srt_round_trip(self):
        cues = subtranslate.parse_srt(SRT)
        self.assertEqual([c.text for c in cues], ["Take my love,\ntake my land.", "Take me where I cannot stand."])
        self.assertEqual(subtranslate.parse_srt(subtranslate.write_srt(cues))[1].end, "00:00:06,500")

    def test_google_batch(self):
        sent = []

        def fetch(url, data, headers, timeout):
            q = urllib.parse.parse_qs(data.decode())
            sent.append(q)
            lines = q["q"][0].split("\n")
            return json.dumps([[[ "\n".join(f"DA:{x}" for x in lines), "", None]]]).encode()
        cues = subtranslate.translate_cues(subtranslate.parse_srt(SRT), "eng", "dan", fetch=fetch)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["sl"], ["en"])
        self.assertEqual(sent[0]["tl"], ["da"])
        self.assertEqual(cues[0].text, "DA:Take my love, take my land.")
        self.assertEqual(cues[1].start, "00:00:04,000")

    def test_a_batch_that_loses_a_line_is_done_one_by_one(self):
        def fetch(url, data, headers, timeout):
            lines = urllib.parse.parse_qs(data.decode())["q"][0].split("\n")
            text = " ".join(lines) if len(lines) > 1 else f"DA:{lines[0]}"     # merges a batch's lines
            return json.dumps([[[text, "", None]]]).encode()
        out = subtranslate.translate_texts(["a", "b", "c"], "eng", "dan", fetch=fetch)
        self.assertEqual(out, ["DA:a", "DA:b", "DA:c"])

    def test_deepl(self):
        def fetch(url, data, headers, timeout):
            self.assertIn("api-free", url)
            self.assertEqual(headers["Authorization"], "DeepL-Auth-Key abc:fx")
            texts = [v for k, v in urllib.parse.parse_qsl(data.decode()) if k == "text"]
            return json.dumps({"translations": [{"text": t.upper()} for t in texts]}).encode()
        self.assertEqual(subtranslate.translate_texts(["hej", "med dig"], "dan", "eng", "deepl", "abc:fx", fetch),
                         ["HEJ", "MED DIG"])

    def test_only_english_and_danish(self):
        with self.assertRaises(subtranslate.TranslateError):
            subtranslate.translate_texts(["x"], "jpn", "dan", fetch=lambda *a: b"")

    def test_wrap(self):
        self.assertEqual(subtranslate.wrap("- Hej. - Hvad så?"), "- Hej.\n- Hvad så?")
        long = "Det her er en ret lang linje som slet ikke kan stå på en enkelt linje på skærmen"
        self.assertEqual(len(subtranslate.wrap(long).split("\n")), 2)

    def test_track_targets(self):
        self.assertEqual(subtranslate.Track(1, 3, "eng", "HDMV PGS").target, "dan")
        self.assertEqual(subtranslate.Track(2, 4, "dan", "SubRip/SRT").target, "eng")
        self.assertTrue(subtranslate.Track(2, 4, "dan", "SubRip/SRT").is_text)
        self.assertEqual(subtranslate.Track(3, 5, "jpn", "HDMV PGS").target, "")


class TranslateConfigTests(unittest.TestCase):
    def test_default_and_deepl(self):
        cfg, _ = parse_config(MINIMAL, Path("/base"))
        self.assertEqual(cfg.translate.engine, "google")
        with self.assertRaises(ConfigError):
            parse_config(dict(MINIMAL, translate={"engine": "deepl"}), Path("/base"))
        cfg, _ = parse_config(dict(MINIMAL, translate={"engine": "deepl", "deepl_key": "abc:fx"}), Path("/base"))
        self.assertEqual(cfg.translate.deepl_key, "abc:fx")


if __name__ == "__main__":
    unittest.main()


FIREFLY_SEARCH = {"results": [
    {"id": 320909, "name": "Firefly Wedding", "original_name": "ホタルの嫁入り", "first_air_date": "2026-10-09",
     "popularity": 39.5, "vote_count": 3, "original_language": "ja", "poster_path": "/w.jpg"},
    {"id": 1437, "name": "Firefly", "original_name": "Firefly", "first_air_date": "2002-09-20",
     "popularity": 25.3, "vote_count": 3000, "original_language": "en", "poster_path": "/f.jpg"}]}
DVD_GROUP = {"groups": [
    {"name": "Specials", "order": 0, "episodes": [{"order": 0, "name": "Gag Reel"}]},
    {"name": "Season 1", "order": 1, "episodes": [
        {"order": 1, "name": "The Train Job"}, {"order": 0, "name": "Serenity"}, {"order": 2, "name": "Bushwhacked"},
        {"order": 3, "name": "Shindig"}]}]}


def tmdb_fetch(groups=True):
    def fetch(url, data, headers, timeout):
        if "/search/tv" in url:
            return json.dumps(FIREFLY_SEARCH).encode()
        if url.split("?")[0].endswith("/episode_groups"):
            return json.dumps({"results": [{"id": "g1", "type": 2}, *([{"id": "dvd", "type": 3}] if groups else [])]}).encode()
        if "/episode_group/dvd" in url:
            return json.dumps(DVD_GROUP).encode()
        if "/season/1" in url:
            return json.dumps({"episodes": [{"episode_number": 1, "name": "The Train Job"},
                                            {"episode_number": 11, "name": "Serenity"}]}).encode()
        raise AssertionError(url)
    return fetch


class TmdbShowTests(unittest.TestCase):
    def test_a_namesake_is_never_taken(self):
        """'Firefly' also finds this year's Japanese 'Firefly Wedding' (ホタルの嫁入り): the 2002 show it is."""
        self.assertEqual(series.tmdb_original("k" * 32, "tv", "Firefly", fetch=tmdb_fetch()), ("eng", "Firefly"))

    def test_dvd_order(self):
        session = series.Session("Firefly", 1)
        titles = series.tmdb_dvd_titles("k" * 32, session, tmdb_fetch())
        self.assertEqual(titles, {"1": "Serenity", "2": "The Train Job", "3": "Bushwhacked", "4": "Shindig"})
        self.assertEqual(session.tmdb_id, 1437)

    def test_fill_titles_dvd_then_aired(self):
        cfg = SimpleNamespace(series=SimpleNamespace(episode_order="dvd", episode_titles="thediscdb"),
                              tmdb=SimpleNamespace(api_key="k" * 32), imdb=SimpleNamespace(enabled=False))
        session = series.Session("Firefly", 1)
        self.assertTrue(series.fill_titles(session, cfg, tmdb_fetch()))
        self.assertEqual((session.titles_source, session.episode_titles["1"]), ("tmdb-dvd", "Serenity"))
        session = series.Session("Firefly", 1)
        self.assertTrue(series.fill_titles(session, cfg, tmdb_fetch(groups=False)))     # no DVD order on TMDB
        self.assertEqual((session.titles_source, session.episode_titles["1"]), ("tmdb", "The Train Job"))
        cfg.series.episode_order = "aired"
        session = series.Session("Firefly", 1)
        series.fill_titles(session, cfg, tmdb_fetch())
        self.assertEqual(session.episode_titles["11"], "Serenity")

    def test_config(self):
        cfg, _ = parse_config(MINIMAL, Path("/base"))
        self.assertEqual(cfg.series.episode_order, "dvd")
        with self.assertRaises(ConfigError):
            parse_config(dict(MINIMAL, series={"episode_order": "random"}), Path("/base"))


try:
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:                       # pragma: no cover
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ReviewDialogTests(unittest.TestCase):
    def test_typing_one_number_on_a_double_changes_only_that_row(self):
        from discrip.gui.dialogs import EpisodeReviewDialog
        app = QApplication.instance() or QApplication([])  # noqa: F841
        plans = [plan(6, 5202, 1, 2, "guess: two episodes (double length)"), plan(5, 2563, 3), plan(18, 2634, 4)]
        dlg = EpisodeReviewDialog(plans, "Firefly", "{show} - S{season:02d}E{episode:02d}", 1)
        first = dlg.tree.topLevelItem(0)
        self.assertEqual(first.text(dlg.COL_EP), "1-2")
        first.setText(dlg.COL_EP, "1")
        dlg.tree.topLevelItem(1).setText(dlg.COL_EP, "2")
        self.assertEqual([p.code for p in plans], ["S01E01", "S01E02", "S01E04"])
        self.assertEqual(dlg.problems.text(), "")
        first.setText(dlg.COL_EP, "11")
        self.assertEqual([p.code for p in plans], ["S01E11", "S01E02", "S01E04"])
