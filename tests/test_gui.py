"""GUI smoke tests (offscreen). Skipped when PySide6 isn't installed."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QDialog
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

from tests.helpers import FIXTURES, stub_cmdline

PRESET = FIXTURES / "handbrake" / "my-preset.json"


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"DISCRIP_HOME": str(self.dir / "home"),
                                                "FAKE_MAKEMKV_SETTINGS": str(self.dir / "mk.conf")})
        self.env.start()
        no_mount = mock.patch("discrip.discid.find_mount_point", return_value=None)   # never this PC's real drive
        no_mount.start()
        self.addCleanup(no_mount.stop)
        cfg_path = self.dir / "config.toml"
        cfg_path.write_text(f"""# my settings
[paths]
rip_dir = "rips"            # raw
output_dir = "movies"
series_dir = "tv"
makemkvcon = '{stub_cmdline("fake_makemkvcon.py")}'
handbrake = '{stub_cmdline("fake_handbrake.py")}'
mkvmerge = '{stub_cmdline("fake_mkvmerge.py")}'
[makemkv]
settings_file = '{self.dir / "mk.conf"}'
[handbrake]
preset_file = '{PRESET}'
preset_name = "My Preset"
[thediscdb]
enabled = false
[behavior]
eject_when_done = false
poll_interval_seconds = 2
""")
        from discrip.config import load_config
        from discrip.gui.mainwindow import MainWindow
        self.cfg, _ = load_config(cfg_path)
        self.win = MainWindow(self.cfg)
        self.win.show()

    def tearDown(self):
        with mock.patch("PySide6.QtWidgets.QApplication.quit"):
            self.win.shutdown()
        self.win.deleteLater()
        self.app.processEvents()
        self.env.stop()
        self.tmp.cleanup()

    def wait(self, cond, timeout=60):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.app.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        self.fail("timed out")

    def test_drive_poll_shows_disc(self):
        self.wait(lambda: "THE_MATRIX" in self.win.drive_status.text())
        self.assertEqual(self.win.source, "disc:0")

    def test_rip_and_encode_movie(self):
        self.win.start_rip()
        self.wait(lambda: self.win.rip_thread is None and "Ripped" in self.win.rip_label.text())
        self.wait(lambda: any(j.status == "done" for j in self.win.queue.jobs))
        out = self.dir / "movies" / "The Matrix" / "The Matrix.mkv"
        self.assertTrue(out.is_file())
        self.wait(lambda: self.win.queue_table.rowCount() == 1 and self.win.queue_table.item(0, 0).text() == "done")
        self.assertIn("Picked title 0", self.win.log_view.toPlainText())

    def test_extra_language_button_is_one_time(self):
        from discrip.gui.dialogs import ExtraLanguageDialog
        dlg = ExtraLanguageDialog(["dan", "eng"], [])
        self.assertNotIn("dan", dlg.boxes)
        dlg.boxes["ger"].setChecked(True)
        dlg.other.setText("hun, nope")
        self.assertIsNone(dlg.values())                          # 'nope' isn't a code
        dlg.other.setText("hun")
        self.assertEqual(dlg.values(), ["ger", "hun"])
        with mock.patch("discrip.gui.mainwindow.ExtraLanguageDialog") as D:
            D.return_value.exec.return_value = QDialog.Accepted
            D.return_value.values.return_value = ["ger"]
            self.win.extra_lang_btn.click()
        self.assertIn("+ ger", self.win.lang_label.text())
        self.assertTrue(self.win.clear_lang_btn.isVisibleTo(self.win))
        self.win.start_rip()
        self.wait(lambda: self.win.rip_thread is None and "Ripped" in self.win.rip_label.text())
        self.assertEqual(self.win.queue.jobs[0].extra_languages, ["ger"])
        self.assertEqual(self.win.extra_languages, [])           # next disc: back to Settings
        self.assertNotIn("ger", self.win.lang_label.text())

    def test_series_rip_with_review_dialog(self):
        disc = json.loads(json.dumps(__import__("tests.test_pipeline", fromlist=["SERIES_DISC"]).SERIES_DISC))
        p = self.dir / "disc.json"
        p.write_text(json.dumps(disc))
        os.environ["FAKE_MAKEMKV_DISC"] = str(p)
        self.addCleanup(os.environ.pop, "FAKE_MAKEMKV_DISC", None)
        from discrip.series import SessionStore
        SessionStore(self.cfg.state_dir).start("Matador", 1)
        self.win.refresh_session()
        self.assertIn("Matador", self.win.session_label.text())

        seen = {}

        def auto_review(dlg_self):
            seen["rows"] = dlg_self.tree.topLevelItemCount()
            # untick the last episode, then accept
            from PySide6.QtCore import Qt
            ticked = [dlg_self.tree.topLevelItem(i) for i in range(dlg_self.tree.topLevelItemCount())
                      if dlg_self.tree.topLevelItem(i).checkState(0) == Qt.Checked]
            ticked[-1].setCheckState(0, Qt.Unchecked)
            dlg_self._accept()
            return QDialog.Accepted

        from PySide6.QtWidgets import QMessageBox
        with mock.patch("discrip.gui.dialogs.EpisodeReviewDialog.exec", auto_review), \
                mock.patch("discrip.gui.mainwindow.QMessageBox.question", return_value=QMessageBox.Yes) as q:
            self.win.mode_group.button(2).setChecked(True)
            self.win.start_rip()
            self.wait(lambda: self.win.rip_thread is None)
        self.assertIn("Continue the series session 'Matador'", q.call_args[0][2])
        self.assertGreaterEqual(seen["rows"], 4)
        self.wait(lambda: sum(j.status == "done" for j in self.win.queue.jobs) == 3)
        season = self.dir / "tv" / "Matador" / "Season 01"
        self.assertEqual(sorted(x.name for x in season.glob("*.mkv")), [f"Matador - S01E0{n}.mkv" for n in (1, 2, 3)])
        self.assertIn("episode <b>4</b>", self.win.session_label.text())

        # Rename the session: the encoded episodes move along
        from discrip.gui.dialogs import StartSessionDialog

        def rename_exec(dlg):
            self.assertFalse(dlg.episode.isVisible())
            dlg.show_edit.setText("Matador (1978)")
            return QDialog.Accepted
        with mock.patch.object(StartSessionDialog, "exec", rename_exec):
            self.win.rename_session()
        self.assertIn("Matador (1978)", self.win.session_label.text())
        new = self.dir / "tv" / "Matador (1978)" / "Season 01"
        self.assertEqual(sorted(x.name for x in new.glob("*.mkv")),
                         [f"Matador (1978) - S01E0{n}.mkv" for n in (1, 2, 3)])

    def test_queue_buttons(self):
        from discrip.jobqueue import FAILED, Job
        q = self.win.queue
        a = q.add(Job(src="a.mkv", dst=str(self.dir / "a.mkv"), preset_file="p", preset_name="n", label="A"))
        b = q.add(Job(src="b.mkv", dst=str(self.dir / "b.mkv"), preset_file="p", preset_name="n", label="B"))
        q.update(a, status=FAILED, error="raw file is gone")
        q.update(b, status=FAILED, error="raw file is gone")
        self.win.refresh_queue()
        self.assertTrue(self.win.clear_failed_btn.isEnabled())
        self.win.queue_table.selectRow(1)
        self.assertIs(self.win.selected_job(), b)
        with mock.patch("discrip.gui.mainwindow.QInputDialog.getText", return_value=("Bee", True)):
            self.win.rename_job()
        self.assertEqual((Path(b.dst).name, b.label), ("Bee.mkv", "Bee"))
        self.win.clear_failed()
        self.assertEqual(q.jobs, [])
        self.assertFalse(self.win.clear_failed_btn.isEnabled())

    def test_title_picker_and_settings_dialogs(self):
        from discrip.gui.dialogs import SettingsDialog, TitlePickerDialog
        from discrip.titlepick import Candidate
        from tests.helpers import make_title
        d = TitlePickerDialog([Candidate(make_title(1, 7000)), Candidate(make_title(2, 6900))], "close scores")
        d.table.selectRow(1)
        self.assertEqual(d.selected_ids(), [2])

        s = SettingsDialog(self.cfg.source)
        s.fields[("languages", "audio")][1].setText("dan, eng, swe")
        s.fields[("makemkv", "min_length_seconds")].setValue(2700)
        s._save()
        text = self.cfg.source.read_text()
        self.assertIn("# my settings", text)
        self.assertIn('rip_dir = "rips"            # raw', text)
        self.assertIn('audio = ["dan", "eng", "swe"]', text)
        self.assertIn("min_length_seconds = 2700", text)

    def test_track_picker_and_duplicate_settings(self):
        from PySide6.QtWidgets import QDialogButtonBox
        from discrip import tracks
        from discrip.config import LanguagesConfig
        from discrip.gui.dialogs import SettingsDialog, TrackPickerDialog
        from tests.test_tracks import title_with_dupes
        t = title_with_dupes()
        groups = tracks.duplicate_groups(t, LanguagesConfig())
        d = TrackPickerDialog(t, groups)
        self.assertEqual(d.selection(), {0: [1], 1: [1]})          # first of each ticked by default
        d.boxes[0][0][1].setChecked(False)
        self.assertFalse(d.bb.button(QDialogButtonBox.Ok).isEnabled())   # must keep at least one
        d.boxes[0][1][1].setChecked(True)
        d.boxes[1][1][1].setChecked(True)
        self.assertEqual(d.selection(), {0: [3], 1: [1, 2]})

        s = SettingsDialog(self.cfg.source)
        s.fields[("languages", "duplicate_audio")].setCurrentText("ask")
        s._save()
        self.assertIn('duplicate_audio = "ask"', self.cfg.source.read_text())

    def test_blank_presets_show_a_label_and_save_blank(self):
        from discrip.config import load_config
        from discrip.gui.dialogs import SettingsDialog
        s = SettingsDialog(self.cfg.source)
        series_box = s.fields[("handbrake", "series_preset_name")]
        dvd_box = s.fields[("handbrake", "dvd_preset_name")]
        self.assertEqual(series_box.currentText(), "Auto (by disc type)")
        self.assertEqual(dvd_box.currentText(), "Same as Blu-ray")
        self.assertEqual([series_box.itemText(i) for i in range(series_box.count())][:2],
                         ["Auto (by disc type)", "My Preset"])
        self.assertEqual(s.changes()["handbrake"]["series_preset_name"], "")
        dvd_box.setCurrentText("Bad Preset")
        s._save()
        hb = load_config(self.cfg.source)[0].handbrake
        self.assertEqual((hb.dvd_preset_name, hb.series_preset_name), ("Bad Preset", ""))
        self.assertEqual(hb.series_preset("dvd")[1], "Bad Preset")              # series follow the disc type
        s = SettingsDialog(self.cfg.source)                                        # reopened: choice kept
        self.assertEqual(s.fields[("handbrake", "dvd_preset_name")].currentText(), "Bad Preset")
        s.fields[("handbrake", "dvd_preset_name")].setCurrentText("Same as Blu-ray")
        s._save()
        self.assertEqual(load_config(self.cfg.source)[0].handbrake.dvd_preset_name, "")

    def test_encode_label_while_a_disc_rips(self):
        from discrip.jobqueue import Job
        self.queue_job = self.win.queue.add(Job("a.mkv", "A.mkv", "p.json", "P", label="Show S01E01"))
        with self.win.queue.ripping():
            self.win.refresh_queue()
            self.assertEqual(self.win.enc_label.text(), "Encoding starts when the disc is ripped")
            self.win.worker.current = self.queue_job                   # an encode was running
            self.win.refresh_queue()
            self.assertIn("paused while the disc rips", self.win.enc_label.text())
            self.win.worker.current = None

    def test_subtitle_check_window(self):
        from PySide6.QtWidgets import QDialogButtonBox
        from discrip import subcheck
        from discrip.gui.dialogs import SubtitleCheckDialog
        from tests.stubs.pgs import make_sup
        reports = [subcheck.TrackReport(n, n + 1, "eng", events=subcheck.parse_sup(make_sup(lines)))
                   for n, lines in ((1, 3), (2, 12), (3, 9))]
        moments = subcheck.sample_moments(reports, 4)
        dlg = SubtitleCheckDialog(Path("ep.mkv"), reports, moments, "file")
        self.assertEqual(dlg.picks(), [2])                       # the busiest track is ticked
        ok = dlg.bb.button(QDialogButtonBox.Ok)
        self.assertIn("Keep only", ok.text())
        dlg.boxes[1].setChecked(False)
        self.assertFalse(ok.isEnabled())                         # nothing ticked: nothing to keep
        dlg.boxes[2].setChecked(True)
        self.assertEqual(dlg.picks(), [3])
        queue_dlg = SubtitleCheckDialog(Path("r.mkv"), reports, moments, "queue")
        self.assertIn("this disc", queue_dlg.bb.button(QDialogButtonBox.Ok).text())

    def test_close_while_busy_asks(self):
        self.win.worker.current = object()   # pretend an encode is running
        with mock.patch("PySide6.QtWidgets.QMessageBox.exec") as ex, \
                mock.patch("PySide6.QtWidgets.QMessageBox.clickedButton", return_value=None):
            self.assertFalse(self.win.close())  # "Keep open"
            ex.assert_called_once()
        self.win.worker.current = None


if __name__ == "__main__":
    unittest.main()


class SetupCheckTests(unittest.TestCase):
    """No Qt needed: the checklist logic and first-run config."""

    def test_items(self):
        from discrip.setupcheck import missing_required, setup_items
        from discrip.tools import Toolset
        from tests.helpers import make_config, stub_tool
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d))
            items = setup_items(cfg, Toolset(None, None, None, None))
            self.assertEqual([i.name for i in missing_required(items)],
                             ["MakeMKV", "HandBrakeCLI", "Your HandBrake preset"])
            cfg = make_config(Path(d), handbrake={"preset_file": str(PRESET), "preset_name": "My Preset"})
            tools = Toolset(stub_tool("makemkvcon", "fake_makemkvcon.py"), stub_tool("handbrake", "fake_handbrake.py"),
                            None, None)
            self.assertEqual(missing_required(setup_items(cfg, tools)), [])
            cfg = make_config(Path(d), handbrake={"preset_file": str(PRESET), "preset_name": "Nope"})
            self.assertIn("not found", missing_required(setup_items(cfg, tools))[0].hint)

    @unittest.skipIf(os.name == "nt", "Linux defaults")
    def test_init_writes_linux_folders(self):
        import argparse

        from discrip import cli
        from discrip.config import load_config
        from discrip.setupcheck import setup_items
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"DISCRIP_HOME": d}):
            self.assertEqual(cli.cmd_init(argparse.Namespace(here=False)), 0)
            cfg, warnings = load_config(Path(d) / "config.toml")
            self.assertEqual(cfg.paths.output_dir, Path.home() / "Videos" / "Movies")
            self.assertFalse([w for w in warnings if "Windows path" in w])
            from discrip.tools import Toolset
            folders = next(i for i in setup_items(cfg, Toolset(None, None, None, None)) if i.name.startswith("Folders"))
            self.assertTrue(folders.ok)
