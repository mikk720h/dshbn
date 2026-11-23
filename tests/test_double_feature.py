"""Two films on one disc (double feature), long extras that are not films, raw folder cleanup."""

import tempfile
import unittest
from pathlib import Path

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

    def test_never_outside_rip_dir(self):
        other = self.base / "elsewhere"
        other.mkdir()
        j = self.queue.add(Job(str(other / "a.mkv"), "x.mkv", "p.json", "P", disc_key="HASH"))
        self.queue.update(j, status=DONE)
        self.assertFalse(remove_raw_folder(self.queue, self.cfg, j))
        self.assertTrue(other.exists())


if __name__ == "__main__":
    unittest.main()
