"""How many episodes a season has: the discs decide, not an online list. Lost season 1 is 25 episodes on the
discs; TMDB lists 24 (the last of 87 minutes) and its DVD order had a bonus clip in place 25."""

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from discrip import epcheck, pipeline, series
from discrip.series import EpisodePlan, Session, SessionStore
from discrip.titlepick import KnownDiscs
from tests import test_pipeline
from tests.helpers import make_config

AIRED = [42, 41, 44, 43, 43, 43, 44, 44, 44, 43, 43, 44, 44, 44, 42, 44, 44, 44, 43, 44, 44, 44, 44, 87]
NAMES = [f"Name {n}" for n in range(1, 23)] + ["Exodus (1)", "Exodus (2)"]
CLIP = {"season_number": 0, "episode_number": 40, "name": "Lost: On Location - Exodus (S1)", "runtime": 9,
        "overview": 'A behind the scenes look at the season 1 finale, "Exodus".'}
LISTED = [{"season_number": 1, "episode_number": n, "name": name, "runtime": m, "overview": f"About {name}"}
          for n, (name, m) in enumerate(zip(NAMES, AIRED), 1)]
# TheDiscDB's lengths of the season, and the titles of its last disc (in disc order, the short ones left out)
LENGTHS = [2540, 2424, 2611, 2567, 2549, 2572, 2604, 2599, 2596, 2575, 2539, 2600, 2604, 2602, 2504, 2605, 2590,
           2595, 2568, 2602, 2602, 2602, 2604, 2589, 2604]
DISCDB = {(1, n): [s] for n, s in enumerate(LENGTHS, 1)}
DISC7 = [("00200.mpls", 4382, 5), ("00221.mpls", 3011, 8), ("00437.mpls", 2589, 7), ("00438.mpls", 2604, 7),
         ("00507.mpls", 1479, 13), ("00521.mpls", 3768, 12), ("00545.mpls", 1381, 1), ("00547.mpls", 2002, 1)]


def tmdb(dvd=True):
    """TMDB as it answers for Lost."""
    def fetch(url, data=None, headers=None, timeout=10):
        path = url.split("?")[0]
        if path.endswith("/episode_groups"):
            return json.dumps({"results": [{"id": "g", "type": 3}] if dvd else []}).encode()
        if path.endswith("/episode_group/g"):
            eps = [{**e, "order": i} for i, e in enumerate([*LISTED, CLIP])]
            return json.dumps({"groups": [{"order": 1, "episodes": eps}]}).encode()
        if path.endswith("/season/1"):
            return json.dumps({"episodes": LISTED}).encode()
        if path.endswith("/tv/4607"):
            return json.dumps({"id": 4607, "original_language": "en", "original_name": "Lost",
                               "first_air_date": "2004-09-22"}).encode()
        raise OSError(f"not in this test: {path}")
    return fetch


def plans_of(*seconds, first=1):
    return [EpisodePlan(SimpleNamespace(id=i, duration=s, chapters=0), True, 1, first + i)
            for i, s in enumerate(seconds)]


class ListTests(unittest.TestCase):
    def session(self, **kw):
        return Session("Lost", 1, tmdb_id=4607, year=2004, **kw)

    def test_a_clip_in_the_dvd_order_is_no_episode(self):
        s = self.session()
        titles = series.tmdb_dvd_titles("k", s, tmdb())
        self.assertEqual((len(titles), titles["24"], titles["25"]), (25, "Exodus (2)", "Exodus (3)"))
        s.titles_source = "tmdb-dvd"
        self.assertEqual(series.season_runtimes(s, "k", tmdb())[-3:], [44, 44, 43])

    def test_clips_go_and_real_specials_stay(self):
        eps = [{"season_number": 1, "name": n, "runtime": 44} for n in "ABC"]
        special = {"season_number": 0, "name": "The Unaired Episode", "runtime": 43}
        named = {"season_number": 0, "name": "Lost: On Location - Happily Ever After (S6)", "runtime": None}
        self.assertEqual([e["name"] for e in series.without_extras([*eps, special, named])],
                         ["A", "B", "C", "The Unaired Episode"])
        making = {"season_number": 1, "name": "The Making Of a Man", "runtime": 44}     # an episode of the season
        self.assertIn(making, series.without_extras([*eps, making]))

    def test_part_names(self):
        self.assertEqual(series.part_names("Exodus (2)"), ("Exodus (2)", "Exodus (3)"))
        self.assertEqual(series.part_names("The Finale, Part 1"), ("The Finale, Part 1", "The Finale, Part 2"))
        self.assertEqual(series.part_names("The End"), ("The End (1)", "The End (2)"))
        self.assertEqual(series.part_names("Apollo 13"), ("Apollo 13 (1)", "Apollo 13 (2)"))

    def test_a_clips_name_saved_earlier_is_looked_up_again(self):
        titles = {**{str(n): v for n, v in enumerate(NAMES, 1)}, "25": CLIP["name"]}
        s = self.session(episode_titles=titles, titles_source="tmdb-dvd", episode_runtimes=list(AIRED))
        cfg = SimpleNamespace(series=SimpleNamespace(episode_order="dvd", episode_titles="thediscdb"),
                              tmdb=SimpleNamespace(api_key="k"), imdb=SimpleNamespace(enabled=False))
        self.assertTrue(series.fill_titles(s, cfg, tmdb()))
        self.assertEqual(s.episode_titles["25"], "Exodus (3)")
        self.assertEqual(len(series.season_runtimes(s, "k", tmdb())), 25)

    def aired(self):
        return self.session(episode_titles={str(n): v for n, v in enumerate(NAMES, 1)}, titles_source="tmdb",
                            episode_runtimes=list(AIRED))

    def test_another_releases_lengths_show_25(self):
        s = self.aired()
        self.assertTrue(series.fit_to_discs(s, plans_of(2540, 2424, 2611), DISCDB))       # already on disc 1
        self.assertEqual((series.season_length(s), s.episode_titles["25"]), (25, "Exodus (3)"))
        self.assertFalse(series.fit_to_discs(s, plans_of(2540, 2424, 2611), DISCDB))      # once is enough

    def test_the_disc_alone_shows_25(self):
        s = self.aired()
        plans = plans_of(2602, 2604, 2589, 2604, first=22)
        self.assertTrue(series.fit_to_discs(s, plans))
        self.assertEqual(series.drop_non_episodes(plans, s.episode_runtimes), [])
        self.assertEqual([p.episode for p in plans], [22, 23, 24, 25])

    def test_a_disc_with_the_finale_in_one_keeps_24(self):
        s = self.aired()
        self.assertFalse(series.fit_to_discs(s, plans_of(2602, 2604, 5193, first=22)))
        self.assertFalse(series.fit_to_discs(s, plans_of(2602, 2602, 2604, first=21)))    # the finale is on the next
        self.assertEqual(series.season_length(s), 24)

    def test_names_after_a_split_move_up(self):
        s = Session("Show", 1, episode_titles={"1": "Pilot", "2": "Two", "3": "Three", "4": "Four"},
                    episode_runtimes=[88, 44, 44, 44])
        self.assertTrue(series.fit_to_discs(s, plans_of(2640, 2630, 2645, 2640)))
        self.assertEqual(s.episode_titles, {"1": "Pilot (1)", "2": "Pilot (2)", "3": "Two", "4": "Three", "5": "Four"})
        self.assertEqual(s.episode_runtimes, [44, 44, 44, 44, 44])

    def test_exact_lengths_only_when_sure(self):
        short = {k: v for k, v in DISCDB.items() if k[1] <= 20}        # a list that stops halfway
        plans = plans_of(2568, 2602, 2650, 2590, first=19)
        self.assertEqual(series.match_among_extras(plans, short, 1, 19, 25), [])
        self.assertTrue(all(p.include for p in plans))                 # 21 and 22 aren't thrown away
        self.assertEqual(series.match_among_extras(plans_of(2589, first=24), DISCDB, 1, 24, 25), [])

    def test_the_subtitle_check_gives_both_halves_their_text(self):
        summ = {n: f"\n{v}\nAbout {v}" for n, v in enumerate(NAMES, 1)}
        titles = {str(n): v for n, v in enumerate([*NAMES, "Exodus (3)"], 1)}
        got = epcheck.for_the_discs(summ, titles)
        self.assertEqual((len(got), got[25], got[23]), (25, summ[24], summ[23]))
        self.assertIs(epcheck.for_the_discs(summ, {}), summ)


class LostLastDiscTests(test_pipeline.Base):
    """The rip itself, with the lengths of LOST_SEASON1_DISC7: two episodes among documentaries."""

    def rip(self, dvd=True, discdb=True, saved=None):
        titles = []
        for i, (name, s, chapters) in enumerate(DISC7):
            t = test_pipeline.ep(f"T{i}", 1, name, str(100 + i))
            titles.append({**t, "duration": f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}", "chapters": chapters,
                           "bytes": 5_000_000_000 + i * 10_000_000})
        self.use_disc({"name": "Lost", "volume": "LOST_SEASON1_DISC7", "titles": titles})
        cfg = make_config(self.dir, handbrake={"preset_file": str(test_pipeline.PRESET), "preset_name": "My Preset"},
                          tmdb={"api_key": "k"}, thediscdb={"enabled": discdb}, behavior={"check_episodes": False})
        store = SessionStore(cfg.state_dir)
        s = store.start("Lost", 1, 24, 2004)
        s.tmdb_id = 4607
        for k, v in (saved or {}).items():
            setattr(s, k, v)
        store.save(s)
        client = SimpleNamespace(show_episode_lengths=lambda *a: DISCDB, lookup=lambda *a, **k: None)
        ui = test_pipeline.ScriptedUI()
        with mock.patch("discrip.series._urllib_fetch", tmdb(dvd)), \
                mock.patch("discrip.identify.thediscdb_client", return_value=client), \
                mock.patch("discrip.lookup.show_films", return_value=[]), \
                mock.patch("discrip.lookup.find_movie", return_value=None):
            pipeline.rip_disc(cfg, self.tools, self.queue, pipeline.RipOptions(mode="series"), ui)
        return [j.label for j in self.queue.jobs], cfg

    WANT = ["Lost S01E24 Exodus (2)", "Lost S01E25 Exodus (3)"]

    def test_exact_lengths(self):
        self.assertEqual(self.rip()[0], self.WANT)

    def test_without_a_dvd_order(self):
        self.assertEqual(self.rip(dvd=False)[0], self.WANT)

    def test_without_thediscdb(self):
        self.assertEqual(self.rip(discdb=False)[0], self.WANT)

    def test_with_only_tmdbs_24(self):
        self.assertEqual(self.rip(dvd=False, discdb=False)[0], self.WANT)

    def test_the_session_an_older_discrip_left(self):
        titles = {**{str(n): v for n, v in enumerate(NAMES, 1)}, "25": CLIP["name"]}
        saved = {"episode_titles": titles, "titles_source": "tmdb-dvd", "episode_runtimes": list(AIRED)}
        self.assertEqual(self.rip(saved=saved)[0], self.WANT)

    def test_a_remembered_wrong_name_is_replaced(self):
        cfg = make_config(self.dir)
        eps = [{"source_file": f, "duration": s, "season": 1, "episode": n, "episode_last": None,
                "episode_title": t, "kind": "episode"}
               for f, s, n, t in (("00437.mpls", 2589, 24, "Exodus (2)"), ("00438.mpls", 2604, 25, CLIP["name"]))]
        KnownDiscs(cfg.state_dir / "known_discs.json").put(None, "LOST_SEASON1_DISC7",
                                                           {"name": "Lost", "season": 1, "episodes": eps})
        self.assertEqual(self.rip()[0], self.WANT)


if __name__ == "__main__":
    unittest.main()
