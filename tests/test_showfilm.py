"""A film that belongs in a show: its number, its place for Jellyfin, the queue and the windows."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from discrip import addfiles, jobqueue, showfilm
from discrip.addfiles import FileEntry
from discrip.jobqueue import DONE, PENDING, RUNNING, EncodeQueue, Job, rename_job
from discrip.showfilm import AFTER, SEASON, START, Place
from tests.helpers import make_config
from tests.test_gui import HAVE_QT

IMDB = "S{season}.E{episode} ∙ {episode_title}"
SHOW = "Star Wars The Clone Wars"
FILM = "Star Wars - The Clone Wars (2008)"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = make_config(Path(tmp.name), series={"naming": IMDB})
        self.folder = self.cfg.paths.series_dir / f"{SHOW} (2008) [tmdbid-4194]"
        self.folder.mkdir(parents=True)
        for n in ("S1.E1 ∙ Ambush", "S1.E2 ∙ Rising", "S2.E1-E2 ∙ Two", "S0.E1 ∙ Special"):
            (self.folder / f"{n}.mkv").write_bytes(b"x")
        self.queue = EncodeQueue(Path(tmp.name) / "queue.json")

    def film(self, status=DONE):
        dst = self.cfg.paths.output_dir / FILM / f"{FILM}.mkv"
        job = Job(src="raw.mkv", dst=str(dst), preset_file="p", preset_name="n", label=FILM, status=status)
        if status == DONE:
            dst.parent.mkdir(parents=True)
            dst.write_bytes(b"film")
        self.queue.add(job)
        return job


class ShowFilmTests(Base):
    def test_what_there_is_to_choose_from(self):
        self.queue.add(Job(src="r", dst=str(self.folder / "S2.E3 ∙ New.mkv"), preset_file="p", preset_name="n", kind="episode"))
        self.assertEqual(showfilm.shows(self.cfg, self.queue), [SHOW])
        self.assertEqual(list(showfilm.episodes(self.cfg, self.queue, SHOW)), [(1, 1), (1, 2), (2, 2), (2, 3)])

    def test_its_place_in_jellyfins_words(self):
        before = lambda s, e: f"<airsbefore_season>{s}</airsbefore_season>\n  <airsbefore_episode>{e}</airsbefore_episode>"
        self.assertEqual(Place(SHOW, AFTER, 1, 2).airs(), before(1, 3))
        self.assertEqual(Place(SHOW, START, 1, 1).airs(), before(1, 1))
        self.assertEqual(Place(SHOW, SEASON, 2).airs(), "<airsafter_season>2</airsafter_season>")
        self.assertIn("<title>A &amp; B</title>\n  <year>2008</year>", showfilm.nfo_text("A & B (2008)", Place(SHOW), 101))

    def test_an_added_film_is_in_both(self):
        entry = FileEntry(Path("x.mkv"), "showfilm", FILM, place=Place(SHOW, AFTER, 1, 2))
        job = addfiles.make_job(self.cfg, entry, queue=self.queue)
        self.assertEqual(Path(job.dst), self.cfg.paths.output_dir / FILM / f"{FILM}.mkv")
        self.assertEqual(Path(job.in_show), self.folder / "S0.E101 ∙ Star Wars - The Clone Wars")
        self.assertEqual((job.kind, job.label, job.place["episode"]), ("movie", FILM, 2))
        self.queue.add(job)
        self.assertEqual(Path(addfiles.make_job(self.cfg, entry, queue=self.queue).in_show).name[:7], "S0.E102")
        self.assertEqual(EncodeQueue(self.queue.path).jobs[0].place, job.place)
        with self.assertRaises(ValueError):
            addfiles.make_job(self.cfg, FileEntry(Path("x.mkv"), "showfilm", FILM))

    def test_a_show_that_is_only_on_the_server(self):
        import json
        name = "star wars the clone wars - chronological order"
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        listed = self.cfg.state_dir / "server_films.json"
        self.addCleanup(listed.unlink)
        listed.write_text(json.dumps({"films": [], "shows": [
            {"name": name, "year": 2008, "tmdb": 4194, "seasons": {"0": {"101": ["DVD"]}, "1": {"1": ["DVD"], "2": ["DVD"]}}}]}))
        self.assertEqual(showfilm.shows(self.cfg, self.queue), [SHOW, name])
        self.assertEqual(showfilm.episodes(self.cfg, self.queue, name), {(1, 1): "S1.E1", (1, 2): "S1.E2"})
        with mock.patch("discrip.addfiles._show_ids", side_effect=AssertionError("looked up")):
            job = addfiles.make_job(self.cfg, FileEntry(Path("x.mkv"), "showfilm", FILM, place=Place(name, AFTER, 1, 2)))
        self.assertEqual(Path(job.in_show).relative_to(self.cfg.paths.series_dir).as_posix(),
                         f"{name}/S0.E102 ∙ Star Wars - The Clone Wars")          # 101 is on the server

    def test_season_folders(self):
        cfg = make_config(self.cfg.paths.series_dir.parent, series={"naming": IMDB, "season_folders": True})
        self.assertEqual(showfilm.second_name(cfg, None, FILM, Place(SHOW)).parent, self.folder / "Season 00")

    def names(self):
        return sorted(p.name for p in self.folder.iterdir() if p.name.startswith("S0.E1") and "Special" not in p.name)

    def test_an_encoded_film_goes_in_and_out(self):
        job = self.film()
        film = Path(job.dst)
        film.with_name(f"{FILM}.Danish.da.srt").write_text("hej")
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW, AFTER, 1, 2))
        t = "S0.E101 ∙ Star Wars - The Clone Wars"
        self.assertEqual(self.names(), [f"{t}.Danish.da.srt", f"{t}.mkv", f"{t}.nfo"])
        self.assertTrue(os.path.samefile(film, self.folder / f"{t}.mkv"))
        self.assertIn("<airsbefore_episode>3<", (self.folder / f"{t}.nfo").read_text("utf-8"))
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW, SEASON, 1))       # another place, the same file
        self.assertIn("<airsafter_season>1<", (self.folder / f"{t}.nfo").read_text("utf-8"))
        self.assertEqual(len(self.names()), 3)
        rename_job(self.queue, job, "Another Name (2008)")
        self.assertIn("<title>Another Name</title>", (self.folder / f"{t}.nfo").read_text("utf-8"))
        showfilm.take_out(self.queue, job)
        self.assertEqual((self.names(), job.place, job.in_show), ([], {}, ""))
        self.assertEqual(Path(job.dst).read_bytes(), b"film")
        self.assertTrue((self.folder / "S0.E1 ∙ Special.mkv").is_file())

    def test_a_changed_film_changes_in_the_show(self):
        job = self.film()
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW))
        new = Path(job.dst).with_name("new")
        new.write_bytes(b"with Danish")
        os.replace(new, job.dst)                                    # a second file: the link still has the old one
        showfilm.sync(job)
        self.assertEqual(Path(job.in_show + ".mkv").read_bytes(), b"with Danish")

    def test_a_copy_where_links_dont_work(self):
        job = self.film()
        with mock.patch.object(showfilm.os, "link", side_effect=OSError("no links here")):
            showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW))
            with mock.patch.object(showfilm, "copy", side_effect=AssertionError("copied twice")):
                showfilm.sync(job)
        self.assertEqual(Path(job.in_show + ".mkv").read_bytes(), b"film")
        self.assertFalse(any(p.name.endswith(".part") for p in self.folder.iterdir()))

    def test_what_isnt_discrips_stays(self):
        job = self.film()
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW))
        Path(job.in_show + ".nfo").write_text("<episodedetails/>")       # somebody else's now
        showfilm.take_out(self.queue, job)
        self.assertEqual(len(self.names()), 2)

    def test_the_only_file_left_is_never_deleted(self):
        job = self.film()
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW))
        Path(job.dst).unlink()
        with self.assertRaises(ValueError):
            showfilm.take_out(self.queue, job)
        self.assertTrue(Path(job.in_show + ".mkv").is_file())

    def test_another_show(self):
        job = self.film()
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW))
        showfilm.put_in_show(self.cfg, self.queue, job, Place("Other", SEASON, 1))
        self.assertEqual(self.names(), [])
        self.assertTrue((self.cfg.paths.series_dir / "Other" / "S0.E101 ∙ Star Wars - The Clone Wars.mkv").is_file())

    def test_not_while_it_is_encoded_or_split(self):
        job = self.film(PENDING)
        self.assertTrue(showfilm.can_place(job))
        for change in ({"status": RUNNING}, {"part": 1}, {"kind": "episode"}, {"stage": "encoded"}):
            with mock.patch.multiple(job, **change):
                self.assertFalse(showfilm.can_place(job), change)

    def test_it_goes_in_the_show_when_it_is_encoded(self):
        job = self.film(PENDING)
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW))
        self.assertEqual(self.names(), [])
        from types import SimpleNamespace
        worker = jobqueue.EncodeWorker(self.queue, self.cfg, SimpleNamespace(mkvmerge=None, ffprobe=None))

        def finish(j, *a, **k):
            Path(j.dst).parent.mkdir(parents=True)
            Path(j.dst).write_bytes(b"film")
            return Path(j.dst)
        with mock.patch.object(jobqueue, "finish_job", finish):
            worker._finish(job)
        self.assertEqual((job.status, len(self.names())), (DONE, 2))


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowTests(Base):
    def setUp(self):
        super().setUp()
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])

    def test_choosing_the_place(self):
        from discrip.gui.dialogs import ShowPlaceDialog
        d = ShowPlaceDialog(self.cfg, self.queue, FILM)
        self.assertEqual(d.show_box.currentText(), SHOW)
        self.assertEqual([d.where_box.itemText(i) for i in range(d.where_box.count())],
                         ["First, before everything else", "After S1.E1 ∙ Ambush", "After S1.E2 ∙ Rising", "Last in season 1",
                          "After S2.E1-E2 ∙ Two", "Last in season 2 (the end of the show)"])
        d.where_box.setCurrentIndex(2)
        self.assertEqual(d.answer(), Place(SHOW, AFTER, 1, 2))
        again = ShowPlaceDialog(self.cfg, self.queue, FILM, Place(SHOW, SEASON, 1))
        self.assertEqual(again.where_box.currentText(), "Last in season 1")
        d.show_box.setCurrentText("Nothing Like It")              # no episodes known: type the numbers
        d.season.setValue(3)
        d.episode.setValue(4)
        self.assertEqual(d.answer(), Place("Nothing Like It", AFTER, 3, 4))
        d.where_box.setCurrentIndex(2)
        self.assertEqual(d.answer(), Place("Nothing Like It", START, 1, 1))
        d.show_box.setCurrentText("")
        self.assertIsNone(d.answer())

    def test_adding_a_file(self):
        from PySide6.QtWidgets import QDialog, QWidget
        from discrip.gui import dialogs
        main = QWidget()
        main.cfg, main.queue = self.cfg, self.queue
        d = dialogs.AddFilesDialog([FileEntry(Path("a.mkv"), "movie", SHOW)], main)
        self.assertTrue(d.table.isColumnHidden(4))
        d.kind_boxes[0].setCurrentIndex(2)
        with mock.patch.object(dialogs.QMessageBox, "warning") as told:
            d._ok()
        told.assert_called_once()
        with mock.patch.object(dialogs.ShowPlaceDialog, "exec", lambda s: (s.where_box.setCurrentIndex(2), QDialog.Accepted)[1]):
            d._kind_picked(0)
        self.assertFalse(d.table.isColumnHidden(4))
        self.assertEqual(d.place_btns[0].text(), f"After {SHOW} S1.E2")
        self.assertEqual((d.values()[0].kind, d.values()[0].place), ("showfilm", Place(SHOW, AFTER, 1, 2)))


if __name__ == "__main__":
    unittest.main()
