"""Two films on one disc (double feature), long extras that are not films, raw folder cleanup."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip.config import LanguagesConfig
from discrip.jobqueue import DONE, PENDING, EncodeQueue, Job, remove_raw_folder
from discrip.pipeline import UI, find_other_films
from discrip.titlepick import Pick, other_films, score_titles
from tests.helpers import make_config, make_disc, make_title

LANGS = LanguagesConfig(audio=["eng", "dan"], subtitles=["eng"])


def films_on(titles, main_id=1):
    info = make_disc(titles)
    cands = score_titles(info, LANGS, 600)
    main = next(t for t in titles if t.id == main_id)
    return [t.id for t in other_films(main, cands)], cands


class FakeUI(UI):
    def __init__(self, confirm=True, name=""):
        self.answer, self.name, self.asked = confirm, name, []

    def confirm(self, question, default=True):
        self.asked.append(question)
        return self.answer

    def ask_text(self, question, default=""):
        return self.name


class OtherFilmTests(unittest.TestCase):
    def test_second_film_found(self):
        alien = make_title(1, 7000, segments=list(range(1, 30)), audio=("eng", "dan"))
        aliens = make_title(2, 8200, segments=list(range(40, 75)), audio=("eng", "dan"))
        ids, _ = films_on([aliens, alien], main_id=2)
        self.assertEqual(ids, [1])

    def test_other_cut_is_not_a_film(self):
        theatrical = make_title(1, 7000, segments=list(range(1, 30)))
        directors = make_title(2, 7600, segments=list(range(1, 30)) + [31, 32])
        self.assertEqual(films_on([theatrical, directors], main_id=2)[0], [])

    def test_extras_are_not_films(self):
        main = make_title(1, 7000, segments=list(range(1, 30)), audio=("eng", "dan"))
        few_chapters = make_title(2, 5400, chapters=3, segments=list(range(100, 110)), audio=("eng", "dan"))
        no_dub = make_title(3, 5400, segments=list(range(200, 230)), audio=("eng",))
        sd = make_title(4, 5400, segments=list(range(300, 330)), audio=("eng", "dan"))
        main.streams[0].attrs[19] = "1920x1080"
        sd.streams[0].attrs[19] = "720x480"
        short = make_title(5, 1800, segments=list(range(400, 420)), audio=("eng", "dan"))
        self.assertEqual(films_on([main, few_chapters, no_dub, sd, short])[0], [])

    def test_thediscdb_extra_is_not_a_film(self):
        from types import SimpleNamespace
        main = make_title(1, 7000, segments=list(range(1, 30)))
        doc = make_title(2, 5400, segments=list(range(100, 130)))
        _, cands = films_on([main, doc])
        for c in cands:
            if c.title.id == 2:
                c.db = SimpleNamespace(item_type="Extra", item_title="Making of")
        self.assertEqual([t.id for t in other_films(main, cands)], [])

    def _pick(self):
        alien = make_title(1, 7000, segments=list(range(1, 30)))
        aliens = make_title(2, 8200, segments=list(range(40, 75)))
        cands = score_titles(make_disc([aliens, alien]), LANGS, 600)
        return Pick([aliens], "score", candidates=cands)

    def test_named_by_you(self):
        cfg = make_config(Path(tempfile.mkdtemp()))
        pick = self._pick()
        films = find_other_films(cfg, FakeUI(True, "Alien (1979)"), make_disc([]), pick, "Aliens")
        self.assertEqual([(f.title.id, f.name, f.year, f.flag) for f in films], [(1, "Alien", 1979, "")])
        self.assertEqual([t.id for t in pick.titles], [2])

    def test_nobody_to_ask_rips_it_flagged(self):
        cfg = make_config(Path(tempfile.mkdtemp()))
        films = find_other_films(cfg, FakeUI(None), make_disc([]), self._pick(), "Aliens")
        self.assertEqual(len(films), 1)
        self.assertIn("second film", films[0].flag)

    def test_you_say_no(self):
        cfg = make_config(Path(tempfile.mkdtemp()))
        self.assertEqual(find_other_films(cfg, FakeUI(False), make_disc([]), self._pick(), "Aliens"), [])


class FilmsInSeriesBoxTests(unittest.TestCase):
    """Evangelion Complete Series disc 5: both films in one playlist, the rest extras, no episodes."""

    def setUp(self):
        from discrip.thediscdb import DbDisc, DbTitle
        self.both = make_title(0, 9684, source="00000.mpls", segments=[0, 1, 25])
        self.promo = make_title(1, 1612, source="00004.mpls", segments=[6])
        self.making = make_title(2, 991, source="00003.m2ts", segments=[3])
        self.info = make_disc([self.both, self.promo, self.making], "EVANGELION D5")
        self.db = DbDisc("H", "Neon Genesis Evangelion", 1995, "Series", titles=[
            DbTitle(4, "00000.mpls", 9684, 1, "Neon Genesis Evangelion: Death & Rebirth", "Other"),
            DbTitle(0, "00004.mpls", 1612, 1, "promo video", "Extra"),
            DbTitle(14, "00003.m2ts", 991, 1, "Making of", "Featurette")])

    def test_films_not_episodes(self):
        from discrip import playlist, series
        from discrip.config import SeriesConfig
        self.assertTrue(series.films_disc(self.db))
        clips = [playlist.Clip("00000", 0, 4145), playlist.Clip("00001", 4145, 5209), playlist.Clip("00025", 9354, 330)]
        parts = {0: playlist.make_parts(self.both, clips)}
        plans, source = series.plan_episodes(self.info, SeriesConfig(), 1, 27, self.db, parts=parts)
        self.assertEqual(source, "thediscdb")
        kinds = [(p.kind, p.include, round(p.title.duration / 60)) for p in plans]
        self.assertIn(("film", True, 69), kinds)
        self.assertIn(("film", True, 87), kinds)
        self.assertFalse([p for p in plans if p.kind == "episode"])
        self.assertEqual(series.covered(plans), [])
        extras = {p.episode_title for p in plans if p.kind == "extra"}
        self.assertIn("promo video", extras)
        self.assertIn("Making of", extras)

    def test_episodes_on_disc_means_not_a_films_disc(self):
        from discrip import series
        from discrip.thediscdb import DbTitle
        self.db.titles.append(DbTitle(9, "00009.mpls", 1400, 1, "Angel Attack", "Episode", season=1, episode=1))
        self.assertFalse(series.films_disc(self.db))

    def test_films_named_and_filed_as_movies(self):
        from discrip import pipeline, series
        cfg = make_config(Path(tempfile.mkdtemp()))
        a = series.EpisodePlan(make_title(10400, 4145), True, 1, kind="film", note="film: piece 1")
        b = series.EpisodePlan(make_title(10401, 5209), True, 1, kind="film", note="film: piece 2")
        session = series.Session("Neon Genesis Evangelion", 1)
        sc = type("Sc", (), {"label": "EVANGELION D5", "kind": "bluray"})()
        out = pipeline._name_films(cfg, FakeUI(True, "The End of Evangelion (1997)"), sc, session, [a, b])
        self.assertEqual(out[10400]["dst"].parent.name, "The End of Evangelion (1997)")
        self.assertEqual(out[10400]["dst"].parent.parent, Path(cfg.paths.output_dir))
        self.assertEqual(out[10400]["year"], 1997)
        out = pipeline._name_films(cfg, FakeUI(None, None), sc, series.Session("Neon Genesis Evangelion", 1),
                                   [series.EpisodePlan(make_title(10401, 5209), True, 1, kind="film")])
        self.assertIn("film 1", out[10401]["display"])
        self.assertIn("no name yet", out[10401]["flag"])

    def test_review_notes_say_which_film_names_were_found(self):
        from discrip import lookup, pipeline, series
        cfg = make_config(Path(tempfile.mkdtemp()))
        death = series.EpisodePlan(make_title(10400, 4145), True, 1, kind="film", note="film: piece 1")
        end = series.EpisodePlan(make_title(10401, 5209), True, 1, kind="film", note="film: piece 2")
        odd = series.EpisodePlan(make_title(10402, 45 * 60), True, 1, kind="film")
        films = [lookup.Found("EVANGELION: DEATH (TRUE)²", 1998, "movie", 73, "TMDB"),
                 lookup.Found("Neon Genesis Evangelion: The End of Evangelion", 1997, "movie", 87, "TMDB")]
        calls = []
        with mock.patch.object(lookup, "show_films", lambda *a, **k: calls.append(1) or films), \
                mock.patch.object(lookup, "imdb_check", lambda cfg, f, d: f.year == 1997 or None):
            pipeline.note_film_names(cfg, "Neon Genesis Evangelion", [death, end, odd])
            self.assertIn("name found: EVANGELION: DEATH (TRUE)² (1998) (TMDB only", death.note)
            self.assertIn("you confirm it after 'Rip these'", death.note)
            self.assertIn("The End of Evangelion (1997) (TMDB + IMDb agree)", end.note)
            self.assertIn("no film name found — you type the name", odd.note)
            ui = FakeUI(True, None)                       # Enter: takes the name that was offered
            out = pipeline._name_films(cfg, ui, type("Sc", (), {"label": "EVANGELION D5", "kind": "bluray"})(),
                                       series.Session("Neon Genesis Evangelion", 1), [death, end])
        self.assertEqual(len(calls), 1)                   # looked up once, before the review
        self.assertEqual(out[10401]["year"], 1997)

    def test_cutting_the_playlist_says_films_not_episodes(self):
        from discrip import playlist
        from discrip.tools import Tool
        folder = Path(tempfile.mkdtemp())
        whole = folder / "Disc 5.mkv"
        whole.write_bytes(b"x")
        clips = [playlist.Clip("00000", 0, 4145), playlist.Clip("00001", 4145, 5209)]
        pieces = playlist.make_parts(self.both, clips)

        def mkvmerge(cmd, on_line, **kw):
            for n in (1, 2):
                (folder / f"Disc 5-part-00{n}.mkv").write_bytes(b"x")
            return 0
        names = {pieces[0].id: "EVANGELION: DEATH (TRUE)² (1998)", pieces[1].id: "The End of Evangelion (1997)"}
        with mock.patch.object(playlist.proc, "stream", mkvmerge), self.assertLogs("discrip", "INFO") as logs:
            out = playlist.split_title(Tool("mkvmerge", ("mkvmerge",)), whole, pieces, what="film", names=names)
        self.assertEqual(len(out), 2)                       # one whole file per film
        line = next(m for m in logs.output if "Cutting" in m)
        self.assertIn("into 2 films: EVANGELION: DEATH (TRUE)² (1998) (1:09:05), The End of Evangelion (1997) "
                      "(1:26:49)", line)
        self.assertNotIn("episode", line)


class RawFolderTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.cfg = make_config(self.base)
        self.disc = self.cfg.paths.rip_dir / "ALIEN 20261123"
        self.disc.mkdir(parents=True)
        (self.disc / "title_t05.mkv").write_bytes(b"left over")
        self.queue = EncodeQueue(self.base / "queue.json")

    def job(self, name, status, **kw):
        j = self.queue.add(Job(str(self.disc / name), "x.mkv", "p.json", "P", disc_key="HASH", **kw))
        self.queue.update(j, status=status)
        return j

    def test_deleted_when_all_encoded(self):
        a = self.job("a.mkv", DONE)
        self.job("b.mkv", DONE)
        self.assertTrue(remove_raw_folder(self.queue, self.cfg, a))
        self.assertFalse(self.disc.exists())

    def test_kept_while_something_waits(self):
        a = self.job("a.mkv", DONE)
        self.job("b.mkv", PENDING)
        self.assertFalse(remove_raw_folder(self.queue, self.cfg, a))
        self.assertTrue(self.disc.exists())

    def test_kept_while_ripping_or_for_added_files(self):
        a = self.job("a.mkv", DONE)
        with self.queue.ripping():
            self.assertFalse(remove_raw_folder(self.queue, self.cfg, a))
        added = self.queue.add(Job(str(self.disc / "mine.mkv"), "y.mkv", "p.json", "P"))
        self.queue.update(added, status=DONE)
        self.assertFalse(remove_raw_folder(self.queue, self.cfg, added))
        self.assertTrue(self.disc.exists())

    def worker(self):
        from discrip.jobqueue import EncodeWorker
        return EncodeWorker(self.queue, self.cfg, None)

    def test_a_raw_file_being_read_is_deleted_later(self):
        """Lost, 2026-12-31: the episode check was reading the rips (WinError 32), and 12 of them stayed for good."""
        from discrip.jobqueue import _delete_raw
        raw = self.disc / "a.mkv"
        raw.write_bytes(b"x")
        a = self.job("a.mkv", DONE)
        worker = self.worker()
        with mock.patch.object(Path, "unlink", side_effect=PermissionError(32, "used by another process")):
            with self.assertLogs("discrip", "WARNING"):
                self.assertFalse(_delete_raw(raw))
            self.queue.update(a, raw_left=True)
            worker._delete_left()
        self.assertTrue(raw.exists())
        self.assertTrue(EncodeQueue(self.base / "queue.json").jobs[0].raw_left)      # also after a restart
        worker._delete_left()
        self.assertTrue(raw.exists())                                                # not every 2 seconds
        worker._left_at = 0.0
        worker._delete_left()
        self.assertFalse(self.disc.exists())
        self.assertFalse(a.raw_left)

    def test_only_what_it_may_delete(self):
        """Not a rip another encode waits for, one to keep, or one left behind by an older DiscRip."""
        for name in ("a.mkv", "b.mkv", "c.mkv"):
            (self.disc / name).write_bytes(b"x")
        self.job("a.mkv", DONE, raw_left=True)
        self.job("a.mkv", PENDING)
        self.job("b.mkv", DONE, raw_left=True, delete_raw=False)
        self.job("c.mkv", DONE)
        self.worker()._delete_left()
        self.assertEqual(sorted(p.name for p in self.disc.glob("?.mkv")), ["a.mkv", "b.mkv", "c.mkv"])

    def test_never_outside_rip_dir(self):
        other = self.base / "elsewhere"
        other.mkdir()
        j = self.queue.add(Job(str(other / "a.mkv"), "x.mkv", "p.json", "P", disc_key="HASH"))
        self.queue.update(j, status=DONE)
        self.assertFalse(remove_raw_folder(self.queue, self.cfg, j))
        self.assertTrue(other.exists())


if __name__ == "__main__":
    unittest.main()
