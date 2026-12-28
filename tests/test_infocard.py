"""About this disc: the film's facts, and the season's episode list with this disc's episodes marked."""

import json
import time
import unittest
from pathlib import Path
from unittest import mock

from discrip import discinfo
from discrip.pipeline import RipOptions, rip_disc
from discrip.series import EpisodePlan, Session, SessionStore
from tests import test_pipeline, test_window_fit
from tests.helpers import make_config, make_title

ALIEN = {"id": 348, "title": "Alien", "original_title": "Alien", "original_language": "en", "release_date": "1979-05-25",
         "tagline": "In space no one can hear you scream.", "overview": "The crew of the Nostromo meets <something>.",
         "runtime": 117, "vote_average": 8.16, "vote_count": 15000,
         "genres": [{"name": "Horror"}, {"name": "Science Fiction"}],
         "spoken_languages": [{"iso_639_1": "en", "english_name": "English"}],
         "production_countries": [{"name": "United Kingdom"}], "production_companies": [{"name": "Brandywine"}],
         "credits": {"cast": [{"name": "Tom Skerritt"}, {"name": "Sigourney Weaver"}],
                     "crew": [{"name": "Somebody", "job": "Producer"}, {"name": "Ridley Scott", "job": "Director"}]},
         "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [{"certification": "R"}]},
                                       {"iso_3166_1": "DK", "release_dates": [{"certification": ""},
                                                                              {"certification": "15"}]}]}}
SEASON = {"show": "Matador", "season": 1, "year": 1978, "tmdb_id": 5, "minutes": [50, 52, 49, 51, 48, 0],
          "titles": {n: f"Title {n}" for n in range(1, 7)}, "dvd_order": False}


def fake_tmdb(url, data, headers, timeout):
    if "/search/movie" in url:
        return json.dumps({"results": [ALIEN]}).encode()
    if "/movie/348" in url:
        return json.dumps(ALIEN).encode()
    raise OSError("not in this test")


def plan(tid, episode, minutes=50, include=True, **kw):
    return EpisodePlan(make_title(tid, minutes * 60), include, kw.pop("season", 1), episode, **kw)


class FactsTests(unittest.TestCase):
    def cfg(self, **sections):
        return make_config(Path("/nowhere"), **sections)

    def test_film_facts(self):
        facts = discinfo.film_facts(self.cfg(tmdb={"api_key": "k"}), "Alien", 1979, fake_tmdb)
        rows = dict(facts.rows)
        self.assertEqual(rows["Genre"], "Horror, Science Fiction")
        self.assertEqual(rows["Runtime"], "1 h 57 min")
        self.assertEqual(rows["Rating"], "8.2 of 10 on TMDB")
        self.assertEqual(rows["Age limit"], "15 (DK)")
        self.assertEqual(rows["Director"], "Ridley Scott")
        self.assertEqual(rows["Cast"], "Tom Skerritt, Sigourney Weaver")
        self.assertNotIn("Original title", rows)                             # the same as its name
        self.assertTrue(facts.overview)

    def test_no_answer_is_only_the_name(self):
        def down(*_a):
            raise OSError("no network")
        for cfg in (self.cfg(tmdb={"api_key": "k"}), self.cfg()):
            facts = discinfo.film_facts(cfg, "Alien", 1979, down)
            self.assertEqual((facts.name, facts.year, facts.rows), ("Alien", 1979, []))

    def test_runtime_in_words(self):
        self.assertEqual([discinfo.fmt_runtime(m) for m in (45, 60, 117)], ["45 min", "1 h", "1 h 57 min"])


class SeasonTests(unittest.TestCase):
    def codes(self, rows):
        return [r.code for r in rows]

    def test_on_this_disc_and_not(self):
        plans = [plan(1, 2, 53), plan(0, 1), plan(4, 3, include=False, note="skipped: play all"),
                 plan(5, None, 8, kind="extra")]
        here, rest = discinfo.split_season(SEASON, plans, {1: "About one", 4: "About four"})
        self.assertEqual(self.codes(here), ["1", "2"])
        self.assertEqual([(r.title, r.minutes, r.overview) for r in here],
                         [("Title 1", 50, "About one"), ("Title 2", 53, "")])
        self.assertEqual(self.codes(rest), ["3", "4", "5", "6"])
        self.assertEqual((rest[1].minutes, rest[3].minutes), (51, 0))

    def test_double_episode_and_another_season(self):
        here, rest = discinfo.split_season(SEASON, [plan(0, 1, 100, episode_last=2), plan(1, 1, season=2)])
        self.assertEqual(self.codes(here), ["1-2", "S02E01"])
        self.assertEqual(here[0].title, "Title 1 / Title 2")
        self.assertEqual(self.codes(rest), ["3", "4", "5", "6"])             # season 2's episode 1 isn't this one's

    def test_left_out_because_you_have_it_is_still_on_the_disc(self):
        here, _ = discinfo.split_season(SEASON, [plan(0, 1, include=False, note="in your library"),
                                                 plan(1, 2, include=False, note="already ripped (resuming)")])
        self.assertEqual(self.codes(here), ["1", "2"])

    def test_text_follows_the_title_when_the_numbers_differ(self):
        """The Duel is episode 7 on IMDb and 8 on TMDB: it keeps its own text."""
        answer = {"episodes": [{"episode_number": 7, "name": "Matchmaker", "overview": "A love machine."},
                               {"episode_number": 8, "name": "The Duel", "overview": "Swords."}]}
        season = {**SEASON, "titles": {7: "The Duel", 8: "Matchmaker", 9: "Unknown"}}
        cfg = make_config(Path("/nowhere"), tmdb={"api_key": "k"})
        got = discinfo.season_overviews(cfg, season, lambda *a: json.dumps(answer).encode())
        self.assertEqual(got, {7: "Swords.", 8: "A love machine."})

    def test_season_list_is_a_copy(self):
        s = Session("Matador", 1, episode_titles={"0": "Pilot", "1": "One"}, episode_runtimes=[50])
        got = discinfo.season_list(s)
        s.episode_titles["2"] = "Two"
        self.assertEqual(got["titles"], {1: "One"})


class PipelineTests(test_pipeline.Base):
    def test_the_list_is_there_before_the_review(self):
        self.use_disc(test_pipeline.SERIES_DISC)
        store = SessionStore(self.cfg.state_dir)
        s = store.start("Matador", 1)
        s.episode_titles = {str(n): f"Title {n}" for n in range(1, 7)}
        store.save(s)
        ui, seen = test_pipeline.ScriptedUI(review=False), []
        ui.disc_details = lambda d: seen.append(dict(d))
        rip_disc(self.cfg, self.tools, self.queue, RipOptions(mode="series"), ui)
        last = [d for d in seen if d.get("season")][-1]
        here, rest = discinfo.split_season(last["season"], last["episode_plans"])
        self.assertEqual([r.title for r in here], ["Title 1", "Title 2", "Title 3", "Title 4"])
        self.assertEqual([r.title for r in rest], ["Title 5", "Title 6"])


@unittest.skipUnless(test_window_fit.HAVE_QT, "PySide6 not installed")
class CardTests(unittest.TestCase):
    _w = test_window_fit.WindowFitTests
    setUpClass, setUp, tearDown = classmethod(_w.setUpClass.__func__), _w.setUp, _w.tearDown
    open, close = _w.open, _w.close
    del _w

    def wait(self, test):
        end = time.time() + 10
        while not test() and time.time() < end:
            self.app.processEvents()
            time.sleep(0.02)
        self.assertTrue(test())

    def test_film(self):
        self.cfg.tmdb.api_key = "k"
        win = self.open()
        text = win.info_text.label.text
        self.assertIn("once a disc is scanned", text())
        with mock.patch("discrip.thediscdb._urllib_fetch", fake_tmdb), \
                mock.patch("discrip.series._urllib_fetch", fake_tmdb), mock.patch.object(win, "_load_poster"):
            win._on_details({"format": "Blu-ray"})
            win._on_identified("Alien", 1979, "movie")
            self.assertIn("<b>Alien</b> (1979)", text())                     # at once
            self.wait(lambda: "Ridley Scott" in text())
        self.assertIn("&lt;something&gt;", text())

    def test_late_answer_of_another_disc_is_dropped(self):
        win = self.open()
        go = {"on": False}

        def slow():
            while not go["on"]:
                time.sleep(0.01)
            return discinfo.FilmFacts("Old film")
        win._look_up_info("old", slow, "film")
        win._info = {}                                                        # the next disc
        go["on"] = True
        end = time.time() + 0.6
        while time.time() < end:
            self.app.processEvents()
        self.assertNotIn("film", win._info)

    def test_episodes(self):
        win = self.open()
        store = SessionStore(win.cfg.state_dir)
        store.start("Matador", 1)
        with mock.patch.object(win, "_library_have", return_value={1}):
            win._on_details({"season": SEASON})
            text = win.info_text.label.text
            self.assertIn("Finding out which episodes", text())
            win._on_details({"season": SEASON, "episode_plans": [plan(0, 1), plan(1, 2)]})
            self.assertIn("On this disc (2)", text())
            self.assertIn("Not on this disc (4)", text())
            self.assertIn("<b>Title 2</b>", text())
            self.assertNotIn("<b>Title 3</b>", text())
            self.assertEqual(text().count("✓"), 2)                           # episode 1, and what the tick means
            win._info["overviews"] = {2: "What two is about"}
            win._show_info()
            self.assertNotIn("What two is about", text())
            win.info_text.label.linkActivated.emit("2")
            self.assertIn("What two is about", text())
            win.info_text.label.linkActivated.emit("2")
            self.assertNotIn("What two is about", text())
            win._on_identified("Matador: The Film", 1990, "movie")            # a film in the box: the list stays
            self.assertIn("On this disc (2)", text())

    def test_other_show_renames_the_episodes(self):
        win = self.open()
        win._on_details({"season": SEASON, "episode_plans": [plan(0, 1, episode_title="Old", title_from="tmdb"),
                                                             plan(1, 2, episode_title="Mine", title_from="user")]})
        win._info_other_show(Session("Badehotellet", 1, episode_titles={"1": "New"}, titles_source="tmdb"))
        text = win.info_text.label.text()
        self.assertIn("Badehotellet", text)
        self.assertIn("<b>New</b>", text)
        self.assertIn("<b>Mine</b>", text)


if __name__ == "__main__":
    unittest.main()
