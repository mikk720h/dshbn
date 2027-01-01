"""A title you say is an extra, or another cut of an episode: the review, the names, the queue and the notes."""

import unittest
from pathlib import Path
from unittest import mock

from discrip import duplicates, pipeline, series
from discrip.jobqueue import DONE, HELD, RUNNING, EncodeQueue, Job, can_mark, can_undo_rename, cut_name, mark_job, undo_rename
from tests.helpers import make_config, make_title
from tests.test_gui import HAVE_QT
from tests.test_pipeline import SERIES_DISC, Base, ScriptedUI

IMDB = "S{season}.E{episode} ∙ {episode_title}"


def plans_for(*numbers, season=9, **kw):
    return [series.EpisodePlan(make_title(i, 1300 + i), True, season, n, **kw) for i, n in enumerate(numbers)]


def session(**kw):
    s = series.Session("How I Met Your Mother", 9)
    s.episode_titles = {"22": "The End of the Aisle", "23": "Last Forever", "24": "No Such"}
    for k, v in kw.items():
        setattr(s, k, v)
    return s


class MarkTests(unittest.TestCase):
    def test_extra_moves_the_rest_down_and_back(self):
        p = plans_for(1, 2, 3, 5)
        series.mark_extra(p, p[1])
        self.assertEqual([x.episode for x in p], [1, None, 2, 5])            # 5 wasn't numbered on from it
        self.assertEqual((p[1].kind, p[1].include, p[1].episode_title), ("extra", True, "Season 9 extra 1"))
        series.mark_extra(p, p[0])
        self.assertEqual([x.episode for x in p], [None, None, 1, 5])
        self.assertEqual(p[0].episode_title, "Season 9 extra 2")
        self.assertEqual(series.validate_plan(p), [])
        series.undo_mark(p, p[0])
        series.undo_mark(p, p[1])
        self.assertEqual([(x.kind, x.episode, x.episode_title) for x in p], [("episode", n, "") for n in (1, 2, 3, 5)])

    def test_an_extra_of_the_whole_show(self):
        p = plans_for(1, 2, 3)
        series.mark_extra(p, p[1], True)
        self.assertEqual((p[1].whole_show, p[1].episode_title, p[2].episode), (True, "Extra 1", 2))
        cfg = make_config(Path("/tmp"), series={"season_folders": True})
        self.assertEqual(series.episode_path(cfg, "HIMYM", p[1], "mkv").parts[-3:], ("HIMYM", "Extras", "Extra 1.mkv"))
        entry = pipeline._plan_entry(p[1])
        self.assertTrue(entry["whole_show"])
        series.undo_mark(p, p[1])
        self.assertEqual((p[1].kind, p[1].whole_show, p[1].episode, p[2].episode), ("episode", False, 2, 3))

    def test_numbers_that_came_with_names_stay(self):
        p = plans_for(1, 2, 3, title_from="thediscdb", episode_title="Name")
        series.mark_extra(p, p[1])
        self.assertEqual([x.episode for x in p], [1, None, 3])
        self.assertEqual(p[1].episode_title, "Name")

    def test_a_double_episode_gives_up_two_numbers(self):
        p = plans_for(1, 3)
        p[0].episode_last = 2
        series.mark_extra(p, p[0])
        self.assertEqual(p[1].episode, 1)

    def test_cut(self):
        p = plans_for(22, 23, 24)
        self.assertIs(series.likely_cut_of(p, p[2]), p[1])                     # the one before it
        series.mark_cut(p, p[2], 23, "Alternative Cut", session().episode_titles)
        self.assertEqual((p[2].kind, p[2].code, p[2].episode_title),
                         ("cut", "S09E23", "Last Forever - Alternative Cut"))
        self.assertEqual(series.validate_plan(p), [])
        self.assertEqual(series.covered(p), [22, 23])
        series.renumber(p, 5)
        self.assertEqual([x.episode for x in p], [5, 6, 23])
        series.undo_mark(p, p[2])
        self.assertEqual((p[2].kind, p[2].episode), ("episode", 24))

    def test_cut_of_an_episode_after_it(self):
        p = plans_for(22, 23, 24)
        series.mark_cut(p, p[1], 24, "Extended Cut", session().episode_titles)
        self.assertEqual([(x.kind, x.episode) for x in p], [("episode", 22), ("cut", 23), ("episode", 23)])
        self.assertEqual(p[1].episode_title, "Last Forever - Extended Cut")

    def test_same_pieces_of_the_disc_win(self):
        p = plans_for(1, 2, 3)
        for x, segments in zip(p, ("1,2,3", "7,8", "1,2,4,3")):
            x.title = make_title(x.title.id, 1300, segments=[int(n) for n in segments.split(",")])
        self.assertIs(series.likely_cut_of(p, p[2]), p[0])

    def test_two_files_of_one_name_are_told(self):
        p = plans_for(1, 2)
        for x in p:
            series.mark_extra(p, x)
        p[1].episode_title = p[0].episode_title
        self.assertEqual(len(series.validate_plan(p)), 1)

    def test_typing_a_number_makes_it_an_episode_again(self):
        p = plans_for(1, 2)
        series.mark_extra(p, p[1])
        series.set_episode(p, p[1].title.id, 2)
        self.assertEqual((p[1].kind, p[1].episode, p[1].episode_title), ("episode", 2, ""))


class RipTests(Base):
    def test_ripped_named_and_remembered(self):
        self.use_disc(SERIES_DISC)
        store = series.SessionStore(self.cfg.state_dir)
        store.save(series.Session("Matador", 1))
        store.start("Matador", 1)

        def edit(plans):
            eps = series.included_episodes(plans)
            series.mark_extra(plans, eps[1])
            eps[1].episode_title = "Gag Reel"
            series.mark_cut(plans, eps[3], 2, "Alternative Cut")
        r = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(), ScriptedUI(edit=edit))
        self.assertEqual(sorted((j.kind, Path(j.dst).parent.name, Path(j.dst).stem) for j in r.jobs),
                         [("cut", "Matador", "Matador - S01E02 - Alternative Cut"),
                          ("episode", "Matador", "Matador - S01E01"), ("episode", "Matador", "Matador - S01E02"),
                          ("extra", "Extras", "Gag Reel")])
        self.assertEqual(store.active().next_episode, 3)
        known = next(iter(pipeline.KnownDiscs(self.cfg.state_dir / "known_discs.json")._load().values()))
        self.assertEqual(sorted(e["kind"] for e in known["episodes"]), ["cut", "episode", "episode", "extra"])
        self.run_worker()
        self.assertEqual({j.status for j in self.queue.jobs}, {DONE})
        self.assertTrue(all(Path(j.dst).is_file() for j in self.queue.jobs))


class QueueTests(Base):
    def file(self, name, **kw):
        p = self.dir / "TV" / "HIMYM" / f"{name}.mkv"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(name.encode())
        n = series.file_episodes(name)[1][0]
        job = self.queue.add(Job("x", str(p), "p", "n", kind="episode", label=f"HIMYM S09E{n:02d}", **kw))
        self.queue.update(job, status=DONE)
        return job

    def test_extra_and_back(self):
        j = self.file("S9.E24 ∙ No Such")
        old = j.dst
        mark_job(self.queue, j, "extra", "Gag Reel")
        new = self.dir / "TV" / "HIMYM" / "Season 09" / "Extras" / "Gag Reel.mkv"
        self.assertEqual((j.kind, j.dst, j.label, new.is_file()), ("extra", str(new), "HIMYM Gag Reel", True))
        q = EncodeQueue(self.queue.path)
        j = q.get(j.id)
        self.assertTrue(can_undo_rename(j))
        undo_rename(q, j)
        self.assertEqual((j.kind, j.dst, Path(old).is_file(), new.parent.parent.exists()), ("episode", old, True, False))

    def test_extra_of_the_whole_show_and_back(self):
        j = self.file("S9.E24 ∙ No Such")
        old = j.dst
        mark_job(self.queue, j, "extra", "Gag Reel", whole_show=True)
        new = self.dir / "TV" / "HIMYM" / "Extras" / "Gag Reel.mkv"
        self.assertEqual((j.dst, new.is_file()), (str(new), True))
        undo_rename(self.queue, j)
        self.assertEqual((j.dst, Path(old).is_file(), new.parent.exists()), (old, True, False))

    def test_cut_gets_the_episodes_name(self):
        self.file("S9.E23 ∙ Last Forever")
        j = self.file("S9.E24 ∙ No Such")
        name = cut_name(self.queue, j, 23, "Alternative Cut", IMDB)
        self.assertEqual(name, "S9.E23 ∙ Last Forever - Alternative Cut")
        mark_job(self.queue, j, "cut", name)
        self.assertEqual((j.kind, Path(j.dst).stem, Path(j.dst).is_file()), ("cut", name, True))
        self.assertEqual(cut_name(self.queue, j, 7, "Extended Cut", IMDB), "S9.E7 ∙ Extended Cut")

    def test_nothing_is_replaced(self):
        a, b = self.file("S9.E23 ∙ Last Forever"), self.file("S9.E24 ∙ No Such")
        mark_job(self.queue, a, "extra", "Gag Reel")
        with self.assertRaises(ValueError):
            mark_job(self.queue, b, "extra", "Gag Reel")
        self.assertEqual((b.kind, Path(b.dst).is_file()), ("episode", True))

    def test_when_it_can_be_done(self):
        for kw, want in (({}, True), ({"kind": "movie"}, False), ({"status": RUNNING}, False),
                         ({"status": HELD, "review": "disc"}, False)):
            self.assertEqual(can_mark(Job("a", "b", "p", "n", **{"kind": "episode", **kw})), want, kw)


class DuplicateTests(unittest.TestCase):
    def files(self, *names):
        return [{"path": f"/tv/HIMYM/{n}", "kind": "Blu-ray" if n.endswith("mkv") else "DVD", "season": 9, "numbers": [23],
                 "coded": True} for n in names]

    def test_another_cut_is_no_duplicate(self):
        for cut in ("mkv", "mp4"):
            self.assertEqual(duplicates.of_show(self.files("S9.E23 ∙ Last Forever.mkv",
                                                           f"S9.E23 ∙ Last Forever - Alternative Cut.{cut}")), {})
        self.assertEqual(duplicates.of_show(self.files("S9.E23 ∙ Last Forever.mp4",
                                                       "S9.E23 ∙ Last Forever - Alternative Cut.mkv")), {})

    def test_real_ones_are_still_told(self):
        self.assertTrue(duplicates.of_show(self.files("S9.E23 ∙ Last Forever.mkv", "S9.E23 ∙ Last Forever - 1080p.mkv")))
        self.assertTrue(duplicates.of_show(self.files("S9.E23 ∙ Last Forever.mkv", "S9.E23 ∙ Something.mkv")))


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_buttons(self):
        from PySide6.QtWidgets import QDialog
        from discrip.gui import dialogs
        d = dialogs.EpisodeReviewDialog(plans_for(21, 22, 23, 24), "HIMYM", IMDB, 21, session())
        self.assertFalse(d.extra_btn.isEnabled() or d.cut_btn.isEnabled())
        d.tree.topLevelItem(0).setSelected(True)
        d.extra_btn.click()
        self.assertEqual([p.episode for p in d.plans], [None, 21, 22, 23])
        self.assertEqual(d.tree.topLevelItem(0).text(d.COL_NAME), "Season 09/Extras/Season 9 extra 1")
        d.show_extra_btn.click()                                 # the wrong one pressed: the other puts it right
        self.assertEqual(d.tree.topLevelItem(0).text(d.COL_NAME), "Extras/Season 9 extra 1")
        self.assertEqual((d.extra_btn.isEnabled(), d.show_extra_btn.isEnabled()), (True, False))
        self.assertEqual([p.episode for p in d.plans], [None, 21, 22, 23])
        self.assertFalse(d.unmark_btn.isHidden())
        d.tree.clearSelection()
        d.tree.topLevelItem(3).setSelected(True)
        with mock.patch.object(dialogs.CutDialog, "exec", return_value=QDialog.Accepted):
            d.cut_btn.click()
        self.assertEqual(d.tree.topLevelItem(3).text(d.COL_NAME), "S9.E22 ∙ The End of the Aisle - Alternative Cut")
        self.assertEqual(d.tree.topLevelItem(3).text(d.COL_EP), "cut of 22")
        d._read_back()
        self.assertEqual([p.kind for p in d.plans], ["extra", "episode", "episode", "cut"])
        d.unmark_btn.click()
        self.assertEqual((d.plans[3].kind, d.plans[3].episode), ("episode", 23))

    def test_right_click_in_the_queue(self):
        import tempfile
        from types import SimpleNamespace
        from PySide6.QtWidgets import QDialog
        from discrip.gui import dialogs, mainwindow
        with tempfile.TemporaryDirectory() as tmp:
            q = EncodeQueue(Path(tmp) / "queue.json")
            jobs = [q.add(Job("x", str(Path(tmp) / f"S9.E{n} ∙ {t}.mkv"), "p", "n", kind="episode", label=f"HIMYM S09E{n} {t}"))
                    for n, t in ((23, "Last Forever"), (24, "No Such"), (25, "Other"))]
            win = SimpleNamespace(queue=q, refresh_queue=lambda: None,
                                  cfg=SimpleNamespace(series=SimpleNamespace(naming=IMDB)))
            with mock.patch.object(mainwindow, "QInputDialog") as ask:
                ask.getText.return_value = ("Gag Reel", True)
                mainwindow.MainWindow.mark_job(win, jobs[2])
            real = dialogs.CutDialog
            with mock.patch.object(dialogs, "CutDialog", lambda *a: real(*a[:3])), \
                    mock.patch.object(real, "exec", return_value=QDialog.Accepted):
                mainwindow.MainWindow.mark_job(win, jobs[1], cut=True)
            self.assertEqual([(j.kind, Path(j.dst).stem) for j in jobs],
                             [("episode", "S9.E23 ∙ Last Forever"), ("cut", "S9.E23 ∙ Last Forever - Alternative Cut"),
                              ("extra", "Gag Reel")])


if __name__ == "__main__":
    unittest.main()
