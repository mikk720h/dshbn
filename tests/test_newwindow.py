"""The new window (This disc, Library, split Progress box) and the classic backup window."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

from discrip import library
from tests.helpers import FIXTURES, stub_cmdline


def _plan(code, title, minutes, include=True, kind="episode", note="", tid=0):
    return SimpleNamespace(code=code, episode_title=title, include=include, kind=kind, note=note, suggested="",
                           title=SimpleNamespace(id=tid, duration=minutes * 60, source_file=f"0000{tid}.m2ts",
                                                 size_bytes=0, chapters=0, streams=[]))


def _job(jid, label, status, key="", kind="episode"):
    return SimpleNamespace(id=jid, label=label, status=status, title_key=key, kind=kind,
                           expected_duration=0, flag="", created="2026-11-27 10:00:00")


class LibraryScanTests(unittest.TestCase):
    def test_shows_films_and_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            show = root / "Firefly (2002)"
            show.mkdir()
            for name in ("S1.E1-E2 ∙ Serenity.mkv", "S1.E3 ∙ Bushwhacked.mkv", "S1.E5 ∙ Safe.mkv",
                         "S1.E6.incomplete.mkv"):
                (show / name).write_bytes(b"x")
            film = root / "Alien (1979) [tmdbid-348]"
            film.mkdir()
            (film / "Alien (1979).mkv").write_bytes(b"x")
            (root / "Empty").mkdir()
            items = library.scan(root, root)          # same folder twice: listed once
            self.assertEqual([i.name for i in items], ["Alien", "Firefly"])
            alien, ff = items
            self.assertEqual((alien.kind, alien.year, alien.summary()), ("movie", 1979, "Film"))
            self.assertEqual(ff.kind, "tv")
            self.assertEqual(ff.episodes, {1: [1, 2, 3, 5]})
            self.assertEqual(ff.missing(), {1: [4]})
            self.assertEqual(ff.gaps_text(), "E04 missing")
            self.assertEqual(len(ff.files), 3)

    def test_episode_numbers(self):
        self.assertEqual(library.episode_numbers("Show - S01E01-E02 - Pilot.mkv"), (1, [1, 2]))
        self.assertEqual(library.episode_numbers("S2.E10 ∙ X.mkv"), (2, [10]))
        self.assertIsNone(library.episode_numbers("Alien (1979).mkv"))


class ClassicSwitchTests(unittest.TestCase):
    def test_gui_argv(self):
        from discrip.cli import gui_argv
        self.assertEqual(gui_argv(["--classic", "-c", "my.toml"]), ["-c", "my.toml", "gui", "--classic"])
        self.assertEqual(gui_argv([]), ["gui"])

    def test_window_setting(self):
        from discrip.config import parse_config
        base = {"paths": {"rip_dir": "r", "output_dir": "o"},
                "handbrake": {"preset_file": str(FIXTURES / "handbrake" / "my-preset.json"), "preset_name": "My Preset"}}
        cfg, _ = parse_config({**base, "behavior": {"window": "classic"}}, base_dir=Path("."))
        self.assertEqual(cfg.behavior.window, "classic")
        cfg, _ = parse_config(base, base_dir=Path("."))
        self.assertEqual(cfg.behavior.window, "studio")                 # the default from v0.7.0
        cfg, _ = parse_config({**base, "behavior": {"window": "new"}}, base_dir=Path("."))
        self.assertEqual(cfg.behavior.window, "new")


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class NewViewHelperTests(unittest.TestCase):
    def test_steps_never_green_while_working(self):
        from discrip.gui import newview
        disc = {"stage": "encode", "identified": True, "reviewed": True, "jobs": ["a", "b"]}
        jobs = [_job("a", "Show S01E01 A", "done"), _job("b", "Show S01E02 B", "running")]
        steps = newview.disc_steps(disc, jobs)
        self.assertEqual([t for t, _ in steps], ["Scan", "Identify", "Review", "Rip", "Encode 1 of 2", "Done"])
        self.assertEqual(steps[4][1], "now")
        self.assertEqual(steps[5][1], "todo")
        jobs[1].status = "done"
        self.assertEqual(newview.disc_steps(disc, jobs)[-1], ("Done", "done"))
        self.assertEqual(newview.disc_steps({"stage": "failed", "identified": True}, [])[-1][1], "failed")
        self.assertEqual(newview.disc_steps(None, []), [])

    def test_disc_rows(self):
        from discrip.gui import newview
        plans = [_plan("S01E01-E02", "Serenity", 86, tid=1), _plan("S01E03", "The Train Job", 43, tid=2),
                 _plan("S01E04", "Bushwhacked", 43, tid=3), _plan("S01E05", "Shindig", 43, tid=4),
                 _plan("", "", 3, include=False, kind="extra", note="extra: menu loop")]
        jobs = [_job("j1", "Firefly S01E01-E02 Serenity", "done", key="k1"),
                _job("j2", "Firefly S01E03 The Train Job", "running", key="k2")]
        rows = newview.disc_rows(plans, jobs, ripping=True, rip_fraction=0.42, enc_job_id="j2",
                                 enc_fraction=0.5, key=lambda t: f"k{t.id}")
        self.assertEqual([r["ep"] for r in rows], ["1-2", "3", "4", "5", "extra"])
        self.assertEqual([r["status"] for r in rows[:4]],
                         ["In library", "Encoding 50%", "Ripping 42%", "Next to rip"])
        self.assertEqual([r["state"] for r in rows], ["done", "now", "now", "todo", "skip"])
        self.assertEqual(rows[0]["minutes"], 86)

    def test_size_after_encode(self):
        from discrip.gui import newview
        with tempfile.TemporaryDirectory() as tmp:
            done = Path(tmp) / "ep1.mkv"
            done.write_bytes(b"x" * (3 * 1024 ** 2))
            p1, p2 = _plan("S01E01", "One", 43, tid=1), _plan("S01E02", "Two", 43, tid=2)
            p1.title.size_bytes = p2.title.size_bytes = 8 * 1024 ** 3
            j1 = _job("j1", "Show S01E01 One", "done", key="k1")
            j1.dst = str(done)
            j2 = _job("j2", "Show S01E02 Two", "running", key="k2")
            j2.dst = str(Path(tmp) / "ep2.mkv")
            (Path(tmp) / "ep2.incomplete.mkv").write_bytes(b"x" * (1024 ** 2))     # HandBrake's part so far
            j3 = _job("j3", "Show S01E03 Three", "pending", key="k3")
            j3.dst = str(Path(tmp) / "ep3.mkv")
            p3 = _plan("S01E03", "Three", 43, tid=3)
            rows = newview.disc_rows([p1, p2, p3], [j1, j2, j3], ripping=False, key=lambda t: f"k{t.id}")
            self.assertEqual([r["size"] for r in rows], ["8.00 GB", "8.00 GB", ""])   # the disc's size stays
            self.assertEqual([r["encoded"] for r in rows], ["3 MB", "1 MB…", ""])
            self.assertEqual(rows[0]["encoded_tip"], "The file in your library · 0% of the 8.00 GB on the disc")
            self.assertTrue(rows[1]["encoded_tip"].startswith("Written so far"))
            done.unlink()                                  # moved away: nothing to show
            rows = newview.disc_rows([p1], [j1], ripping=False, key=lambda t: f"k{t.id}")
            self.assertEqual(rows[0]["encoded"], "")

    @unittest.skipUnless(HAVE_QT, "PySide6 missing")
    def test_wrong_film_dialog(self):
        from discrip.gui.newview import WrongShowDialog
        QApplication.instance() or QApplication([])
        typed = {"id": None, "name": "Jeff Dunham: Minding the Monsters", "year": 2012, "original": "",
                 "poster_path": "", "overview": "Just as you typed it", "mark": "typed"}
        dlg = WrongShowDialog("Jd Mtm Euro", lambda q: [typed], lambda p: b"", kind="movie")
        self.assertEqual(dlg.windowTitle(), "Wrong film")
        dlg.show_found([typed])
        self.assertIn("as you typed it", dlg.list.item(0).text())
        dlg.list.setCurrentRow(0)
        self.assertEqual(dlg.choice()["name"], "Jeff Dunham: Minding the Monsters")
        dlg.close()

    def test_film_disc_rows(self):
        from discrip.gui import newview
        rows = newview.disc_rows([], [_job("m", "Alien (1979)", "pending", kind="movie")], ripping=False)
        self.assertEqual((rows[0]["title"], rows[0]["state"]), ("Alien (1979)", "todo"))

    def test_disc_progress(self):
        from discrip.gui import newview
        rows = [{"state": "done", "status": "In library"},
                {"state": "now", "status": "Encoding 40%"},
                {"state": "now", "status": "Ripping 50%"},
                {"state": "todo", "status": "Ripped · waiting to encode"},
                {"state": "todo", "status": "Waiting"},
                {"state": "skip", "status": "skipped: too short"}]             # left out of the sum
        done = newview.disc_progress(rows, rip_fraction=0.5, enc_fraction=0.4)
        self.assertAlmostEqual(done, (1 + 0.7 + 0.25 + 0.5 + 0) / 5)
        self.assertIsNone(newview.disc_progress([]))
        self.assertEqual(newview.disc_progress([{"state": "done", "status": "In library"}]), 1.0)

    def test_ring_disc(self):
        from discrip.gui import newview
        self.app = QApplication.instance() or QApplication([])
        ring = newview.RingDisc(132)
        self.assertIsNone(ring.progress)
        ring.grab()                                                     # no disc yet: no ring
        for state, value in (("spinning", 0.2), ("still", 0.99), ("empty", 1.0)):
            ring.set_state(state)
            ring.set_progress(value)
            self.assertEqual(ring.progress, value)
            ring.grab()                                                 # paints: arc, spark, disc
        self.assertIn("100% of the disc done", ring.toolTip())
        ring.set_progress(1.7)
        self.assertEqual(ring.progress, 1.0)                            # never more than all of it
        before = ring._pulse
        ring._tick()
        self.assertNotEqual(ring._pulse, before)                       # the spark pulses as it turns

    def test_cpu_meter(self):
        from discrip.gui import newview
        meter = newview.CpuMeter()
        with mock.patch.object(newview.CpuMeter, "_times", side_effect=[(100, 1000), (400, 2000)]):
            meter._last = meter._times()
            self.assertAlmostEqual(meter.sample(), 30.0)                  # 300 busy of 1000
        with mock.patch.object(newview.CpuMeter, "_times", return_value=None):
            self.assertIsNone(meter.sample())                           # can't be read: no chip

    def test_sizes_and_drive_names_like_explorer(self):
        from discrip.gui import newview
        tb, gb = 1024 ** 4, 1024 ** 3
        self.assertEqual(newview.fmt_bytes(19.04 * tb), "19.0 TB")       # 1 TB = 1024 GB, as in Explorer
        self.assertEqual(newview.fmt_bytes(52.39 * tb), "52.3 TB")       # cut off, not rounded up
        self.assertEqual(newview.fmt_bytes(2.539 * tb), "2.53 TB")
        self.assertEqual(newview.fmt_bytes(512 * gb), "512 GB")
        self.assertEqual(newview.drive_title("Z:\\", "M1", r"\\Mikkel-NAS\M1"), r"M1 (\\Mikkel-NAS) (Z:)")
        self.assertEqual(newview.drive_title("W:\\", "Work"), "Work (W:)")
        self.assertEqual(newview.drive_title("C:\\", ""), "Local Disk (C:)")

    def test_drive_space_one_row_per_drive(self):
        from discrip.gui import newview
        with tempfile.TemporaryDirectory() as tmp:
            usage = SimpleNamespace(total=100, used=60, free=40)
            with mock.patch("shutil.disk_usage", return_value=usage),                     mock.patch.object(newview, "volume_info", return_value=("Media", "")):
                found = newview.drive_space([("Rips", Path(tmp) / "rips"), ("Movies", Path(tmp) / "m"),
                                             ("TV", None)])
        self.assertEqual(len(found), 1)                                  # same drive: one row
        self.assertEqual([n for n, _ in found[0]["uses"]], ["Rips", "Movies"])
        self.assertEqual((found[0]["total"], found[0]["free"]), (100, 40))
        with mock.patch("shutil.disk_usage", side_effect=OSError("asleep")):
            gone = newview.drive_space([("TV", "Q:/TV")])
        self.assertIsNone(gone[0]["total"])                              # not reachable: said so

    def test_drive_row_and_tonight_paint(self):
        from discrip.gui import newview
        self.app = QApplication.instance() or QApplication([])
        row = newview.DriveRow()
        row.show_drive({"root": "C:\\", "title": "Work (C:)", "uses": [("Rips", "C:/r")], "total": 100 * 1024 ** 4,
                        "free": 5 * 1024 ** 4})
        self.assertEqual(row.free.text(), "5.00 TB free of 100 TB")
        self.assertIn(newview.BAD_C, row.bar.styleSheet())               # over 90% full: red
        row.show_drive({"root": "Q:\\", "title": "Q", "uses": [], "total": None, "free": None})
        self.assertEqual(row.free.text(), "can't be reached")
        lanes = newview.TonightLanes()
        lanes.resize(260, 70)
        lanes.set_times(1000, 2000, 2600, 1500, 5000)
        lanes.grab()
        lanes.set_times(1000, 2000, None, None, 2000)                    # nothing known yet: still paints
        lanes.grab()

    def test_box_squares_wrap(self):
        from discrip.gui import newview
        self.app = QApplication.instance() or QApplication([])
        sq = newview.BoxSquares()
        sq.columns = 14
        sq.set_squares([(n, "todo") for n in range(1, 23)])             # 22 episodes: two rows
        self.assertEqual(sq.height(), 32)
        self.assertEqual(sq.minimumWidth(), 14 * 16)
        sq.grab()

    def test_box_squares(self):
        from discrip.gui import newview
        session = SimpleNamespace(show="Firefly", season=1, discs={"d1": {"episodes": [1, 2, 3, 4], "disc": 1}},
                                  episode_titles={n: "" for n in range(1, 15)}, next_episode=5, box_discs=4)
        jobs = [_job("a", "Firefly S01E03 X", "done"), _job("b", "Firefly S01E04 Y", "running")]
        squares, nxt = newview.box_states(session, jobs)
        self.assertEqual(len(squares), 14)
        self.assertEqual([s for _, s in squares[:6]], ["done", "done", "done", "now", "todo", "todo"])
        self.assertEqual(nxt, "next: disc 2 of 4")
        self.assertEqual(newview.box_states(None, []), ([], ""))
        # with the library: a square is done only when its file is there (old queue numbers don't count)
        squares, _ = newview.box_states(session, jobs, library={1, 2, 5})
        self.assertEqual([s for _, s in squares[:6]], ["done", "done", "todo", "now", "done", "todo"])

    def test_episode_0_is_not_an_extra_square(self):
        """Heroes season 1: IMDb lists an unaired pilot as episode 0 next to episodes 1-23."""
        from discrip import series
        from discrip.gui import newview
        titles = {"0": "Unaired Premiere Episode", **{str(n): f"Chapter {n}" for n in range(1, 24)}}
        session = SimpleNamespace(show="Heroes", season=1, discs={}, episode_titles=titles, next_episode=1,
                                  box_discs=0, episode_runtimes=[43] * 23)
        self.assertEqual(len(newview.box_states(session, [])[0]), 23)
        self.assertEqual(series.season_length(session), 23)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"DISCRIP_HOME": str(self.dir / "home"),
                                           "FAKE_MAKEMKV_SETTINGS": str(self.dir / "mk.conf")})
        env.start()
        self.addCleanup(env.stop)
        for p in (mock.patch("discrip.discid.find_mount_point", return_value=None),
                  mock.patch("discrip.series.tmdb_poster", return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        (self.dir / "movies" / "Alien (1979)").mkdir(parents=True)
        (self.dir / "movies" / "Alien (1979)" / "Alien (1979).mkv").write_bytes(b"x")
        cfg_path = self.dir / "config.toml"
        cfg_path.write_text(f"""
[paths]
rip_dir = "rips"
output_dir = '{self.dir / "movies"}'
series_dir = '{self.dir / "tv"}'
makemkvcon = '{stub_cmdline("fake_makemkvcon.py")}'
handbrake = '{stub_cmdline("fake_handbrake.py")}'
mkvmerge = '{stub_cmdline("fake_mkvmerge.py")}'
[makemkv]
settings_file = '{self.dir / "mk.conf"}'
[handbrake]
preset_file = '{FIXTURES / "handbrake" / "my-preset.json"}'
preset_name = "My Preset"
[thediscdb]
enabled = false
[behavior]
check_playback = false
eject_when_done = false
""")
        from discrip.config import load_config
        self.cfg, _ = load_config(cfg_path)

    def _open(self, **kw):
        from discrip.gui.mainwindow import MainWindow
        win = MainWindow(self.cfg, **kw)
        win.show()

        def close():
            with mock.patch("PySide6.QtWidgets.QApplication.quit"):
                win.shutdown()
            win.deleteLater()
            self.app.processEvents()
        self.addCleanup(close)
        return win

    def _tabs(self, win):
        return [win.tabs.tabText(i) for i in range(win.tabs.count())]

    def test_new_window(self):
        self.cfg.behavior.window = "new"                               # the v0.6 window
        win = self._open()
        self.assertFalse(win.classic)
        self.assertFalse(win.studio)
        tabs = self._tabs(win)
        self.assertEqual(tabs[0], "This disc")
        self.assertEqual(tabs[-2:], ["Library", "Log"])
        self.assertIs(win.shutdown_box.parentWidget(), win.tabs.widget(0).widget())   # moved to This disc
        self.assertTrue(hasattr(win, "rip_title") and hasattr(win, "enc_title"))
        # a disc that is ripping: rows, steps, blue (never green) bar
        win._disc = {"label": "FIREFLY_D1", "stage": "rip", "identified": True, "reviewed": True, "jobs": [],
                     "since": "2026-11-27 09:00:00"}
        win._disc_plans = [_plan("S01E01-E02", "Serenity", 86, tid=1), _plan("S01E03", "The Train Job", 43, tid=2)]
        win._refresh_new([])
        self.assertEqual(win.disc_tree.topLevelItemCount(), 2)
        self.assertEqual(win.disc_tree.topLevelItem(0).text(2), "S01E01-E02 Serenity")
        self.assertEqual(win.disc_tree.topLevelItem(0).text(1), "t01")
        self.assertIn("Rip", win.steps.text())
        self.assertNotIn("#2e9d42", win.rip_bar.styleSheet())

    def test_studio_window(self):
        from discrip.gui.newview import RingDisc
        win = self._open()                                              # studio is the default
        self.assertTrue(win.studio)
        self.assertIsInstance(win.disc_spin, RingDisc)
        self.assertIs(win.rip_btn.parentWidget(), win.watch_btn.parentWidget())   # all in the top bar
        self.assertIs(win.rip_btn.parentWidget(), win.rip_later_btn.parentWidget())
        self.assertEqual(win.rip_btn.objectName(), "primary")
        menus = [b.text() for b in win.studio_menu_buttons]                # the menus are in the top bar
        self.assertEqual(menus, ["&File", "&Disc", "&Queue", "&Settings", "&Help"])
        self.assertFalse(win.menuBar().isVisible())
        file_menu = win.studio_menu_buttons[0].menu()
        self.assertIn(win.about_act, file_menu.actions())                # About DiscRip is under File
        win.refresh_queue()
        self.assertIn("Idle", win.studio_status.text())
        self.assertEqual(self._tabs(win)[0], "This disc")
        self.assertIsNot(win.shutdown_box.parentWidget(), win.tabs.widget(0))     # in the right pane
        self.assertFalse(win.trouble_row.isVisible())                   # Skip/Stop only on a red bar
        win._disc = {"label": "FIREFLY_D2", "name": "Firefly", "stage": "rip", "identified": True,
                     "reviewed": True, "jobs": [], "since": "2026-11-27 09:00:00"}
        win._disc_plans = [_plan("S01E05", "Safe", 44, tid=1), _plan("S01E06", "Our Mrs. Reynolds", 43, tid=2)]
        win._rip_fraction = 0.5
        win.rip_thread = SimpleNamespace(is_alive=lambda: False)        # the disc is being ripped
        self.addCleanup(setattr, win, "rip_thread", None)
        win._refresh_new([])
        self.assertEqual(win.disc_name.text(), "Firefly")               # the name beside the disc
        self.assertAlmostEqual(win.disc_spin.progress, 0.125)           # half of the first rip of two
        self.assertEqual(win.disc_pct.text(), "12% of the disc done")
        jobs = [_job("a", "Firefly S01E04 Shindig", "done"), _job("b", "Firefly S01E03 Bushwhacked", "pending")]
        for j in jobs:
            j.dst = str(self.dir / "tv" / "Firefly (2002)" / f"{j.label}.mkv")
            j.finished = "2026-11-27 10:30:00" if j.status == "done" else ""
        win._refresh_studio(jobs)
        self.assertIn("Bushwhacked", win.studio_queue.text())
        self.assertIn("Shindig", win.studio_recent.text())
        self.assertIn("Firefly S01E03 Bushwhacked.mkv", win.studio_files.text())   # the disc's files
        self.assertTrue(win.studio_preset_chip.toolTip().startswith("My Preset\n"))   # read from the preset itself
        grid = win.studio_preset_grid
        cells = [grid.itemAt(i).widget().text() for i in range(grid.count())]
        self.assertEqual(cells[:2], ["Video", "H.265 · quality 20 · 10-bit"])
        self.assertIn("Container", cells)
        self.assertTrue(win.tonight_card.isVisibleTo(win))               # a disc is ripping: Tonight shows
        self.assertIsNotNone(win.tonight.times)
        win._disc = None
        win._refresh_new([])
        self.assertIsNone(win.disc_spin.progress)                       # no disc: no ring
        win.grab()

    def test_bigger_text_and_wider_columns_snap_back_on_another_tab(self):
        from PySide6.QtWidgets import QHeaderView
        win = self._open()
        r = win.resizer
        win.tabs.setCurrentWidget(win.log_view)
        page = win.log_view
        normal = page.font().pointSizeF()
        from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtWidgets import QApplication
        for _ in range(2):                                      # Ctrl + scroll up twice: 120 %
            QApplication.sendEvent(page.viewport(), QWheelEvent(
                QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120), Qt.NoButton, Qt.ControlModifier,
                Qt.NoScrollPhase, False))
        self.assertAlmostEqual(page.font().pointSizeF(), normal * 1.2, places=1)
        h = win.queue_table.horizontalHeader()
        QApplication.sendEvent(h, QEvent(QEvent.Enter))         # the mouse is over the column headers
        rec = r._header(h)
        self.assertEqual(h.sectionResizeMode(0), QHeaderView.Interactive)
        rec.pressed = True
        h.resizeSection(1, 400)                                 # dragged wider
        rec.pressed = False
        self.assertTrue(rec.changed)
        win.tabs.setCurrentIndex(0)                             # another tab: back to normal
        self.assertAlmostEqual(page.font().pointSizeF(), normal, places=1)
        self.assertEqual(h.sectionResizeMode(1), QHeaderView.ResizeToContents)
        if win.studio:
            sizes = win.studio_splitter.sizes()
            win.studio_splitter.setSizes([sizes[0] + 100, sizes[1] - 100, sizes[2]])
            win.tabs.setCurrentWidget(win.log_view)
            self.assertEqual(win.studio_splitter.sizes(), sizes)

    def test_kept_sizes_stay_and_come_back_after_a_restart(self):
        self.cfg.behavior.keep_sizes = True
        win = self._open()
        win.tabs.setCurrentWidget(win.log_view)
        normal = win.log_view.font().pointSizeF()
        win.resizer.step(None, 1)
        win.tabs.setCurrentIndex(0)                             # kept: stays bigger
        self.assertAlmostEqual(win.log_view.font().pointSizeF(), normal * 1.1, places=1)
        win.resizer.save()
        self.assertTrue((self.cfg.state_dir / "layout.json").exists())
        again = self._open()
        again.resizer.restore()
        self.assertAlmostEqual(again.log_view.font().pointSizeF(), normal * 1.1, places=1)
        self.cfg.behavior.keep_sizes = False                    # Settings: switched off
        again.resizer.keep_changed()
        self.assertFalse((self.cfg.state_dir / "layout.json").exists())
        self.assertAlmostEqual(again.log_view.font().pointSizeF(), normal, places=1)

    def test_encode_queue_shows_length_and_sizes(self):
        from discrip.jobqueue import DONE, Job
        win = self._open()
        raw = self.dir / "rips" / "title.mkv"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_bytes(b"x" * 4 * 1024 ** 2)
        dst = self.dir / "movies" / "Flagermusen (1966)" / "Flagermusen (1966).mkv"
        dst.parent.mkdir(parents=True)
        dst.write_bytes(b"x" * 1024 ** 2)
        job = win.queue.add(Job(str(raw), str(dst), "", "My Preset", expected_duration=5520,
                                label="Flagermusen (1966)"))
        self.assertEqual(job.raw_size, 4 * 1024 ** 2)            # kept for when the raw file is deleted
        raw.unlink()
        job.status = DONE
        win.refresh_queue()
        cols = win.QUEUE_COLUMNS
        r = win.queue_table.rowCount() - 1
        cell = {c: win.queue_table.item(r, i).text() for i, c in enumerate(cols)}
        self.assertEqual(cell["Length"], "1:32:00")
        self.assertEqual(cell["Size"], "4 MB")
        self.assertEqual(cell["Encoded"], "1 MB")
        self.assertIn("25% of the 4 MB rip", win.queue_table.item(r, cols.index("Encoded")).toolTip())

    def test_encode_settings_follow_the_disc_in_the_drive(self):
        """A DVD in the drive: the Encode settings card shows the DVD preset, not the Blu-ray one."""
        hb = self.cfg.handbrake
        hb.dvd_preset_file, hb.dvd_preset_name = hb.preset_file, "Bad Preset"
        win = self._open()
        if not win.studio:
            self.skipTest("the studio window is off")
        win._disc = {"label": "STORMVARSEL_SCN", "stage": "rip", "jobs": []}
        win._on_details({"format": "DVD · PAL 576", "disc_kind": "dvd"})
        self.assertTrue(win.studio_preset_chip.toolTip().startswith("Bad Preset\n"))
        self.assertIn("for this DVD", win.studio_preset.text())
        self.assertIn("Blu-ray: My Preset", win.studio_preset.text())
        win._on_details({"format": "Blu-ray · 1080p", "disc_kind": "bluray"})
        self.assertTrue(win.studio_preset_chip.toolTip().startswith("My Preset\n"))
        self.assertIn("DVDs: Bad Preset", win.studio_preset.text())

    def test_this_disc_titles_and_tracks(self):
        from tests.helpers import make_title
        from discrip.robot import AP_CHANNEL_LAYOUT, AP_NAME
        from PySide6.QtCore import Qt
        win = self._open()
        safe = make_title(1, 2638, chapters=8, audio=("eng", "dan", "eng"), subs=("dan", "eng"),
                          size=2_083_000_000)
        for s, layout in zip([s for s in safe.streams if s.type == "audio"], ("5.1", "stereo", "stereo")):
            s.attrs[AP_CHANNEL_LAYOUT] = layout
        safe.streams[3].attrs[AP_NAME] = "Commentary"
        angle = make_title(5, 2645, chapters=8)
        clip = make_title(9, 40, chapters=1)
        win.cfg.languages.audio = ["dan", "eng"]
        win._disc = {"label": "FIREFLY_D2", "name": "Firefly", "stage": "rip", "identified": True,
                     "reviewed": True, "jobs": [], "since": "2026-11-27 09:00:00"}
        win._disc_details = {"titles": [safe, angle, clip], "language_code": "eng", "langs": win.cfg.languages}
        win._disc_plans = [SimpleNamespace(code="S01E05", episode_title="Safe", include=True, kind="episode",
                                           note="", suggested="", title=safe),
                           SimpleNamespace(code="extra", episode_title="", include=False, kind="extra",
                                           note="skipped: duplicate of 1", suggested="", title=angle)]
        win._refresh_new([])
        tree = win.disc_tree
        self.assertEqual(tree.topLevelItemCount(), 2)
        row = [tree.topLevelItem(0).text(c) for c in range(9)]
        self.assertEqual(row[1:7], ["t01", "S01E05 Safe", "43:58", "1.94 GB", "", "8"])   # Encoded: not yet
        self.assertTrue(row[7].startswith("EN 5.1 · DA 2.0"))
        self.assertEqual(tree.topLevelItem(0).checkState(0), Qt.Checked)
        self.assertEqual(tree.topLevelItem(1).text(2), "Same as t01")
        self.assertEqual(tree.topLevelItem(1).text(8), "left out")
        self.assertIn("1 of 3 picked", win.disc_head.text())
        self.assertEqual(win.disc_show_all.text(), "Show all 3")
        win.disc_show_all.setChecked(True)                               # the short clip too
        self.assertEqual(tree.topLevelItemCount(), 3)
        self.assertEqual(tree.topLevelItem(2).text(2), "Short clip")
        self.assertEqual(win.audio_card.texts[0], "English · Dolby Digital 5.1")
        self.assertIn("English · Commentary 2.0", win.audio_card.texts)
        self.assertEqual(win.subs_card.texts, ["Danish", "English"])
        self.assertTrue(win.track_cards.isVisibleTo(win))
        win.grab()
        # a long reason stays short in the table (all of it in the tooltip); many languages: one line
        win._disc_plans[1].note = "possible episode: 42 min; the season has 10 episodes on TMDB and ..."
        many = make_title(2, 2600, audio=("eng",), subs=("eng", "ita", "spa", "fre", "ger", "pol"))
        win._disc_plans[0].title = many
        win._refresh_new([])
        self.assertEqual(tree.topLevelItem(1).text(2), "Possible episode: 42 min")
        self.assertIn("the season has 10", tree.topLevelItem(1).toolTip(2))
        self.assertEqual(win.subs_card.texts[-1], "5 more not kept: Italian, Spanish, French, German, pol")

    def test_log_tail_shows_the_last_three_lines(self):
        import logging
        win = self._open()
        for i in range(5):
            win.append_log(f"line {i}", logging.INFO)
        win.append_log("disc can't be read", logging.ERROR)
        text = win.log_tail.text()
        self.assertNotIn("line 2", text)
        self.assertIn("line 3", text)
        self.assertIn("ERROR: disc can", text)
        win.append_log("12:58:25 Ripping title 0", logging.INFO)          # the log's own time: not twice
        self.assertEqual(win.log_tail.text().count("12:58:25"), 1)

    def test_long_text_doesnt_make_the_window_grow(self):
        """Kyle XY: after an encode the window got wider than the screen (a long log line, a file path)."""
        import logging
        from PySide6.QtWidgets import QApplication
        win = self._open()
        win.resize(1200, 800)
        win.show()
        QApplication.processEvents()
        long = "Encoding title - title 3.mkv -> " + "Z:\\TV\\Kyle XY\\S2.E8 - What's the Frequency, Kyle " * 6
        for _ in range(3):
            win.append_log(long, logging.INFO)
        win.studio_files.setText(long)
        win.studio_status.setText(long)
        for _ in range(3):
            QApplication.processEvents()
        self.assertEqual(win.width(), 1200)
        win.hide()

    def test_drive_cards(self):
        win = self._open()
        win.drives = [SimpleNamespace(index=0, drive_name="BD-RE HL-DT-ST BD-RE WH16NS60", disc_name="FIREFLYUS_D2",
                                      device="E:", has_disc=True, source="disc:0"),
                      SimpleNamespace(index=1, drive_name="DVD-RW TSSTcorp", disc_name="", device="F:",
                                      has_disc=False, source="disc:1")]
        win._show_studio_drives()
        cards = win._drive_cards
        self.assertEqual(cards[0].name.text(), "E: BD-RE drive")
        self.assertEqual(cards[0].sub.text(), "FIREFLYUS_D2")
        self.assertEqual((cards[1].name.text(), cards[1].state.text()), ("F: DVD-RW drive", "No disc"))
        self.assertEqual(cards[1].disc.state, "empty")

    def test_library_tab(self):
        win = self._open()
        tab = win.library_tab
        tab.set_items(library.scan(self.cfg.paths.output_dir))
        self.assertEqual(tab.grid.count(), 1)
        tab.grid.setCurrentRow(0)
        self.assertIn("Alien", tab.detail.text())
        seen = []
        tab.actions["play"] = seen.append
        tab._do("play")
        self.assertEqual(seen[0].name, "Alien (1979).mkv")
        tab.filter.setCurrentText("Something missing")
        self.assertEqual(tab.grid.count(), 0)

    def test_classic_backup(self):
        win = self._open(classic=True)
        self.assertTrue(win.classic)
        tabs = self._tabs(win)
        self.assertNotIn("This disc", tabs)
        self.assertNotIn("Library", tabs)
        self.assertFalse(hasattr(win, "disc_tree"))
        self.assertFalse(hasattr(win, "rip_title"))
        win._refresh_new([])                     # does nothing, doesn't fail
        win._refresh_disc_tab([])

    def test_wrong_poster_button(self):
        from discrip import pipeline
        win = self._open()
        self.assertFalse(win.wrong_btn.isVisibleTo(win))
        win._on_identified("Alien", 1979, "movie")
        self.assertTrue(win.wrong_btn.isVisibleTo(win))            # films too: Wrong film
        win._on_identified("Firefly", 2025, "tv")
        self.assertTrue(win.wrong_btn.isVisibleTo(win))
        pick = {"id": 1437, "name": "Firefly", "year": 2002}
        # while a disc rips: handed to the rip
        win.rip_thread, win._show_choice = object(), pipeline.ShowChoice()
        with mock.patch.object(win, "_switch_show_now") as now:
            win.use_show(pick)
            now.assert_not_called()
        self.assertEqual(win._show_choice.take(), pick)
        # after the rip: done at once (in the background)
        win.rip_thread, win._show_choice = None, None
        with mock.patch.object(win, "_switch_show_now") as now:
            win.use_show(pick)
            now.assert_called_once_with(pick)
        # the poster itself opens the list
        with mock.patch.object(win, "wrong_show") as opened:
            win.rip_poster.mousePressEvent(None)
            opened.assert_called_once()

    def test_list_never_picks_by_itself(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from discrip.gui.newview import WrongShowDialog
        found = [{"id": 1437, "name": "Firefly", "year": 2002, "original": "", "poster_path": "", "overview": "",
                  "mark": "now"},
                 {"id": 3, "name": "Grace Under Fire", "year": 1993, "original": "", "poster_path": "", "overview": ""}]
        searched = []
        dlg = WrongShowDialog("Firefly (2002)", lambda q: searched.append(q) or found, lambda p: b"")
        dlg.show_found(found)
        self.assertEqual(dlg.list.currentRow(), -1)                    # nothing picked yet
        self.assertIsNone(dlg.choice())
        self.assertIn("DiscRip's guess now", dlg.list.item(0).text())
        dlg.search.setFocus()
        dlg.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier))
        self.assertEqual(dlg.result(), 0)                              # Enter searched, didn't accept
        dlg.show_found(None)
        self.assertIn("didn't answer", dlg.status.text())

    def test_every_row_gets_a_poster_or_a_plain_card(self):
        import time
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QPixmap
        from PySide6.QtWidgets import QApplication
        from discrip.gui.newview import WrongShowDialog
        img = QPixmap(10, 15)
        img.fill()
        raw = QByteArray()
        buf = QBuffer(raw)
        buf.open(QIODevice.WriteOnly)
        img.save(buf, "PNG")
        png = bytes(raw)

        def image(path):
            if path == "/slow.jpg":
                time.sleep(1.5)
            return b"" if path == "/broken.jpg" else png
        found = [{"id": 1, "name": "Firefly", "year": 2002, "poster_path": "/ff.jpg", "mark": "now"},
                 {"id": 2, "name": "Slow", "year": 2001, "poster_path": "/slow.jpg"},
                 {"id": 3, "name": "No poster", "year": 2000, "poster_path": ""},
                 {"id": 4, "name": "Broken", "year": 1999, "poster_path": "/broken.jpg"}]
        dlg = WrongShowDialog("Firefly (2002)", lambda q: found, image)
        dlg.show_found(found)
        self.assertFalse(dlg.list.item(2).icon().isNull())             # no poster on TMDB: a plain card at once
        end = time.time() + 1.0
        while time.time() < end and dlg.list.item(0).icon().isNull():
            QApplication.processEvents()
            time.sleep(0.02)
        self.assertFalse(dlg.list.item(0).icon().isNull())             # here before the slow one is done
        self.assertTrue(dlg.list.item(1).icon().isNull())
        end = time.time() + 4
        while time.time() < end and dlg.list.item(1).icon().isNull():
            QApplication.processEvents()
            time.sleep(0.02)
        self.assertFalse(dlg.list.item(1).icon().isNull())
        self.assertFalse(dlg.list.item(3).icon().isNull())             # failed download: plain card

    def test_only_newer_namesakes_says_so(self):
        from discrip.gui.newview import WrongShowDialog
        found = [{"id": 1, "name": "Firefly", "year": 2002, "poster_path": "", "mark": "now"},
                 {"id": 2, "name": "Firefly Lane", "year": 2021, "poster_path": "", "mark": "newer"}]
        dlg = WrongShowDialog("Firefly (2002)", lambda q: found, lambda p: b"")
        dlg.show_found(found)
        self.assertIn("No other show of that name is as old as your disc (1 newer", dlg.status.text())
        self.assertIn("IMDb number", dlg.status.text())

    def test_poster_size(self):
        from PySide6.QtGui import QPixmap
        win = self._open()
        self.assertEqual(win.rip_poster.size().toTuple(), (150, 225))       # the default
        img = QPixmap(300, 450)
        img.fill()
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        raw = QByteArray()
        buf = QBuffer(raw)
        buf.open(QIODevice.WriteOnly)
        img.save(buf, "PNG")
        win._show_poster(bytes(raw.data()))
        win.set_poster_size(260)                                            # Settings saved
        self.assertEqual(win.rip_poster.size().toTuple(), (260, 390))
        self.assertEqual(win.enc_poster.size().toTuple(), (260, 390))
        self.assertEqual(win.rip_poster.pixmap().width(), 260)              # the poster shown is redrawn
        self.assertGreaterEqual(win.rip_box.minimumHeight(), 390)           # its box makes room
        win.set_poster_size(5000)
        self.assertEqual(win.rip_poster.width(), 400)                       # kept within 80-400
        win.set_poster_size(150)

    def test_red_rip_bar_offers_skip_and_stop(self):
        from discrip import proc
        from discrip.gui import mainwindow
        from discrip.makemkv import PAUSE_TEXT
        win = self._open()
        win.rip_thread = SimpleNamespace(is_alive=lambda: False)
        win.on_rip_progress(0.4, "Saving to MKV file")
        self.assertFalse(win.trouble_row.isVisibleTo(win))
        win.on_rip_progress(0.4, f"{PAUSE_TEXT}: paused 20 s; the drive is still trying")
        self.assertFalse(win.trouble_row.isVisibleTo(win))                 # a short pause: nothing yet
        win._reread_since -= mainwindow.REREAD_RED_SECONDS + 1
        win.on_rip_progress(0.4, f"{PAUSE_TEXT}: paused 1 min; the drive is still trying")
        self.assertTrue(win.trouble_row.isVisibleTo(win))                  # a minute on one spot: red
        self.assertIn("re-reading a bad spot", win.rip_bar.toolTip())
        self.assertNotIn("d23f3f", win.enc_bar.styleSheet())              # encoding is fine: not red
        self.assertIn("d23f3f", win.rip_bar.styleSheet())
        self.assertEqual(win.skip_btn.text(), "Skip for now")
        with mock.patch.object(proc, "terminate_matching") as killed:
            win.skip_btn.click()
        self.assertIn(mock.call("makemkvcon"), killed.call_args_list)
        self.assertTrue(win._skip_title.pressed())                         # the rip leaves this title out
        self.assertFalse(win.trouble_row.isVisibleTo(win))
        win.on_rip_progress(0.0, "Saving to MKV file")                     # the next title goes fine
        self.assertFalse(win.trouble_row.isVisibleTo(win))
        win._skip_title.take()
        win._reread_since = time.monotonic() - mainwindow.REREAD_RED_SECONDS - 1
        win.on_rip_progress(0.5, f"{PAUSE_TEXT}: paused 1 min")
        with mock.patch.object(win, "cancel") as cancelled:
            win.stop_rip_btn.click()
        cancelled.assert_called_once()
        win.rip_thread = None

    def test_disc_spins_while_it_is_read(self):
        from discrip import proc
        win = self._open()
        spin = win.disc_spin
        win.drives = []
        win._update_disc_spin()
        self.assertEqual(spin.state, "empty")                                   # no disc: an outline
        win.drives = [SimpleNamespace(source=win.source, has_disc=True, disc_name="FIREFLY", drive_name="BD",
                                      device="E:")]
        win._update_disc_spin()
        self.assertEqual(spin.state, "still")                                   # a disc in, not read
        win.rip_thread = SimpleNamespace(is_alive=lambda: False)
        win._update_disc_spin()
        self.assertEqual(spin.state, "spinning")
        self.assertTrue(spin._timer.isActive())                                # live: it turns by itself
        before = spin.angle
        spin._tick()
        self.assertNotEqual(spin.angle, before)
        with mock.patch.object(proc, "user_paused", return_value=True):
            win._update_disc_spin()
        self.assertEqual(spin.state, "still")                                   # paused: it stops
        self.assertFalse(spin._timer.isActive())
        win.rip_thread = None
        spin.grab()                                                             # it paints in every state
        spin.set_state("spinning")
        spin.grab()
        spin.set_state("empty")
        spin.grab()

    def test_asks_before_renaming_library_files(self):
        from PySide6.QtWidgets import QMessageBox
        from discrip import pipeline, series
        win = self._open()
        win.rip_thread, win._show_choice = None, None
        pick = {"id": 1437, "name": "Firefly", "year": 2002}
        store = SimpleNamespace(active=lambda: series.Session("Firefly Wedding", 1))
        preview = {"done": 3, "encoding": 0, "waiting": 1, "folder": r"Z:\TV\Firefly Wedding"}
        with mock.patch.object(win, "_store", return_value=store),                 mock.patch.object(pipeline, "show_change_preview", return_value=preview),                 mock.patch.object(win, "_switch_show_now") as now:
            with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No) as asked:
                win.use_show(pick)
            now.assert_not_called()                                        # No: nothing renamed
            self.assertIn(r"renames 3 file(s) in Z:\TV\Firefly Wedding to Firefly (2002)", asked.call_args.args[2])
            self.assertIn("Undo last show change", asked.call_args.args[2])
            with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                win.use_show(pick)
            now.assert_called_once_with(pick)
            preview["done"] = 0                                            # nothing in the library yet: no question
            with mock.patch.object(QMessageBox, "question") as asked:
                win.use_show(pick)
            asked.assert_not_called()

    def test_undo_menu(self):
        from PySide6.QtWidgets import QMessageBox
        from discrip import pipeline
        win = self._open()
        win.rip_thread = None
        self.assertIn("Undo last show change", win.undo_show_act.text().replace("&", ""))
        data = {"from": "Firefly Wedding", "to": "Firefly", "season": 1, "when": "2026-11-27 16:00", "jobs": [{}]}
        with mock.patch.object(pipeline, "last_show_change", return_value=("x", data)),                 mock.patch.object(pipeline, "undo_show_change", return_value=["back"]) as undo:
            with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No):
                win.undo_show_change()
            undo.assert_not_called()
            with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as asked:
                win.undo_show_change()
            undo.assert_called_once()
            self.assertIn("back to Firefly Wedding", asked.call_args.args[2])

    def test_becomes_line_stays_while_ripping(self):
        from discrip import pipeline
        win = self._open()
        win.rip_thread, win._show_choice = object(), pipeline.ShowChoice()
        win._disc = {"stage": "rip", "jobs": [], "name": "Firefly Wedding", "note": "disc 1"}
        with mock.patch.object(win, "_ok_to_rename", return_value=True):
            win.use_show({"id": 1437, "name": "Firefly", "year": 2002})
        win._refresh_new()                                                 # the window refreshes often
        self.assertIn("Becomes Firefly (2002) after this title", win.rip_sub.text())
        self.assertIn("disc 1", win.rip_sub.text())
        win._on_identified("Firefly", 2002, "tv", "disc 1")               # the rip took the pick
        win._refresh_new()
        self.assertNotIn("Becomes", win.rip_sub.text())
        win.rip_thread = None

    def test_picking_the_guess_takes_back_a_waiting_pick(self):
        from discrip import pipeline
        win = self._open()
        win.rip_thread, win._show_choice = object(), pipeline.ShowChoice()
        win.use_show({"id": 3, "name": "Grace Under Fire", "year": 1993})
        win.use_show({"id": 1437, "name": "Firefly", "year": 2002, "mark": "now"})
        self.assertIsNone(win._show_choice.take())
        # a pick still waiting when the rip stops is not used
        win._show_choice.set({"id": 3, "name": "Grace Under Fire", "year": 1993})
        win.rip_thread = None
        with mock.patch.object(win, "_switch_show_now") as now, mock.patch.object(win, "_finish_rip"):
            win.on_rip_finished(None, RuntimeError("cancelled"))
            now.assert_not_called()

    def test_ticking_a_possible_episode(self):
        from PySide6.QtCore import Qt
        from discrip import series
        from discrip.gui.dialogs import EpisodeReviewDialog
        plans = [series.EpisodePlan(SimpleNamespace(id=i, duration=m * 60, source_file=f"{i}.m2ts"), True, 1, i + 1)
                 for i, m in enumerate((44, 43, 24, 44))]
        series.drop_non_episodes(plans, [44, 43, 44, 42])
        series.renumber(plans, 5)
        self.assertEqual([p.episode for p in plans], [5, 6, None, 7])
        dlg = EpisodeReviewDialog(plans, "Firefly", self.cfg.series.naming, 5, None)
        row = dlg.tree.topLevelItem(2)
        self.assertEqual(row.checkState(dlg.COL_RIP), Qt.Unchecked)
        row.setCheckState(dlg.COL_RIP, Qt.Checked)
        for _ in range(3):
            self.app.processEvents()
        self.assertEqual([(p.kind, p.episode) for p in dlg.plans],
                         [("episode", 5), ("episode", 6), ("episode", 7), ("episode", 8)])
        dlg.deleteLater()

    def test_window_takes_the_poster_colour(self):
        from PySide6.QtGui import QPalette
        from discrip.gui import newview
        win = self._open()
        plain = win.palette().color(QPalette.Window)
        red = self._image(0xC02020)
        self.assertGreater(newview.poster_colour(red).red(), 150)
        self.assertIsNone(newview.poster_colour(self._image(0x808080)))     # grey poster: no tint
        win._show_poster(self._png(red), win.rip_poster)
        tinted = win.palette().color(QPalette.Window)
        self.assertGreater(tinted.red() - tinted.blue(), plain.red() - plain.blue())
        self.assertNotIn("#2e9d42", win.rip_bar.styleSheet())                # bars keep their own colours
        win._show_poster(b"", win.rip_poster)                                # no poster: plain again
        self.assertEqual(win.palette().color(QPalette.Window), plain)

    def test_classic_has_no_tint_or_button(self):
        from PySide6.QtGui import QPalette
        win = self._open(classic=True)
        plain = win.palette().color(QPalette.Window)
        win._show_poster(self._png(self._image(0xC02020)), win.rip_poster)
        self.assertEqual(win.palette().color(QPalette.Window), plain)
        self.assertFalse(hasattr(win, "wrong_btn"))

    @staticmethod
    def _image(rgb):
        from PySide6.QtGui import QImage
        img = QImage(40, 60, QImage.Format_RGB32)
        img.fill(rgb)
        return img

    @staticmethod
    def _png(img):
        from PySide6.QtCore import QBuffer, QByteArray
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QBuffer.WriteOnly)
        img.save(buf, "PNG")
        return bytes(data)

    def test_classic_from_settings(self):
        self.cfg.behavior.window = "classic"
        self.assertTrue(self._open().classic)
