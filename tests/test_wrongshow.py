"""Wrong show: the year check at the start, the list of five, and renaming everything to the right show."""

import json
import urllib.parse
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import discid, pipeline, series
from discrip.jobqueue import DONE, PENDING, RUNNING, EncodeQueue, EncodeWorker, Job, move_output_later
from tests.helpers import make_config

FIREFLY = {"id": 1437, "name": "Firefly", "original_name": "Firefly", "first_air_date": "2002-09-20",
           "vote_count": 2500, "popularity": 40, "poster_path": "/ff.jpg"}
WEDDING = {"id": 99001, "name": "Firefly", "original_name": "ホタルの嫁入り", "first_air_date": "2025-04-01",
           "vote_count": 9000, "popularity": 90, "poster_path": "/wed.jpg"}      # more votes, but newer than the disc
OTHER = {"id": 5, "name": "Fireflies", "original_name": "Fireflies", "first_air_date": "2004-01-01",
         "vote_count": 10, "popularity": 1, "poster_path": ""}


def fake_tmdb(results):
    def fetch(url, data=None, headers=None, timeout=None):
        return json.dumps({"results": results}).encode()
    return fetch


class YearCheckTests(unittest.TestCase):
    def test_never_newer_than_the_disc(self):
        found = series.tmdb_search("k", "tv", "Firefly", None, fake_tmdb([WEDDING, FIREFLY]), latest=2003)
        self.assertEqual(found["id"], 1437)
        # without the disc's year, the most voted for wins (that is what went wrong before)
        self.assertEqual(series.tmdb_search("k", "tv", "Firefly", None, fake_tmdb([WEDDING, FIREFLY]))["id"], 99001)

    def test_pin_show_keeps_name_and_year(self):
        s = series.Session("Firefly", 1, made=2003)
        self.assertTrue(series.pin_show(s, "k", fake_tmdb([WEDDING, FIREFLY])))
        self.assertEqual((s.tmdb_id, s.year), (1437, 2002))
        self.assertTrue(series.pin_show(s, "k", fake_tmdb([])))     # settled once: not looked up again
        self.assertFalse(series.pin_show(series.Session("X", 1), ""))

    def test_disc_year(self):
        with tempfile.TemporaryDirectory() as tmp:
            vts = Path(tmp) / "VIDEO_TS"
            vts.mkdir()
            when = time.mktime((2003, 6, 1, 12, 0, 0, 0, 0, -1))
            for n in range(3):
                f = vts / f"VTS_0{n}_0.IFO"
                f.write_bytes(b"x")
                os.utime(f, (when, when))
            odd = vts / "VIDEO_TS.BUP"
            odd.write_bytes(b"x")
            os.utime(odd, (0, 0))                      # 1970: ignored
            self.assertEqual(discid.disc_year(Path(tmp)), 2003)
        self.assertIsNone(discid.disc_year(None))


class ListOfFiveTests(unittest.TestCase):
    def test_candidates(self):
        found = series.tmdb_candidates("k", "tv", "Firefly", fake_tmdb([OTHER, FIREFLY, WEDDING]))
        self.assertEqual([c["id"] for c in found], [99001, 1437, 5])           # most voted first
        self.assertEqual(found[0]["original"], "ホタルの嫁入り")
        self.assertEqual(found[1]["year"], 2002)
        self.assertEqual(series.tmdb_candidates("", "tv", "Firefly"), [])

    def test_other_shows_leave_out_the_guess_and_newer_ones(self):
        cfg = SimpleNamespace(tmdb=SimpleNamespace(api_key="k"))
        s = series.Session("Firefly", 1, tmdb_id=1437, made=2003)
        with mock.patch.object(series, "_urllib_fetch", fake_tmdb([OTHER, FIREFLY, WEDDING])):
            found = pipeline.other_shows(cfg, s)
            self.assertEqual([(c["id"], c.get("mark")) for c in found], [(1437, "now"), (5, None), (99001, "newer")])
            s.made = None
            self.assertEqual([c["id"] for c in pipeline.other_shows(cfg, s)], [1437, 99001, 5])

    def test_imdb_number(self):
        cfg = SimpleNamespace(tmdb=SimpleNamespace(api_key="k"))
        urls = []

        def fetch(url, *a):
            urls.append(url)
            return json.dumps({"tv_results": [FIREFLY], "movie_results": []}).encode()
        s = series.Session("Grace Under Fire", 1, tmdb_id=777)
        with mock.patch.object(series, "_urllib_fetch", fetch):
            found = pipeline.other_shows(cfg, s, "https://www.imdb.com/title/tt0303461/")
        self.assertEqual([(c["name"], c["year"]) for c in found], [("Firefly", 2002)])
        self.assertIn("/find/tt0303461?", urls[0])
        self.assertIn("external_source=imdb_id", urls[0])
        self.assertEqual(series.tmdb_by_imdb("k", "tv", "Firefly"), [])

    def test_tmdb_link(self):
        for text, want in (("https://www.themoviedb.org/movie/348-alien?language=da", ("movie", 348)),
                           ("themoviedb.org/tv/1437-firefly/season/1", ("tv", 1437)),
                           ("https://www.themoviedb.org/person/10205", None), ("Firefly", None), ("", None)):
            self.assertEqual(series.tmdb_link(text), want, text)
        serenity = {"id": 16320, "title": "Serenity", "original_title": "Serenity", "release_date": "2005-08-25",
                    "original_language": "en", "poster_path": "/s.jpg", "overview": "A film."}
        urls = []

        def fetch(url, *a):
            urls.append(url)
            if "/movie/16320" in url:
                return json.dumps(serenity).encode()
            if "/tv/1437" in url:
                return json.dumps(FIREFLY).encode()
            raise OSError("404")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(series, "_urllib_fetch", fetch):
            cfg = make_config(Path(tmp), tmdb={"api_key": "k"})
            s = series.Session("Grace Under Fire", 1, tmdb_id=777, made=1999)
            show, film = "https://www.themoviedb.org/tv/1437-firefly", "https://www.themoviedb.org/movie/16320-serenity"
            s.made = 2003
            self.assertEqual([(c["id"], c["name"], c["year"], c.get("mark")) for c in pipeline.other_shows(cfg, s, show)],
                             [(1437, "Firefly", 2002, None)])
            self.assertEqual([(c["id"], c["name"], c["year"], c["poster_path"]) for c in pipeline.film_candidates(cfg, film)],
                             [(16320, "Serenity", 2005, "/s.jpg")])          # and not the link as a "typed" name
            # the wrong kind of link is shown, never to be picked; also when it's newer than the disc
            s.made = 1999
            self.assertEqual([(c["id"], c["mark"]) for c in pipeline.other_shows(cfg, s, film)], [(None, "film")])
            self.assertEqual([(c["id"], c["mark"]) for c in pipeline.film_candidates(cfg, show)], [(None, "tv")])
            self.assertEqual(pipeline.film_candidates(cfg, "https://www.themoviedb.org/movie/99"), [])   # no such film
            self.assertFalse([u for u in urls if "/search/" in u])

    def test_show_choice(self):
        c = pipeline.ShowChoice()
        self.assertIsNone(c.take())
        c.set({"name": "Firefly"})
        self.assertEqual(c.take()["name"], "Firefly")
        self.assertIsNone(c.take())


class SwitchShowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.cfg = make_config(base, tmdb={"api_key": "k"})
        no_net = mock.patch("discrip.series.tmdb_imdb_id", return_value="")
        no_net.start()
        self.addCleanup(no_net.stop)
        self.store = series.SessionStore(base / "state")
        self.queue = EncodeQueue(base / "queue.json")
        self.tv = Path(self.cfg.paths.series_dir)
        import shutil
        shutil.rmtree(Path(self.cfg.state_dir) / "show-changes", ignore_errors=True)   # shared by the tests

    def _job(self, show, code, title, status):
        dst = series.episode_path(self.cfg, show, series.EpisodePlan(None, True, 1, int(code[4:6]), title), "mkv")
        job = self.queue.add(Job(src="raw.mkv", dst=str(dst), preset_file="p", preset_name="n",
                                 label=f"{show} {code} {title}", kind="episode"))
        self.queue.update(job, status=status)
        if status == DONE:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(b"episode")
        return job

    def _fill(self, session, cfg, fetch=None):
        session.episode_titles = {"1": "Serenity", "2": "The Train Job", "3": "Bushwhacked"}
        return True

    def test_everything_gets_the_new_show(self):
        s = self.store.start("Firefly Wedding", 1)
        s.tmdb_id = 99001
        self.store.save(s)
        done = self._job("Firefly Wedding", "S01E01", "Hanayome", DONE)
        running = self._job("Firefly Wedding", "S01E02", "Kekkon", RUNNING)
        waiting = self._job("Firefly Wedding", "S01E03", "Shiki", PENDING)
        other = self._job("Alien Show", "S01E01", "X", PENDING)            # another show: left alone
        plans = [series.EpisodePlan(SimpleNamespace(id=4), True, 1, 3, "Shiki", title_from="tmdb")]
        with mock.patch.object(series, "fill_titles", self._fill), \
                mock.patch.object(series, "tmdb_original", return_value=("eng", "Firefly")):
            s2, msgs = pipeline.switch_show(self.cfg, self.queue, self.store, s,
                                            {"id": 1437, "name": "Firefly", "year": 2002}, plans)
        self.assertEqual((s2.show, s2.year, s2.tmdb_id), ("Firefly", 2002, 1437))
        self.assertEqual(self.store.active().show, "Firefly")
        self.assertEqual(plans[0].episode_title, "Bushwhacked")              # titles still to rip
        new_done = Path(done.dst)
        self.assertTrue(new_done.is_file())
        self.assertIn("Firefly", new_done.parent.name)
        self.assertNotIn("Wedding", str(new_done))
        self.assertIn("Serenity", new_done.name)
        self.assertFalse((self.tv / "Firefly Wedding").exists())           # old empty folder gone
        self.assertIn("The Train Job", running.label)
        self.assertIn("The Train Job", running.move_to)                    # moved once its encode is done
        self.assertIn("Wedding", running.dst)
        self.assertIn("Bushwhacked", waiting.dst)
        self.assertEqual(waiting.original_language, "eng")
        self.assertIn("Alien Show", other.dst)
        self.assertTrue(any("now Firefly (2002)" in m for m in msgs))

    def test_joins_a_session_the_show_already_has(self):
        real = self.store.start("Firefly", 1)
        real.discs["d1"] = {"label": "FIREFLY_D1", "episodes": [1, 2]}
        real.next_episode = 3
        self.store.save(real)
        wrong = self.store.start("Firefly Wedding", 1)
        wrong.discs["d2"] = {"label": "FIREFLY_D2", "episodes": [3, 4]}
        wrong.next_episode = 5
        self.store.save(wrong)
        with mock.patch.object(series, "fill_titles", self._fill), \
                mock.patch.object(series, "tmdb_original", return_value=("eng", "Firefly")):
            s2, _ = pipeline.switch_show(self.cfg, self.queue, self.store, wrong,
                                         {"id": 1437, "name": "Firefly", "year": 2002})
        self.assertEqual(set(s2.discs), {"d1", "d2"})
        self.assertEqual(s2.next_episode, 5)
        self.assertEqual(self.store.active().show, "Firefly")
        self.assertIsNone(self.store.load("Firefly Wedding-S01.json"))


    def _wedding(self):
        s = self.store.start("Firefly Wedding", 1)
        s.tmdb_id = 99001
        self.store.save(s)
        return s

    def _switch(self, s, **kw):
        with mock.patch.object(series, "fill_titles", self._fill),                 mock.patch.object(series, "tmdb_original", return_value=("eng", "Firefly")):
            return pipeline.switch_show(self.cfg, self.queue, self.store, s,
                                        {"id": 1437, "name": "Firefly", "year": 2002}, **kw)

    def _snapshot(self):
        files = sorted(str(p.relative_to(self.tv)) for p in self.tv.rglob("*") if p.is_file())
        return files, [(j.dst, j.label) for j in self.queue.jobs], self.store.active().show

    def test_never_renames_onto_a_file_that_is_there(self):
        s = self._wedding()
        self._job("Firefly Wedding", "S01E01", "Hanayome", DONE)
        self._job("Firefly Wedding", "S01E02", "Kekkon", DONE)
        taken = series.episode_path(self.cfg, "Firefly", series.EpisodePlan(None, True, 1, 2, "The Train Job"), "mkv")
        taken.parent.mkdir(parents=True, exist_ok=True)
        taken.write_bytes(b"someone else's")
        before = self._snapshot()
        with self.assertRaisesRegex(ValueError, "1 new name.*taken.*nothing changed"):
            self._switch(s)
        self.assertEqual(self._snapshot(), before)          # not even episode 1 was moved
        self.assertEqual(taken.read_bytes(), b"someone else's")

    def test_library_drive_gone(self):
        s = self._wedding()
        self._job("Firefly Wedding", "S01E01", "Hanayome", DONE)
        with mock.patch.object(pipeline.Path, "is_dir", return_value=False),                 self.assertRaisesRegex(ValueError, "can't be reached.*nothing changed"):
            self._switch(s)
        self.assertEqual(self.store.active().show, "Firefly Wedding")

    def test_stops_partway_and_puts_everything_back(self):
        import os as _os
        s = self._wedding()
        for n, t in ((1, "Hanayome"), (2, "Kekkon"), (3, "Shiki")):
            self._job("Firefly Wedding", f"S01E0{n}", t, DONE)
        before = self._snapshot()
        logs = set((Path(self.cfg.state_dir) / "show-changes").glob("*.json"))
        real, count = _os.replace, []

        def flaky(a, b):
            count.append(a)
            if len(count) == 3:
                raise OSError("Z: dropped")
            return real(a, b)
        with mock.patch("os.replace", flaky), self.assertRaisesRegex(ValueError, "put back, nothing changed"):
            self._switch(s)
        self.assertEqual(self._snapshot(), before)
        self.assertEqual(self.store.active().episode_titles, {})
        self.assertEqual(set((Path(self.cfg.state_dir) / "show-changes").glob("*.json")), logs)   # no undo file

    def test_undo_puts_it_back(self):
        s = self._wedding()
        done = self._job("Firefly Wedding", "S01E01", "Hanayome", DONE)
        running = self._job("Firefly Wedding", "S01E02", "Kekkon", RUNNING)
        waiting = self._job("Firefly Wedding", "S01E03", "Shiki", PENDING)
        before = self._snapshot()
        old_done, old_running = done.dst, running.dst
        self.assertEqual(pipeline.show_change_preview(self.cfg, self.queue, s)["done"], 1)
        self._switch(s)
        self.assertNotEqual(self._snapshot(), before)
        msgs = pipeline.undo_show_change(self.cfg, self.queue, self.store)
        self.assertEqual(self._snapshot(), before)
        self.assertEqual(done.dst, old_done)
        self.assertTrue(Path(old_done).is_file())
        self.assertEqual(running.move_to, "")                 # stays where it is being encoded
        self.assertIn("Kekkon", running.label)
        self.assertIn("Shiki", waiting.dst)
        self.assertIsNone(self.store.load("Firefly-S01.json"))
        self.assertIn("Firefly Wedding again", msgs[0])
        with self.assertRaisesRegex(ValueError, "no show change to undo"):
            pipeline.undo_show_change(self.cfg, self.queue, self.store)

    def test_the_title_inside_the_file_changes(self):
        s = self._wedding()
        done = self._job("Firefly Wedding", "S01E01", "Hanayome", DONE)
        running = self._job("Firefly Wedding", "S01E02", "Kekkon", RUNNING)
        tools = SimpleNamespace(mkvmerge=object())
        with mock.patch("discrip.tracknames.set_file_title", return_value=True) as titled:
            self._switch(s, tools=tools)
        titled.assert_called_once()
        self.assertEqual(Path(titled.call_args.args[1]), Path(done.dst))
        self.assertIn("Firefly S01E01 Serenity", titled.call_args.args[2])
        self.assertEqual(running.original_language, "eng")    # set at the end of its encode

class MoveAfterEncodeTests(unittest.TestCase):
    def test_running_job_moves_when_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg = make_config(base)
            q = EncodeQueue(base / "queue.json")
            old = base / "tv" / "Wrong" / "Wrong S01E01.mkv"
            new = base / "tv" / "Right" / "Right S01E01.mkv"
            job = q.add(Job(src=str(base / "raw.mkv"), dst=str(old), preset_file="p", preset_name="n", label="Wrong"))
            q.update(job, status=RUNNING)
            msg = move_output_later(q, job, new, "Right S01E01", cleanup_levels=1)
            self.assertIn("when its encode is done", msg)
            self.assertEqual((job.label, job.dst), ("Right S01E01", str(old)))
            q.update(job, status=PENDING)

            def encoded(j, *a, **k):
                work = base / "work.mkv"
                work.write_bytes(b"x")
                return work

            def finished(j, *a, **k):
                from discrip.jobqueue import into_library
                return into_library(Path(j.work), Path(j.move_to or j.dst))
            with mock.patch("discrip.jobqueue.encode_job", side_effect=encoded), \
                    mock.patch("discrip.jobqueue.finish_job", side_effect=finished):
                EncodeWorker(q, cfg, SimpleNamespace(), exit_when_idle=True).run()
            self.assertEqual(job.status, DONE)
            self.assertTrue(new.is_file())
            self.assertFalse(old.exists())
            self.assertFalse(old.parent.exists())
            self.assertEqual((job.dst, job.move_to), (str(new), ""))


FIREFLY_DVD = [88, 43, 44, 44, 43, 44, 44, 44, 43, 43, 44, 44, 43, 44]    # TMDB, DVD order, minutes


class NotAnEpisodeTests(unittest.TestCase):
    def _plans(self, *minutes, first=1):
        return [series.EpisodePlan(SimpleNamespace(id=i, duration=m * 60), True, 1, first + i)
                for i, m in enumerate(minutes)]

    def _eps(self, plans):
        return [(p.kind, p.episode, p.episode_last) for p in plans]

    def test_firefly_disc_1_serenity_is_one_episode(self):
        plans = self._plans(86, 43, 44, 44)
        plans[0].episode_last = 2                       # the old guess: a double-length title is two episodes
        series.drop_non_episodes(plans, FIREFLY_DVD)
        self.assertEqual(self._eps(plans), [("episode", 1, None), ("episode", 2, None), ("episode", 3, None),
                                            ("episode", 4, None)])

    def test_firefly_disc_2_featurette(self):
        plans = self._plans(43, 44, 24, 44, 44, first=5)
        changed = series.drop_non_episodes(plans, FIREFLY_DVD)
        self.assertEqual([p.title.id for p in changed], [2])
        self.assertEqual(self._eps(plans), [("episode", 5, None), ("episode", 6, None), ("extra", None, None),
                                            ("episode", 7, None), ("episode", 8, None)])
        self.assertFalse(plans[2].include)
        self.assertTrue(plans[2].note.startswith("possible episode: 24 min; episode 7 is 44 min"), plans[2].note)

    def test_firefly_last_disc_documentaries(self):
        """Episodes 13 and 14, then 45- and 44-minute documentaries: the season has 14 episodes."""
        plans = self._plans(43, 44, 45, 44, first=13)
        series.drop_non_episodes(plans, FIREFLY_DVD)
        self.assertEqual(self._eps(plans), [("episode", 13, None), ("episode", 14, None), ("extra", None, None),
                                            ("extra", None, None)])
        self.assertIn("the season has 14 episodes on TMDB and this would be episode 15", plans[2].note)

    def test_bonus_feature_of_an_episodes_length_by_its_chapters(self):
        """Heroes season 3 disc 2: five episodes of 41-43 min with 6 chapters each, then a 46-min
        title with 13 chapters. 46 min is near the disc's usual length, but it is 4+ min off episode
        11 on TMDB and its chapters don't fit: an extra, not episode 11."""
        heroes_s3 = [43, 43, 43, 43, 43, 43, 41, 42, 42, 41, 42, 43, 43]
        plans = [series.EpisodePlan(SimpleNamespace(id=i, duration=d, chapters=c), True, 3, 6 + i)
                 for i, (d, c) in enumerate([(2597, 6), (2480, 6), (2568, 6), (2565, 6), (2498, 6), (2781, 13)])]
        changed = series.drop_non_episodes(plans, heroes_s3)
        self.assertEqual([p.title.id for p in changed], [5])
        self.assertEqual([p.episode for p in plans[:5]], [6, 7, 8, 9, 10])
        self.assertIn("13 chapters; the other episodes have 6", plans[5].note)
        plans = [series.EpisodePlan(SimpleNamespace(id=i, duration=d, chapters=6), True, 3, 6 + i)
                 for i, d in enumerate([2597, 2480, 2568, 2565, 2498, 2781])]
        series.drop_non_episodes(plans, heroes_s3)
        self.assertEqual(plans[5].episode, 11)          # the same length with an episode's chapters: still kept

    def test_extras_stay_extras(self):
        plans = self._plans(44, 43, 44)
        plans.insert(1, series.EpisodePlan(SimpleNamespace(id=9, duration=44 * 60), False, 1, kind="extra",
                                           note="extra (short)"))
        series.drop_non_episodes(plans, FIREFLY_DVD[1:])
        self.assertEqual(plans[1].kind, "extra")
        self.assertEqual([p.episode for p in plans if p.kind == "episode"], [1, 2, 3])

    def test_two_in_a_row_then_the_rest(self):
        """88 min in episode 1's place, TMDB in aired order (no 88-min episode): episodes 1 and 2,
        and the next title is checked against episode 3."""
        plans = self._plans(88, 44, 43)
        changed = series.drop_non_episodes(plans, [44, 43, 44, 42])
        self.assertEqual(self._eps(plans), [("episode", 1, 2), ("episode", 3, None), ("episode", 4, None)])
        self.assertEqual(changed, [plans[0]])
        self.assertIn("episodes 1 and 2 together (87 min on TMDB)", plans[0].note)

    def test_four_minutes_for_one_episode(self):
        plans = self._plans(44, 43, 30, 44)
        series.drop_non_episodes(plans, [44, 43, 34, 44])                   # 4 min off: episode 3
        self.assertEqual(plans[2].episode, 3)
        plans = self._plans(44, 43, 30, 44)
        series.drop_non_episodes(plans, [44, 43, 35, 44])                   # 5 min off: not
        self.assertEqual(plans[2].kind, "extra")
        self.assertEqual(plans[3].episode, 3)

    def test_five_minutes_for_two(self):
        plans = self._plans(82, 44, 43, 44)
        series.drop_non_episodes(plans, [44, 43, 44, 44, 43])                # 87, 5 min off: two
        self.assertEqual(self._eps(plans)[0], ("episode", 1, 2))
        plans = self._plans(81, 44, 43, 44)
        series.drop_non_episodes(plans, [44, 43, 44, 44, 43])                # 6 min off: neither
        self.assertEqual(plans[0].kind, "extra")

    def test_only_episodes_in_their_place(self):
        # 88 = episodes 1 and 3 together, but those aren't in a row: not two episodes
        plans = self._plans(88, 44, 43)
        series.drop_non_episodes(plans, [44, 30, 44])
        self.assertEqual(plans[0].kind, "extra")

    def test_without_lengths_only_far_shorter(self):
        self.assertEqual(series.drop_non_episodes(self._plans(44, 43, 32, 44), []), [])  # 27% shorter: stays
        self.assertEqual(len(series.drop_non_episodes(self._plans(44, 43, 24, 44), [])), 1)
        self.assertEqual(series.drop_non_episodes(self._plans(44, 43, 70, 44), []), [])  # longer: only a note

    def test_typed_numbers_stay(self):
        plans = self._plans(44, 43, 24, 44)
        plans[2].title_from, plans[2].episode = "user", 7
        series.drop_non_episodes(plans, [44, 43, 44, 44, 44, 44, 44, 44, 44])
        self.assertEqual(self._eps(plans), [("episode", 1, None), ("episode", 2, None), ("episode", 7, None),
                                            ("episode", 8, None)])

    def test_known_show_gets_its_missing_year(self):
        s = series.Session("Firefly", 1, tmdb_id=1437)
        calls = []

        def fetch(url, *a):
            calls.append(url)
            return json.dumps({"first_air_date": "2002-09-20"}).encode()
        self.assertTrue(series.pin_show(s, "k", fetch))
        self.assertEqual(s.year, 2002)                 # its poster is Firefly (2002), not a namesake's
        self.assertIn("/tv/1437", calls[0])
        series.pin_show(s, "k", fetch)
        self.assertEqual(len(calls), 1)                # asked once

    def test_season_runtimes(self):
        s = series.Session("Firefly", 1, year=2002, tmdb_id=1437)
        calls = []

        def fetch(url, *a):
            calls.append(url)
            return json.dumps({"episodes": [{"runtime": 86}, {"runtime": 44}, {"runtime": None}]}).encode()
        self.assertEqual(series.season_runtimes(s, "k", fetch), [86, 44, 0])
        self.assertEqual(series.season_runtimes(s, "k", fetch), [86, 44, 0])            # cached
        self.assertEqual(len(calls), 1)
        self.assertIn("/tv/1437/season/1", calls[0])
        self.assertEqual(series.season_runtimes(series.Session("X", 1), ""), [])

    def test_season_runtimes_in_dvd_order(self):
        s = series.Session("Firefly", 1, tmdb_id=1437, titles_source="tmdb-dvd")

        def fetch(url, *a):
            if url.split("?")[0].endswith("/episode_groups"):
                return json.dumps({"results": [{"id": "g", "type": 3}]}).encode()
            return json.dumps({"groups": [{"order": 1, "episodes": [
                {"order": 1, "name": "The Train Job", "runtime": 43},
                {"order": 0, "name": "Serenity", "runtime": 88}]}]}).encode()
        self.assertEqual(series.season_runtimes(s, "k", fetch), [88, 43])


class KnownFilmTests(unittest.TestCase):
    def test_title_that_fits_a_film_of_the_show(self):
        from discrip.lookup import Found
        plans = [series.EpisodePlan(SimpleNamespace(id=9, duration=87 * 60), False, 1, kind="extra")]
        film = Found("The End of Evangelion", 1997, "movie", 87, "TMDB", linked=True)
        with mock.patch("discrip.lookup.show_films", return_value=[film]):
            pipeline._known_films(SimpleNamespace(), "Neon Genesis Evangelion", plans)
        self.assertEqual((plans[0].kind, plans[0].include), ("film", True))
        self.assertIn("The End of Evangelion (1997)", plans[0].note)
        short = [series.EpisodePlan(SimpleNamespace(id=2, duration=24 * 60), False, 1, kind="extra")]
        with mock.patch("discrip.lookup.show_films", return_value=[film]) as looked:
            pipeline._known_films(SimpleNamespace(), "Firefly", short)
        self.assertEqual(short[0].kind, "extra")
        looked.assert_not_called()                          # extra material: not even looked up

    def _disc(self, *minutes):
        return [series.EpisodePlan(SimpleNamespace(id=i, duration=m * 60), True, 1, i + 1)
                for i, m in enumerate(minutes)]

    def test_one_double_episode_and_a_film_of_its_length(self):
        from discrip.lookup import Found
        film = Found("Some Film", 2003, "movie", 88, "TMDB", linked=True)
        plans = self._disc(44, 88, 44)
        series.drop_non_episodes(plans, [44] * 10)
        with mock.patch("discrip.lookup.show_films", return_value=[film]):
            changed = pipeline._known_films(SimpleNamespace(), "Show", plans, [44] * 10)
        self.assertFalse(changed)
        self.assertEqual((plans[1].kind, plans[1].episode, plans[1].episode_last), ("episode", 2, 3))   # stays
        self.assertIn("or the film Some Film (2003)?", plans[1].note)

    def test_film_and_double_episode_both_88_minutes(self):
        """A disc with a double episode and a film, both 88 minutes: the last one is the film."""
        from discrip.lookup import Found
        film = Found("Some Film", 2003, "movie", 88, "TMDB", linked=True)
        plans = self._disc(44, 88, 44, 88, 44)
        series.drop_non_episodes(plans, [44] * 10)
        self.assertEqual([(p.episode, p.episode_last) for p in plans], [(1, None), (2, 3), (4, None), (5, 6), (7, None)])
        with mock.patch("discrip.lookup.show_films", return_value=[film]):
            changed = pipeline._known_films(SimpleNamespace(), "Show", plans, [44] * 10)
        self.assertTrue(changed)
        series.renumber(plans, 1)
        self.assertEqual([(p.kind, p.episode, p.episode_last) for p in plans],
                         [("episode", 1, None), ("episode", 2, 3), ("episode", 4, None), ("film", None, None),
                          ("episode", 5, None)])
        self.assertIn("film: Some Film (2003)", plans[3].note)
        self.assertIn("check it", plans[3].note)
        self.assertIn("or the film Some Film (2003)?", plans[1].note)

    def test_film_after_the_last_episode(self):
        from discrip.lookup import Found
        film = Found("Some Film", 2003, "movie", 88, "TMDB", linked=True)
        plans = self._disc(44, 88, 44, 88)
        series.drop_non_episodes(plans, [44, 44, 44, 44])            # the season has 4 episodes
        self.assertEqual(plans[3].kind, "extra")
        with mock.patch("discrip.lookup.show_films", return_value=[film]):
            pipeline._known_films(SimpleNamespace(), "Show", plans, [44, 44, 44, 44])
        self.assertEqual((plans[1].episode, plans[1].episode_last), (2, 3))
        self.assertEqual(plans[3].kind, "film")
        self.assertIn("episodes S01E02-E03 are as long: check which is the film", plans[3].note)


class PilotTests(unittest.TestCase):
    def test_pilot_one_episode_or_two(self):
        """The same 86-minute pilot: one episode when TMDB lists it as one (DVD order, 88 min), episodes
        1 and 2 when TMDB lists it as two parts (44 + 43); the rest follow on either way."""
        def disc():
            return [series.EpisodePlan(SimpleNamespace(id=i, duration=m * 60), True, 1, i + 1)
                    for i, m in enumerate((86, 43, 44))]
        one = disc()
        series.drop_non_episodes(one, [88, 43, 44, 44])
        self.assertEqual([(p.episode, p.episode_last) for p in one], [(1, None), (2, None), (3, None)])
        two = disc()
        series.drop_non_episodes(two, [44, 43, 43, 44, 44])
        self.assertEqual([(p.episode, p.episode_last) for p in two], [(1, 2), (3, None), (4, None)])


class LinkedFilmTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = SimpleNamespace(tmdb=SimpleNamespace(api_key="k"), cache_dir=Path(self.tmp.name))
        self.calls = []

    def fetch(self, url, data=None, headers=None, timeout=None):
        self.calls.append(url)
        if "/external_ids" in url:
            return json.dumps({"wikidata_id": "Q11622"}).encode()
        if "wikidata.org" in url and "action=wbgetentities" in url and "ids=Q11622&" in url:
            return json.dumps({"entities": {"Q11622": {"claims": {"P8345": [
                {"mainsnak": {"datavalue": {"value": {"id": "Q5451845"}}}}]}}}}).encode()
        if "wikidata.org" in url and "list=search" in url:
            self.assertIn("P4947", urllib.parse.unquote_plus(url))            # films with a TMDB id only
            return json.dumps({"query": {"search": [{"title": "Q1"}]}}).encode()
        if "wikidata.org" in url:
            return json.dumps({"entities": {"Q1": {"claims": {"P4947": [
                {"mainsnak": {"datavalue": {"value": "16320"}}}]}}}}).encode()
        if "/movie/16320" in url:
            return json.dumps({"title": "Serenity", "release_date": "2005-09-22", "runtime": 119}).encode()
        if "/search/movie" in url:
            return json.dumps({"results": [{"id": 9, "title": "Firefly", "release_date": "2010-01-01"}]}).encode()
        if "/movie/9" in url:
            return json.dumps({"title": "Firefly", "release_date": "2010-01-01", "runtime": 90}).encode()
        raise AssertionError(url)

    def test_films_based_on_the_show_first(self):
        from discrip import lookup
        films = lookup.show_films(self.cfg, "Firefly", self.fetch, tmdb_id=1437)
        self.assertEqual([(f.name, f.minutes, f.linked) for f in films],
                         [("Serenity", 119, True), ("Firefly", 90, False)])
        self.assertEqual(lookup.pick_film(films, 118 * 60).name, "Serenity")
        n = len(self.calls)
        lookup.linked_films(self.cfg, 1437, self.fetch)                         # remembered: no requests
        self.assertEqual(len(self.calls), n)

    def test_wikidata_busy(self):
        from discrip import lookup

        def busy(url, *a):
            if "wikidata.org" in url:
                raise OSError("429 Too Many Requests")
            return self.fetch(url, *a)
        self.assertIsNone(lookup.linked_films(self.cfg, 1437, busy))
        self.assertFalse((Path(self.tmp.name) / "show_films").exists())        # not remembered: tried again
        films = lookup.show_films(self.cfg, "Firefly", busy, tmdb_id=1437)
        self.assertEqual([f.name for f in films], ["Firefly"])                  # the name search still works

    def test_only_linked_films_take_a_double_episodes_place(self):
        from discrip.lookup import Found
        named = Found("Some Film", 2003, "movie", 88, "TMDB")                  # found by name only
        plans = [series.EpisodePlan(SimpleNamespace(id=i, duration=m * 60), True, 1, i + 1)
                 for i, m in enumerate((44, 88, 44, 88, 44))]
        series.drop_non_episodes(plans, [44] * 10)
        with mock.patch("discrip.lookup.show_films", return_value=[named]):
            self.assertFalse(pipeline._known_films(SimpleNamespace(), "Show", plans, [44] * 10))
        self.assertEqual([p.kind for p in plans], ["episode"] * 5)
