"""The films on your server (only looked at), "you already have it", and DiscRip's notes."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import notes, pipeline, serverfilms
from discrip.jobqueue import DONE
from tests.stubs.fake_makemkvcon import DISC
from tests.test_pipeline import Base, ScriptedUI
from tests.test_window_fit import WindowFitTests


def put(root, *names):
    for n in names:
        p = Path(root) / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")


def snapshot(root):
    return sorted((str(p), p.stat().st_mtime_ns) for p in Path(root).rglob("*"))


class ListTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)
        self.server = self.dir / "server"
        put(self.server, "Alien (1979) [imdbid-tt0078748] [tmdbid-348]/Alien (1979).mp4",
            "Heat (1995)/Heat (1995).mkv", "Heat (1995)/Heat (1995)-trailer.mp4", "Heat (1995)/poster.jpg",
            "Rocky Box/Rocky (1976).mkv", "Rocky Box/Rocky II (1979).mp4",
            "Dune (1984)/Dune (1984).mkv", "Dune (1984)/Dune (1984).mp4", "Dune (1984)/extras/Making of.mp4",
            "Lost (2004)/S1.E1 ∙ Pilot.mkv", "Lost 2 (2005)/Season 01/Lost S01E01.mkv", "Loose (2001).mp4")
        self.cfg = SimpleNamespace(state_dir=self.dir / "state", behavior=SimpleNamespace(server_films=str(self.server)),
                                   paths=SimpleNamespace(output_dir=self.dir / "Movies"))

    def test_list(self):
        got = {f["name"]: f["kinds"] for f in serverfilms.films_in(self.server)}
        self.assertEqual(got, {"Alien": ["DVD"], "Heat": ["Blu-ray"], "Rocky": ["Blu-ray"], "Rocky II": ["DVD"],
                               "Dune": ["Blu-ray", "DVD"], "Loose": ["DVD"]})

    def test_nothing_on_the_server_is_touched(self):
        before = snapshot(self.server)
        serverfilms.refresh(self.cfg)
        serverfilms.have(self.cfg, "Alien", 1979)
        serverfilms.remember_to_delete(self.cfg, Path("m/Alien (1979) [tmdbid-348]/Alien (1979).mkv"), "bluray")
        serverfilms.tidy_notes(self.cfg)
        self.assertEqual(snapshot(self.server), before)

    def test_the_module_can_only_read(self):
        code = Path(serverfilms.__file__).read_text()
        for word in ("unlink", "rmdir", "rmtree", "shutil", "os.rename", "os.remove"):
            self.assertNotIn(word, code)

    def test_last_list_while_the_server_sleeps(self):
        self.assertEqual(len(serverfilms.films(self.cfg)), 6)
        self.server.rename(self.dir / "away")
        path = self.cfg.state_dir / serverfilms.FILE
        data = json.loads(path.read_text())
        path.write_text(json.dumps({**data, "at": 0}))
        self.assertEqual(len(serverfilms.films(self.cfg)), 6)
        self.cfg.behavior.server_films = str(self.dir / "another")
        self.assertEqual(serverfilms.films(self.cfg), [])

    def test_find(self):
        films = serverfilms.films_in(self.server)
        self.assertEqual(serverfilms.find(films, "Other name", None, 348)["name"], "Alien")
        self.assertEqual(serverfilms.find(films, "heat", 1995)["name"], "Heat")
        self.assertIsNone(serverfilms.find(films, "Heat", 1986))
        self.assertIsNone(serverfilms.find(films, "Dune", 2021))
        self.assertIsNone(serverfilms.find(films, "Alien", 1979, 999))        # another film's number

    def test_question(self):
        self.assertIn("on Blu-ray, on your server", serverfilms.question("Heat", ["Blu-ray"], "on your server", "dvd"))
        self.assertEqual(serverfilms.question("Alien", ["DVD"], "on your server", "bluray"), "")
        self.assertIn("from DVD", serverfilms.question("Alien", ["DVD"], "on your server", "dvd"))
        self.assertEqual(serverfilms.question("X", [], "", "dvd"), "")

    def test_reminder_comes_and_goes(self):
        new = Path("m/Alien (1979) [tmdbid-348]/Alien (1979).mkv")
        self.assertEqual(serverfilms.remember_to_delete(self.cfg, new, "dvd"), "")
        self.assertIn("Alien (1979).mp4 on your server", serverfilms.remember_to_delete(self.cfg, new, "bluray"))
        serverfilms.remember_to_delete(self.cfg, new, "bluray")
        self.assertEqual(len(notes.load(self.cfg.state_dir)), 1)
        serverfilms.tidy_notes(self.cfg)
        self.assertEqual(len(notes.load(self.cfg.state_dir)), 1)
        next(self.server.glob("Alien*/*.mp4")).unlink()                       # you deleted it
        serverfilms.refresh(self.cfg)
        serverfilms.tidy_notes(self.cfg)
        self.assertEqual(notes.load(self.cfg.state_dir), [])

    def test_reminder_stays_while_the_server_is_away(self):
        serverfilms.remember_to_delete(self.cfg, Path("m/Alien (1979)/Alien (1979).mkv"), "bluray")
        self.server.rename(self.dir / "away")
        serverfilms.refresh(self.cfg)
        serverfilms.tidy_notes(self.cfg)
        self.assertEqual(len(notes.load(self.cfg.state_dir)), 1)
        self.cfg.behavior.server_films = ""                                   # not looked at any more
        serverfilms.tidy_notes(self.cfg)
        self.assertEqual(len(notes.load(self.cfg.state_dir)), 1)


class RipTests(Base):
    def setUp(self):
        super().setUp()
        self.server = self.dir / "server"
        self.server.mkdir()
        self.cfg.behavior.server_films = str(self.server)

    def rip(self, kind, answer=None):
        self.use_disc({**DISC, "type": "DVD disc" if kind == "dvd" else "Blu-ray disc"})
        ui = ScriptedUI(confirm=answer)
        r = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(name="Heat", year=1995), ui)
        return r, [q for k, q in ui.asked if "already have" in q]

    def test_dvd_of_a_film_on_bluray(self):
        put(self.server, "Heat (1995)/Heat (1995).mkv")
        r, asked = self.rip("dvd", False)
        self.assertEqual(len(asked), 1)
        self.assertIn("you already have Heat", r.skipped)
        self.assertEqual(self.queue.jobs, [])
        r, asked = self.rip("dvd", True)
        self.assertTrue(r.ripped)

    def test_nobody_to_ask_rips(self):
        put(self.server, "Heat (1995)/Heat (1995).mkv")
        self.assertTrue(self.rip("dvd", None)[0].ripped)

    def test_bluray_of_a_film_from_dvd(self):
        put(self.server, "Heat (1995)/Heat (1995).mp4")
        r, asked = self.rip("bluray", False)
        self.assertEqual(asked, [])
        self.run_worker()
        job = self.queue.jobs[0]
        self.assertEqual(job.status, DONE)
        self.assertIn("Remember to delete the DVD version of Heat (1995)", job.reminder)
        self.assertTrue((self.server / "Heat (1995)/Heat (1995).mp4").exists())
        self.assertEqual(len(notes.load(self.cfg.state_dir)), 1)


class NotesWindowTests(WindowFitTests):
    def test_button_and_window(self):
        win = self.open()
        self.assertEqual(win.discrip_notes_btn.text(), "DiscRip's notes")
        notes.add(win.cfg.state_dir, "Remember to delete the DVD version of Alien (1979).")
        win.refresh_queue()
        self.assertEqual(win.discrip_notes_btn.text(), "DiscRip's notes (1)")
        win.discrip_notes_btn.click()
        d = win._discrip_notes
        self.addCleanup(d.close)                                          # a left-over window holds other tests up
        self.assertEqual(len(d.boxes), 1)
        d.boxes[0].click()
        self.assertEqual(win.discrip_notes_btn.text(), "DiscRip's notes")
        self.assertEqual(notes.load(win.cfg.state_dir), [])

    def test_question_mark_cut_and_put_back(self):
        from PySide6.QtWidgets import QApplication
        win = self.open()
        folder = win.cfg.state_dir
        self.assertTrue(win.notes_mark.isHidden())
        notes.add(folder, "Delete the DVD version of Alien (1979).", film=["Alien", 1979, 348])
        notes.add(folder, "Look at Heat.")
        before = notes.load(folder)
        win.refresh_queue()
        self.assertFalse(win.notes_mark.isHidden())
        win.notes_mark.clicked.emit()                                     # opens the one with something in it
        d = win._discrip_notes
        self.addCleanup(d.close)                                          # a left-over window holds other tests up
        self.assertTrue(d.isVisible())
        self.assertIsNone(win._notes)
        self.assertTrue(d.back_btn.isHidden())
        with mock.patch.object(type(QApplication.clipboard()), "text", return_value="another program's"):
            d.cut_btn.click()
        self.assertEqual(notes.load(folder), before)                      # not on the clipboard: nothing goes
        d.cut_btn.click()
        text = QApplication.clipboard().text()
        self.assertIn("Alien (1979).\n\n", text)
        self.assertIn("Look at Heat.", text)
        self.assertEqual((notes.load(folder), d.boxes), ([], []))
        self.assertTrue(win.notes_mark.isHidden())
        self.assertFalse(d.cut_btn.isEnabled())
        win.show_notes()
        self.addCleanup(win._notes.close)
        win._notes.edit.setPlainText("mine")
        self.assertFalse(win.notes_mark.isHidden())                       # now for your own notes
        notes.add(folder, "New one.")
        d.back_btn.click()
        self.assertEqual(notes.load(folder)[:2], before)                  # with what DiscRip knows about them
        self.assertEqual(len(d.boxes), 3)
        self.assertEqual(win.discrip_notes_btn.text(), "DiscRip's notes (3)")
        self.assertTrue(d.back_btn.isHidden())
        win._notes.edit.setPlainText("")
        self.assertFalse(win.notes_mark.isHidden())                       # DiscRip's are still there

    def test_film_list(self):
        win = self.open()
        from discrip.gui.serverfilmsdialog import ServerFilmsDialog
        with tempfile.TemporaryDirectory() as t:
            put(t, "Alien (1979)/Alien (1979).mp4", "Heat (1995)/Heat (1995).mkv")
            win.cfg.behavior.server_films = t
            d = ServerFilmsDialog(win.cfg)
            d._thread.join(10)
            d._looked()
            self.assertEqual(d.table.rowCount(), 2)
            self.assertEqual(d.table.item(0, 2).text(), "DVD (MP4)")
            d.which.setCurrentIndex(2)
            self.assertEqual([f["name"] for f in d.shown()], ["Heat"])
            d.close()
            win.cfg.behavior.server_films = ""


for _n in [n for n in dir(WindowFitTests) if n.startswith("test_")]:
    setattr(NotesWindowTests, _n, None)                    # only this file's own window tests
del WindowFitTests, Base

if __name__ == "__main__":
    unittest.main()
