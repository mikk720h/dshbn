import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from discrip import pipeline, series, tracknames
from discrip.config import SeriesConfig
from discrip.series import EpisodePlan, Session, SessionStore
from discrip.thediscdb import DbDisc, DbTitle
from tests.helpers import make_config, make_disc, make_title, stub_tool
from tests.test_pipeline import ScriptedUI

SC = SeriesConfig()


def db_disc(*titles):
    return DbDisc("H", "Show", 2001, "Series", titles=list(titles))


class SpecialsAndDoublesTests(unittest.TestCase):
    def test_season_0_is_kept_as_specials(self):
        info = make_disc([make_title(0, 1400, source="00001.mpls"), make_title(1, 1500, source="00002.mpls")])
        db = db_disc(DbTitle(0, "00001.mpls", 1400, 1, "Pilot", "Episode", season=1, episode=1),
                     DbTitle(1, "00002.mpls", 1500, 1, "Christmas Special", "Episode", season=0, episode=1))
        plans, _ = series.plan_episodes(info, SC, 1, 1, db)
        self.assertEqual([p.code for p in plans], ["S00E01", "S01E01"])
        cfg = make_config(Path("/tmp"))
        self.assertEqual(series.episode_path(cfg, "Show", plans[0], "mkv").parent.name, "Show")   # with the episodes
        self.assertIn("S00E01", series.episode_path(cfg, "Show", plans[0], "mkv").name)

    def test_a_short_special_is_an_extra_of_its_season(self):
        # Lost season 6, disc 5: TheDiscDB has The New Man in Charge (12 min) as S0E16
        info = make_disc([make_title(0, 3120, source="00001.mpls"), make_title(1, 3100, source="00002.mpls"),
                          make_title(2, 715, source="00186.m2ts")])
        db = db_disc(DbTitle(0, "00001.mpls", 3120, 1, "The End (1)", "Episode", season=6, episode=17),
                     DbTitle(1, "00002.mpls", 3100, 1, "The End (2)", "Episode", season=6, episode=18),
                     DbTitle(2, "00186.m2ts", 715, 1, "New Man in Charge", "Episode", season=0, episode=16))
        plans, _ = series.plan_episodes(info, SC, 6, 17, db)
        self.assertEqual([(p.code, p.include, p.season) for p in plans],
                         [("S06E17", True, 6), ("S06E18", True, 6), ("extra", True, 6)])
        series.renumber(plans, 17)
        self.assertEqual(series.covered(plans), [17, 18])
        path = series.episode_path(make_config(Path("/tmp")), "Lost", plans[2], "mkv")
        self.assertEqual(path.parts[-4:], ("Lost", "Season 06", "Extras", "New Man in Charge.mkv"))

    def test_a_long_special_keeps_its_own_number(self):
        plans = [EpisodePlan(make_title(0, 3000), True, 0, 4, "Christmas"), EpisodePlan(make_title(1, 3000), True, 2, 1),
                 EpisodePlan(make_title(2, 3000), True, 2, 2)]
        series.renumber(plans, 5)
        self.assertEqual([p.code for p in plans], ["S00E04", "S02E05", "S02E06"])
        self.assertEqual(series.covered(plans), [5, 6])

    def test_double_episode_from_thediscdb(self):
        info = make_disc([make_title(0, 2800, source="00001.mpls")])
        db = db_disc(DbTitle(0, "00001.mpls", 2800, 1, "Part One / Part Two", "Episode", season=1, episode=1,
                             episode_last=2))
        plans, _ = series.plan_episodes(info, SC, 1, 1, db)
        self.assertEqual((plans[0].code, plans[0].numbers), ("S01E01-E02", [1, 2]))
        cfg = make_config(Path("/tmp"))
        self.assertEqual(series.episode_path(cfg, "Show", plans[0], "mkv").name,
                         "Show - S01E01-E02 - Part One & Part Two.mkv")
        self.assertEqual(series.covered(plans), [1, 2])

    def test_double_length_title_is_a_two_part_episode(self):
        # each title has its own segments, so the long one isn't the others strung together ("play all")
        info = make_disc([make_title(i, d, source=f"0000{i}.mpls", segments=[10 * i, 10 * i + 1])
                          for i, d in enumerate((1400, 1420, 2800, 1410))])
        plans, source = series.plan_episodes(info, SC, 1, 1)
        self.assertEqual(source, "heuristic")
        self.assertEqual([p.code for p in plans], ["S01E01", "S01E02", "S01E03-E04", "S01E05"])
        plans[0].include = False                                   # untick E01: the rest moves up
        series.renumber(plans, 1)
        self.assertEqual([p.code for p in plans if p.include], ["S01E01", "S01E02-E03", "S01E04"])
        plans[3].episode = 3                                       # overlaps the double
        self.assertTrue(series.validate_plan(plans))


class TmdbTests(unittest.TestCase):
    def test_english_titles_and_original_title(self):
        urls = []

        def fetch(url, data, headers, timeout):
            urls.append(url)
            if "/search/tv" in url:
                return json.dumps({"results": [{"id": 7, "original_language": "ja",
                                                "original_name": "Shin Seiki Evangelion"}]}).encode()
            return json.dumps({"episodes": [{"episode_number": 1, "name": "Angel Attack"}]}).encode()
        s = Session("Neon Genesis Evangelion", 1)
        self.assertTrue(series.tmdb_fill_titles(s, "KEY", fetch))
        self.assertTrue(all("language=en-US" in u for u in urls))
        self.assertEqual(series.tmdb_original("KEY", "tv", "Neon Genesis Evangelion", fetch=fetch),
                         ("jpn", "Shin Seiki Evangelion"))
        self.assertTrue(pipeline.differs("Shin Seiki Evangelion", "Neon Genesis Evangelion"))
        self.assertFalse(pipeline.differs("Jagten", "jagten"))

    def test_file_title(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "ep.mkv"
            f.write_bytes(b"x")
            Path(str(f) + ".tracks.json").write_text(json.dumps({"duration": 1, "tracks": []}))
            mkvmerge = stub_tool("mkvmerge", "fake_mkvmerge.py")
            self.assertTrue(tracknames.set_file_title(mkvmerge, f, "Show (Original) S01E01"))
            self.assertEqual(json.loads(Path(str(f) + ".tracks.json").read_text())["title"], "Show (Original) S01E01")
            self.assertFalse(tracknames.set_file_title(mkvmerge, Path(d) / "ep.mp4", "x"))


class NewSeasonTests(unittest.TestCase):
    def test_disc_of_the_next_season_switches_the_session(self):
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"DISCRIP_HOME": d}):
            cfg = make_config(Path(d))
            self.assertEqual(cfg.state_dir, Path(d))               # never the real DiscRip folder
            store = SessionStore(cfg.state_dir)
            s1 = store.start("Show", 1, first_episode=26)
            db = db_disc(DbTitle(0, "00001.mpls", 1400, 1, "New Start", "Episode", season=2, episode=1))
            sc = SimpleNamespace(db=db, label="SHOW_S2_D1")
            session, _ = pipeline._series_session(cfg, ScriptedUI(), sc, store, s1)
            self.assertEqual((session.show, session.season), ("Show", 2))
            self.assertEqual(store.active().season, 2)
            # TheDiscDB without seasons: nothing to switch to
            store.start("Show", 2)
            db.titles[0].season = None
            session, _ = pipeline._series_session(cfg, ScriptedUI(), sc, store, store.active())
            self.assertEqual(session.season, 2)


class OnlyTitleTests(unittest.TestCase):
    def test_the_only_long_title_is_kept(self):
        info = make_disc([make_title(0, 7200, source="00001.mpls"), make_title(1, 120, source="00002.mpls")])
        plans, _ = series.plan_episodes(info, SC, 1, 1)
        self.assertTrue(plans[0].include)
        self.assertEqual(plans[0].code, "S01E01")

    def test_long_title_next_to_episodes_is_skipped(self):
        info = make_disc([make_title(i, d, source=f"0000{i}.mpls") for i, d in enumerate((1400, 1420, 7200))])
        plans, _ = series.plan_episodes(info, SC, 1, 1)
        self.assertFalse(next(p for p in plans if p.title.id == 2).include)

    def test_two_long_titles_are_not_guessed(self):
        info = make_disc([make_title(0, 7200, source="00001.mpls"), make_title(1, 7300, source="00002.mpls")])
        plans, _ = series.plan_episodes(info, SC, 1, 1)
        self.assertFalse(any(p.include for p in plans))


class BoxSetTests(unittest.TestCase):
    def test_progress(self):
        s = Session("Show", 1)
        self.assertEqual(s.box_progress(), "")
        s.box_discs = 4
        s.record_disc("a", "D1", [1, 2], 1)
        s.record_disc("c", "D3", [5, 6], 3)
        self.assertEqual(s.box_progress(), "Box set: discs 1, 3 of 4 ripped — still to rip: 2, 4")
        for i, k in ((2, "b"), (4, "d")):
            s.record_disc(k, f"D{i}", [], i)
        self.assertTrue(s.box_progress().endswith("complete"))

    def test_saved_and_loaded(self):
        with tempfile.TemporaryDirectory() as d:
            store = SessionStore(Path(d))
            s = store.start("Show", 1)
            s.box_discs = 6
            s.record_disc("a", "D2", [3], 2)
            store.save(s)
            again = store.active()
            self.assertEqual((again.box_discs, again.box_progress()[:30]), (6, "Box set: disc 2 of 6 ripped — "))


class RetryTests(unittest.TestCase):
    def test_second_try_with_more_read_retries(self):
        from unittest import mock
        from discrip import makemkv, mkvsettings
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d))
            backend = mkvsettings.settings_backend(cfg.makemkv.settings_file)
            seen, calls = [], []
            raw = Path(d) / "raw"
            raw.mkdir()

            def rip(*a, stats=None, **k):
                calls.append(1)
                seen.append(backend.read([mkvsettings.KEY_READ_RETRIES]).get(mkvsettings.KEY_READ_RETRIES))
                if len(calls) == 1:
                    (raw / "half_t00.mkv").write_bytes(b"x")
                    stats["read_errors"] = stats.get("read_errors", 0) + 5
                    raise makemkv.MakeMKVError("failed")
                out = raw / "whole_t00.mkv"
                out.write_bytes(b"y")
                return out
            sc = SimpleNamespace(stats={}, source="disc:0")
            tools = SimpleNamespace(makemkvcon="x")
            with mock.patch.object(makemkv, "rip_title", rip):
                out = pipeline._rip_with_retry(cfg, tools, sc, SimpleNamespace(id=0), raw, [], ScriptedUI())
            self.assertEqual(out.name, "whole_t00.mkv")
            self.assertEqual(seen, ["10", str(pipeline.RETRY_READS)])     # few re-reads first, many on the retry
            self.assertFalse((raw / "half_t00.mkv").exists())
            self.assertIsNone(backend.read([mkvsettings.KEY_READ_RETRIES]).get(mkvsettings.KEY_READ_RETRIES))

    def test_own_high_retry_count_is_used_only_on_the_second_try(self):
        # MakeMKV set to 99 re-reads: the first try still uses 10 (fast), the retry uses the 99
        from unittest import mock
        from discrip import makemkv, mkvsettings
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d))
            backend = mkvsettings.settings_backend(cfg.makemkv.settings_file)
            backend.write({mkvsettings.KEY_READ_RETRIES: "99"})
            seen = []
            raw = Path(d) / "raw"
            raw.mkdir()

            def rip(*a, stats=None, **k):
                seen.append(backend.read([mkvsettings.KEY_READ_RETRIES]).get(mkvsettings.KEY_READ_RETRIES))
                if len(seen) == 1:
                    stats["read_errors"] = 3
                    raise makemkv.MakeMKVError("failed")
                out = raw / "ok_t00.mkv"
                out.write_bytes(b"y")
                return out
            with mock.patch.object(makemkv, "rip_title", rip):
                pipeline._rip_with_retry(cfg, SimpleNamespace(makemkvcon="x"), SimpleNamespace(stats={}, source="disc:0"),
                                         SimpleNamespace(id=0), raw, [], ScriptedUI())
            self.assertEqual(seen, ["10", "99"])
            self.assertEqual(backend.read([mkvsettings.KEY_READ_RETRIES])[mkvsettings.KEY_READ_RETRIES], "99")

    def test_read_retries_zero_leaves_makemkv_alone(self):
        from unittest import mock
        from discrip import makemkv, mkvsettings
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d), makemkv={"read_retries": 0})
            backend = mkvsettings.settings_backend(cfg.makemkv.settings_file)
            backend.write({mkvsettings.KEY_READ_RETRIES: "99"})
            seen = []
            raw = Path(d) / "raw"
            raw.mkdir()

            def rip(*a, stats=None, **k):
                seen.append(backend.read([mkvsettings.KEY_READ_RETRIES]).get(mkvsettings.KEY_READ_RETRIES))
                out = raw / "ok_t00.mkv"
                out.write_bytes(b"y")
                return out
            with mock.patch.object(makemkv, "rip_title", rip):
                pipeline._rip_with_retry(cfg, SimpleNamespace(makemkvcon="x"), SimpleNamespace(stats={}, source="disc:0"),
                                         SimpleNamespace(id=0), raw, [], ScriptedUI())
            self.assertEqual(seen, ["99"])

    def test_failure_without_read_errors_is_not_retried(self):
        from unittest import mock
        from discrip import makemkv
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d))
            calls = []

            def rip(*a, stats=None, **k):
                calls.append(1)
                raise makemkv.MakeMKVError("failed")
            sc = SimpleNamespace(stats={}, source="disc:0")
            with mock.patch.object(makemkv, "rip_title", rip), self.assertRaises(makemkv.MakeMKVError):
                pipeline._rip_with_retry(cfg, SimpleNamespace(makemkvcon="x"), sc, SimpleNamespace(id=0),
                                         Path(d), [], ScriptedUI())
            self.assertEqual(len(calls), 1)


class PosterTests(unittest.TestCase):
    def test_poster_from_tmdb(self):
        def fetch(url, data, headers, timeout):
            if "/search/movie" in url:
                return json.dumps({"results": [{"poster_path": "/p.jpg"}]}).encode()
            self.assertTrue(url.endswith("/w500/p.jpg"))
            return b"JPEG"
        self.assertEqual(series.tmdb_poster("KEY", "movie", "Alien", 1979, fetch), b"JPEG")
        self.assertEqual(series.tmdb_poster("", "movie", "Alien"), b"")
        self.assertEqual(series.tmdb_poster("KEY", "tv", "X", fetch=lambda *a: b"not json"), b"")
