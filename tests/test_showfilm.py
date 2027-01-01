"""A film that belongs in a show: its number, its place for Jellyfin, the queue and the windows."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from discrip import addfiles, jobqueue, opensubs, showfilm
from discrip.addfiles import FileEntry
from discrip.jobqueue import DONE, PENDING, RUNNING, EncodeQueue, Job, rename_job, undo_rename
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

    def test_an_added_film_goes_in_the_show(self):
        entry = FileEntry(Path("x.mkv"), "showfilm", FILM, place=Place(SHOW, AFTER, 1, 2))
        job = addfiles.make_job(self.cfg, entry, queue=self.queue)
        self.assertEqual((Path(job.dst).parent, Path(job.dst).name), (self.folder, "S0.E101 ∙ Star Wars - The Clone Wars.mkv"))
        self.assertEqual((job.kind, job.label, job.place["episode"]), ("showfilm", FILM, 2))
        self.queue.add(job)
        self.assertEqual(Path(addfiles.make_job(self.cfg, entry, queue=self.queue).dst).name[:7], "S0.E102")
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
        self.assertEqual(Path(job.dst).relative_to(self.cfg.paths.series_dir).as_posix(),
                         f"{name}/S0.E102 ∙ Star Wars - The Clone Wars.mkv")          # 101 is on the server

    def test_season_folders(self):
        cfg = make_config(self.cfg.paths.series_dir.parent, series={"naming": IMDB, "season_folders": True})
        self.assertEqual(showfilm.destination(cfg, None, FILM, Place(SHOW), "mkv").parent, self.folder / "Season 00")

    def test_an_encoded_film_moves_and_back(self):
        job = self.film()
        old = Path(job.dst)
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW, AFTER, 1, 2))
        new, note = Path(job.dst), Path(job.dst).with_suffix(".nfo")
        self.assertEqual((new.read_bytes(), old.parent.exists(), job.kind), (b"film", False, "showfilm"))
        self.assertIn("<airsbefore_episode>3<", note.read_text("utf-8"))
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW, AFTER, 1, 1))     # another place, the same file
        self.assertEqual(Path(job.dst), new)
        self.assertIn("<airsbefore_episode>2<", note.read_text("utf-8"))
        ask = opensubs.what_to_ask(new, job.kind)
        self.assertEqual(ask, {"query": "star wars - the clone wars", "year": 2008, "type": "movie"})
        undo_rename(self.queue, job)
        self.assertEqual((Path(job.dst), job.kind, job.place, old.read_bytes()), (old, "movie", {}, b"film"))
        self.assertFalse(note.exists())
        self.assertTrue((self.folder / "S0.E1 ∙ Special.mkv").is_file())

    def test_last_in_a_season_is_the_next_episode(self):
        job = self.film()
        old, last = Path(job.dst), Place(SHOW, SEASON, 2)
        showfilm.put_in_show(self.cfg, self.queue, job, last)
        new = Path(job.dst)
        self.assertEqual((new.parent, new.name), (self.folder, "S2.E3 ∙ Star Wars - The Clone Wars.mkv"))
        self.assertFalse(new.with_suffix(".nfo").exists())
        showfilm.put_in_show(self.cfg, self.queue, job, last)                         # the same again: nothing moves
        self.assertEqual(Path(job.dst), new)
        self.assertEqual(opensubs.what_to_ask(new, job.kind), {"query": "star wars - the clone wars", "type": "movie"})
        rename_job(self.queue, job, "S2.E3 ∙ The Film")
        with self.assertRaises(ValueError):
            rename_job(self.queue, job, "S0.E3 ∙ The Film")
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW, START, 1))        # and to a place in between
        self.assertEqual(Path(job.dst).name, "S0.E101 ∙ The Film.mkv")
        self.assertTrue(Path(job.dst).with_suffix(".nfo").is_file())
        showfilm.put_in_show(self.cfg, self.queue, job, last)
        self.assertEqual(sorted(p.name for p in self.folder.glob("*.nfo")), [])
        self.assertFalse(old.exists())

    def test_the_number_leaves_room_for_episodes_still_to_be_ripped(self):
        from discrip import series
        s = series.Session(SHOW, 2)
        s.episode_titles = {str(n): "x" for n in range(1, 14)}
        with mock.patch.object(series.SessionStore, "all", lambda _: [s, series.Session("Lost", 2, 99)]):
            self.assertEqual(showfilm.free_number(self.cfg, self.queue, Place(SHOW, SEASON, 2)), (2, 14))

    def test_renaming_it(self):
        job = self.film()
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW))
        with self.assertRaises(ValueError):
            rename_job(self.queue, job, "The Film")
        old = Path(job.dst)
        rename_job(self.queue, job, "S0.E101 ∙ The Film")
        self.assertEqual((job.label, old.with_suffix(".nfo").exists()), ("The Film (2008)", False))
        self.assertIn("<title>The Film</title>", Path(job.dst).with_suffix(".nfo").read_text("utf-8"))

    def test_a_note_that_isnt_discrips_stays(self):
        job = self.film()
        mine = Path(job.dst).with_suffix(".nfo")
        mine.write_text("<movie/>")
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW))
        self.assertEqual(mine.read_text(), "<movie/>")

    def test_not_while_it_is_encoded_or_split(self):
        job = self.film(PENDING)
        self.assertTrue(showfilm.can_place(job))
        for change in ({"status": RUNNING}, {"part": 1}, {"kind": "episode"}, {"stage": "encoded"}):
            with mock.patch.multiple(job, **change):
                self.assertFalse(showfilm.can_place(job), change)

    def test_the_note_is_there_before_the_film(self):
        job = self.film(PENDING)
        showfilm.put_in_show(self.cfg, self.queue, job, Place(SHOW))
        note = Path(job.dst).with_suffix(".nfo")
        self.assertFalse(note.exists())                         # not before it is encoded
        work = self.cfg.paths.series_dir.parent / "work.mkv"
        work.write_bytes(b"encoded")
        job.work, job.delete_raw = str(work), False
        seen = []

        def into(w, dst, *a, **k):
            seen.append(note.exists())
            return dst
        from types import SimpleNamespace
        tools = SimpleNamespace(mkvmerge=None, ffprobe=None)
        with mock.patch.object(jobqueue, "into_library", into), mock.patch.object(jobqueue.verify, "verify_file"), \
                mock.patch.object(jobqueue, "tracknames"), mock.patch.object(jobqueue, "_subtitle_lines", return_value={}), \
                mock.patch("discrip.warnline.drop_warnings"):
            jobqueue.finish_job(job, self.cfg, tools, queue=self.queue)
        self.assertEqual(seen, [True])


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
                         ["First, before everything else", "After S1.E1 ∙ Ambush", "After S1.E2 ∙ Rising", "Last in season 1, as S1.E3",
                          "After S2.E1-E2 ∙ Two", "Last in season 2, as S2.E3 (the end of the show)"])
        d.where_box.setCurrentIndex(2)
        self.assertEqual(d.answer(), Place(SHOW, AFTER, 1, 2))
        again = ShowPlaceDialog(self.cfg, self.queue, FILM, Place(SHOW, SEASON, 1))
        self.assertEqual(again.where_box.currentText(), "Last in season 1, as S1.E3")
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
