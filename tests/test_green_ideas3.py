"""Episodes per disc from other seasons, two seasons on one disc, openings and endings, the season's list
in the review, a slow drive, TMDB's list kept longer, a disc that comes out, episodes by the opening music."""

import json
import os
import random
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import dubmatch, makemkv, pipeline, playlist, seasonhelp, series, theme, thediscdb
from discrip.series import EpisodePlan, Session
from tests import test_pipeline
from tests.helpers import hms, make_disc, make_title
from tests.test_pipeline import ScriptedUI


def season(n, per_disc, **kw):
    s, first = Session("Show", n, **kw), 1
    for i, count in enumerate(per_disc, 1):
        s.record_disc(f"S{n}D{i}", f"SHOW_S{n}_D{i}", list(range(first, first + count)))
        first += count
    return s


class PerDiscTests(unittest.TestCase):
    def test_count_from_other_seasons(self):
        now = Session("Show", 3)
        self.assertEqual(seasonhelp.learned_count([season(1, [4, 4, 3]), season(2, [4, 4, 4]), now], now, 2), 4)
        self.assertEqual(seasonhelp.learned_count([season(1, [4, 4, 3]), season(2, [4, 4, 4]), now], now, 3), 0)
        self.assertEqual(seasonhelp.learned_count([season(1, [4]), now], now, None), 0)
        self.assertEqual(seasonhelp.learned_count([Session("Other", 1), now], now, 1), 0)

    def test_first_episode_out_of_turn(self):
        old, now = season(1, [4, 4, 3]), Session("Show", 2)
        self.assertEqual(seasonhelp.learned_first([old, now], now, 3), 9)
        self.assertIsNone(seasonhelp.learned_first([old, now], now, 1))          # in turn
        now.record_disc("c", "SHOW_S2_D3", [9, 10, 11])
        self.assertEqual(seasonhelp.learned_first([old, now], now, 1), 1)        # disc 1 after disc 3
        self.assertEqual(seasonhelp.learned_first([old, now], now, 2), 5)
        now.record_disc("b", "SHOW_S2_D2", [5, 6, 7, 8])
        self.assertIsNone(seasonhelp.learned_first([old, now], now, 3, "c"))     # disc 2 is there: in turn

    def test_a_box_numbered_all_the_way_through_tells_nothing(self):
        now = Session("Show", 2)
        self.assertIsNone(seasonhelp.learned_first([season(1, [4, 4, 4, 4]), now], now, 5))

    def test_your_own_first_episode_stays(self):
        now = Session("Show", 2, next_episode=7)
        self.assertIsNone(seasonhelp.learned_first([season(1, [4, 4, 4]), now], now, 2))


def plans_of(*minutes, first=1, season=1):
    return [EpisodePlan(SimpleNamespace(id=i, duration=int(m * 60), chapters=0), True, season, first + i)
            for i, m in enumerate(minutes)]


class TwoSeasonsTests(unittest.TestCase):
    def setUp(self):
        self.s = Session("Show", 1, tmdb_id=5, episode_titles={str(n): f"One {n}" for n in range(1, 11)},
                         titles_source="tmdb", episode_runtimes=[45] * 9 + [50])
        self.next = Session("Show", 2, episode_titles={str(n): f"Two {n}" for n in range(1, 11)},
                            episode_runtimes=[58, 44, 45, 45])

    def move(self, plans):
        return seasonhelp.next_season_starts(plans, self.s, self.s.episode_runtimes, lambda: self.next)

    def test_the_next_season_starts_on_this_disc(self):
        plans = plans_of(45, 50, 58, 44, first=9)
        self.assertEqual(self.move(plans), 2)
        self.assertEqual([p.code for p in plans], ["S01E09", "S01E10", "S02E01", "S02E02"])
        series.renumber(plans, series.first_number(plans, 1))                    # Renumber in the review
        series.apply_known_titles(plans, self.s)
        self.assertEqual([(p.code, p.episode_title) for p in plans],
                         [("S01E09", "One 9"), ("S01E10", "One 10"), ("S02E01", "Two 1"), ("S02E02", "Two 2")])
        self.assertEqual(series.validate_plan(plans), [])

    def test_left_alone(self):
        for minutes in ((45, 50, 58), (45, 50, 30, 30), (45, 45, 45, 58, 44), (58, 44)):
            plans = plans_of(*minutes, first=9 if len(minutes) != 2 else 11)
            self.assertEqual(self.move(plans), 0, minutes)
        self.next.record_disc("x", "SHOW_S2_D1", [1, 2])                         # season 2 is begun already
        self.assertEqual(self.move(plans_of(45, 50, 58, 44, first=9)), 0)


class CreditlessTests(unittest.TestCase):
    def extras(self, *seconds):
        return [EpisodePlan(SimpleNamespace(id=i, duration=s), False, 1, kind="extra", note="extra (short)")
                for i, s in enumerate(seconds)]

    def names(self, *seconds, language="jpn"):
        plans = self.extras(*seconds)
        seasonhelp.name_creditless(plans, language)
        return [p.episode_title for p in plans]

    def test_names(self):
        self.assertEqual(self.names(90, 90), ["Creditless Opening", "Creditless Ending"])
        self.assertEqual(self.names(90, 91, 90, 90, 300), ["Creditless Opening 1", "Creditless Opening 2",
                                                           "Creditless Ending 1", "Creditless Ending 2", ""])
        self.assertEqual(self.names(90, 90, 90)[2], "Creditless Opening or Ending 3")
        self.assertEqual(self.names(90, 105), ["", ""])                          # not the same kind of thing
        self.assertEqual(self.names(90, 90, language="eng"), ["", ""])


class TmdbKeptTests(unittest.TestCase):
    def ask(self, age_days, air_date):
        url = f"https://api.themoviedb.org/3/tv/1/season/{age_days}?d={air_date}"
        body = json.dumps({"episodes": [{"air_date": air_date, "name": "A"}]}).encode()
        calls = []
        with mock.patch.object(thediscdb, "_download", side_effect=lambda *a: calls.append(1) or body):
            thediscdb._urllib_fetch(url, None, {}, 10)
            old = time.time() - age_days * 86400
            os.utime(thediscdb._tmdb_cache_file(url), (old, old))
            thediscdb._urllib_fetch(url, None, {}, 10)
        return len(calls)

    def test_a_finished_season_is_kept_a_month(self):
        self.assertEqual(self.ask(20, "2004-09-22"), 1)
        self.assertEqual(self.ask(31, "2004-09-22"), 2)
        self.assertEqual(self.ask(20, time.strftime("%Y-%m-%d")), 2)             # still being shown
        self.assertEqual(self.ask(20, ""), 2)


class SlowDriveTests(unittest.TestCase):
    def feed(self, speeds, title=1):
        from discrip.gui.newview import SlowWatch
        now = [0.0]
        w, out = SlowWatch(lambda: now[0]), []
        for s in speeds:
            now[0] += 5
            out.append(w.feed(title, s))
        return [x for x in out if x is not None]

    def test_told_once(self):
        told = self.feed([20e6] * 60 + [2e6] * 60)
        self.assertEqual(len(told), 1)
        self.assertLess(told[0], 0.35)

    def test_ordinary_ups_and_downs(self):
        self.assertEqual(self.feed([20e6] * 60 + [12e6] * 60), [])
        self.assertEqual(self.feed([20e6] * 60 + [1e6] * 3 + [20e6] * 30), [])   # a short stop
        self.assertEqual(self.feed([2e6] * 100), [])                             # slow from the start


# --------------------------------------------------------------------------- the opening music

def sound(starts, total, same=True, gap=2.0, seed=1):
    """decode() for a title whose episodes start at `starts`: talk, then the same song 60 s in."""
    rng = random.Random(seed)
    song = [rng.choice((300, 2000, 9000)) for _ in range(90 * 4)]
    level = [rng.choice((200, 800, 3000)) for _ in range(int(total * 4))]
    for s in starts:
        for i in range(int(gap * 4)):
            for at in (int(s * 4) + i - int(gap * 2),):
                if 0 <= at < len(level):
                    level[at] = 0
        for i, v in enumerate(song):
            at = int((s + 60) * 4) + i
            if at < len(level):
                level[at] = v if same else rng.choice((300, 2000, 9000))

    def decode(start, seconds):
        out = []
        for i in range(int(seconds * 4)):
            at = int(start * 4) + i
            out += [level[at] if 0 <= at < len(level) else 0] * 2
        return out
    return decode


class ThemeTests(unittest.TestCase):
    def find(self, decode, total, count):
        with mock.patch.object(theme, "loudness", lambda s: dubmatch.loudness(s, rate=8)):
            return theme.find_starts(decode, total, count, 900, 5400)

    def test_cuts_where_the_music_says(self):
        starts = [0, 1390, 2830, 4200]
        cuts = self.find(sound(starts, 5650), 5650, 4)
        self.assertIsNotNone(cuts)
        for got, want in zip(cuts, starts[1:]):
            self.assertAlmostEqual(got, want, delta=1.0)

    def test_no_music_or_no_silence_means_no_cut(self):
        self.assertIsNone(self.find(sound([0, 1390, 2830], 4200, same=False), 4200, 3))
        self.assertIsNone(self.find(sound([0, 1390, 2830], 4200, gap=0.0), 4200, 3))

    def test_only_a_dvd_with_vlc(self):
        info = make_disc([make_title(0, 4 * 1400, chapters=1), make_title(1, 1400)])
        cfg = SimpleNamespace(series=SimpleNamespace(min_episode_seconds=900, max_episode_seconds=5400))
        plans = [EpisodePlan(info.title(1), True, 1, 1)]
        for kind, vlc, want in (("dvd", True, 4), ("dvd", False, 0), ("bluray", True, 0)):
            sc = SimpleNamespace(info=info, kind=kind, mount=None)
            with mock.patch.object(theme, "available", return_value=vlc):
                self.assertEqual(pipeline.guess_play_all_count(cfg, sc, plans), want)
                if want:
                    tid, parts = pipeline.play_all_parts(cfg, sc, want)
                    self.assertTrue(tid == 0 and all(p.by_theme for p in parts))


# --------------------------------------------------------------------------- whole rips

def ep(name, seconds, n, chapters=8, lang="eng"):
    return {"name": name, "duration": hms(seconds), "size": "1 GB", "bytes": 1_000_000_000, "chapters": chapters,
            "file": f"{n:05d}.mpls", "segments": str(n), "streams": [
                ["Video", "", "", "V_MPEG2", "MPEG-2", 0, ""], ["Audio", lang, "x", "A_AC3", "DD", 0, "2.0"],
                ["Subtitles", "eng", "English", "S_VOBSUB", "VobSub", 0, ""]]}


class WholeRipTests(test_pipeline.Base):
    def disc(self, label, titles, **kw):
        self.use_disc({"name": label, "volume": label, "titles": titles, **kw})

    def rip(self, ui=None, **kw):
        return pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(mode="series", **kw),
                                 ui or ScriptedUI())

    def store(self):
        return series.SessionStore(self.cfg.state_dir)

    def test_two_seasons_on_a_disc(self):
        store = self.store()
        s = store.start("Show", 1, 9)
        s.tmdb_id, s.titles_source, s.episode_runtimes = 5, "tmdb", [45] * 9 + [50]
        s.episode_titles = {str(n): f"One {n}" for n in range(1, 11)}
        store.save(s)
        s2 = Session("Show", 2, tmdb_id=5, titles_source="tmdb", episode_runtimes=[58, 44, 45],
                     episode_titles={"1": "Two 1", "2": "Two 2", "3": "Two 3"})
        store.save(s2)
        self.disc("SHOW_D3", [ep("a", 2700, 1), ep("b", 3000, 2), ep("c", 3480, 3), ep("d", 2640, 4)])
        res = self.rip()
        self.assertEqual([j.label for j in res.jobs], ["Show S01E09 One 9", "Show S01E10 One 10", "Show S02E01 Two 1",
                                                       "Show S02E02 Two 2"])
        active = store.active()
        self.assertEqual((active.season, active.next_episode), (2, 3))           # the next disc goes on there
        one = store.load("Show-S01.json")
        self.assertEqual([d["episodes"] for d in one.discs.values()], [[9, 10]])
        self.assertEqual([d["episodes"] for d in active.discs.values()], [[1, 2]])

    def test_disc_3_before_disc_2(self):
        store = self.store()
        store.save(season(1, [2, 2, 2]))
        store.start("Show", 2, 1)
        self.disc("SHOW_S2_D3", [ep("a", 2700, 1), ep("b", 2710, 2)])
        self.assertEqual([j.label for j in self.rip().jobs], ["Show S02E05", "Show S02E06"])
        self.disc("SHOW_S2_D1", [ep("a", 2720, 1), ep("b", 2730, 2)])
        self.assertEqual([j.label for j in self.rip().jobs], ["Show S02E01", "Show S02E02"])

    def comes_out(self, ui, after=1):
        real, count = pipeline._rip_and_verify, []

        def rip(*a, **kw):
            count.append(1)
            if len(count) == after + 1:
                raise makemkv.MakeMKVError("the drive has no disc")
            return real(*a, **kw)
        states = iter([False, True, True, True, True])
        real_drive = pipeline.identify.resolve_drive

        def drive(tool, source):
            d = real_drive(tool, source)
            if len(count) == after + 1 and d is not None:
                d.state = 2 if next(states, True) else 0
            return d
        with mock.patch.object(pipeline, "_rip_and_verify", rip), \
                mock.patch.object(pipeline.identify, "resolve_drive", drive):
            return self.rip(ui)

    def test_the_disc_comes_out_and_goes_back_in(self):
        self.store().start("Show", 1, 1)
        self.disc("SHOW_S1_D1", [ep("a", 2700, 1), ep("b", 2710, 2), ep("c", 2720, 3)])
        ui = ScriptedUI(confirm=True)
        res = self.comes_out(ui)
        self.assertEqual([j.label for j in res.jobs], ["Show S01E01", "Show S01E02", "Show S01E03"])
        self.assertEqual(len(self.queue.jobs), 3)                                # nothing twice
        self.assertEqual(len([k for k, _ in ui.asked if k == "review"]), 1)      # accepted once
        self.assertEqual(len([q for k, q in ui.asked if k == "confirm" and "came out" in q]), 1)
        s = self.store().active()
        self.assertEqual([d["episodes"] for d in s.discs.values()], [[1, 2, 3]])
        known = json.loads((self.cfg.state_dir / "known_discs.json").read_text(encoding="utf-8"))
        self.assertEqual([e["episode"] for e in next(iter(known.values()))["episodes"]], [1, 2, 3])

    def test_no_stops_the_rip(self):
        self.store().start("Show", 1, 1)
        self.disc("SHOW_S1_D1", [ep("a", 2700, 1), ep("b", 2710, 2)])
        with self.assertRaises(makemkv.MakeMKVError):
            self.comes_out(ScriptedUI(confirm=None))
        self.assertEqual(len(self.queue.jobs), 1)

    def play_all(self, cuts):
        self.store().start("Show", 1, 1)
        self.disc("SHOW_S1_D1", [ep("all", 5600, 1, chapters=1), ep("one", 1400, 2)], type="DVD disc")
        with mock.patch.object(theme, "available", return_value=True), \
                mock.patch("discrip.vlcplay.find_vlc", return_value="vlc"), \
                mock.patch.object(theme, "find_starts", return_value=cuts):
            return self.rip()

    def test_a_dvd_without_chapter_marks_is_cut_by_its_music(self):
        res = self.play_all([1390.0, 2810.0, 4200.0])
        self.assertEqual([j.label for j in res.jobs], [f"Show S01E0{n}" for n in (1, 2, 3, 4)])
        self.assertEqual([round(j.expected_duration) for j in res.jobs], [1390, 1420, 1390, 1400])

    def test_when_the_music_doesnt_say_it_stays_one_file(self):
        res = self.play_all(None)
        self.assertEqual([j.label for j in res.jobs], ["Show S01E01-E04"])
        self.assertIn("one file", res.flagged)
        self.assertTrue(Path(res.jobs[0].src).is_file())
        self.assertEqual([d["episodes"] for d in self.store().active().discs.values()], [[1, 2, 3, 4]])


class ReviewListTests(unittest.TestCase):
    def test_the_seasons_list_beside_the_disc(self):
        from PySide6.QtWidgets import QApplication
        from discrip.gui.dialogs import EpisodeReviewDialog
        app = QApplication.instance() or QApplication([])
        s = Session("Show", 1, episode_titles={"1": "A", "2": "B", "3": "C"}, episode_runtimes=[45, 44, 50])
        plans = [EpisodePlan(make_title(i, 2700), True, 1, 2 + i) for i in range(2)]
        d = EpisodeReviewDialog(plans, "Show", "{episode_title}", 2, s)
        rows = [d.season_list.topLevelItem(i) for i in range(3)]
        self.assertEqual([(r.text(0), r.text(1), r.text(2)) for r in rows],
                         [("1", "A", "45 min"), ("2", "B", "44 min"), ("3", "C", "50 min")])
        self.assertEqual([r.font(1).bold() for r in rows], [False, True, True])
        d.tree.topLevelItem(1).setCheckState(0, d.tree.topLevelItem(1).checkState(0).__class__.Unchecked)
        self.assertEqual([r.font(1).bold() for r in rows], [False, True, False])
        self.assertIsNone(EpisodeReviewDialog(plans, "Show", "{episode_title}", 2, Session("Show", 1)).season_list)
        d.deleteLater()
        app.processEvents()


del test_pipeline


if __name__ == "__main__":
    unittest.main()
