"""GUI smoke tests (offscreen). Skipped when PySide6 isn't installed."""

import json
import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest import mock

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QDialog
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

from tests.helpers import FIXTURES, stub_cmdline

try:
    from PySide6.QtCore import Qt
except ImportError:  # pragma: no cover
    Qt = None

PRESET = FIXTURES / "handbrake" / "my-preset.json"


def _drive(**kw):
    return SimpleNamespace(**{"source": "disc:0", "device": "E:", "drive_name": "BD-RE", "disc_name": "", "has_disc": False,
                              "index": 0, **kw})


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
check_playback = false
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

    def test_idle_window_leaves_the_drive_alone_until_windows_says_a_disc_changed(self):
        import ctypes
        from ctypes import wintypes
        self.wait(lambda: "THE_MATRIX" in self.win.drive_status.text())       # the one check at start
        calls = []
        with mock.patch.object(type(self.win), "poll_drives", lambda w: calls.append(1)):
            end = time.monotonic() + 5                                         # 2 s interval in this config
            while time.monotonic() < end:
                self.app.processEvents()
                time.sleep(0.05)
            self.assertEqual(calls, [], "the idle window checked the drive on a timer")
            if os.name == "nt":                                                # WM_DEVICECHANGE, a volume arrived
                hdr = (ctypes.c_uint32 * 5)(20, 2, 0, 1 << 5, 1)              # F:, the media changed
                msg = wintypes.MSG(None, 0x0219, 0x8000, ctypes.addressof(hdr), 0, wintypes.POINT(0, 0))
                self.win.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg))
                self.wait(lambda: calls == [1], timeout=5)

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
        self.assertNotIn("dan", dlg.audio_boxes)
        dlg.audio_boxes["ger"].setChecked(True)
        dlg.sub_boxes["ger"].setChecked(True)
        dlg.other.setText("hun, nope")
        self.assertIsNone(dlg.values())                          # 'nope' isn't a code
        dlg.other.setText("hun")
        self.assertEqual(dlg.values(), ["ger", "hun"])
        dlg.clear()
        dlg.audio_boxes["jpn"].setChecked(True)                  # Japanese audio, no Japanese subtitles
        dlg.sub_boxes["swe"].setChecked(True)
        self.assertEqual(dlg.values(), ["swe/s", "jpn/a"])
        again = ExtraLanguageDialog(["dan", "eng"], ["jpn/a", "ger"])   # reopened: the ticks come back
        self.assertTrue(again.audio_boxes["jpn"].isChecked() and not again.sub_boxes["jpn"].isChecked())
        self.assertTrue(again.audio_boxes["ger"].isChecked() and again.sub_boxes["ger"].isChecked())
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
        season = self.dir / "tv" / "Matador"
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
        new = self.dir / "tv" / "Matador (1978)"
        self.assertEqual(sorted(x.name for x in new.glob("*.mkv")),
                         [f"Matador (1978) - S01E0{n}.mkv" for n in (1, 2, 3)])

    def test_a_cut_is_not_a_stalled_drive(self):
        self.win._disc = {"stage": "rip", "name": "Lost", "since": "2026-12-31 15:44:46"}
        with mock.patch.object(self.win, "_watch_speed") as watch:
            self.win.on_rip_progress(0.5, "Cutting Lost.mkv into 2 episodes")
        watch.assert_not_called()                                 # nor "the drive reads at 1 % of its speed"
        self.assertEqual(self.win.rip_stats.values["Speed"].text(), "cutting")
        self.assertEqual(self.win.rip_label.text(), "Cutting Lost.mkv into 2 episodes")

    def test_a_step_after_the_rip_is_shown_on_the_bar(self):
        self.win.on_rip_progress(1.0, "Ripping")
        self.win.on_rip_progress(-1.0, "Checking the rip of title 6 before it is cut into 2 episodes…")
        self.assertIn("now: Checking the rip of title 6", self.win.rip_bar.format())
        self.win.on_rip_progress(0.25, "Checking subtitle languages: 2 of 8 tracks read")
        self.assertIn("2 of 8 tracks read", self.win.rip_bar.format())
        self.assertEqual(self.win.rip_bar.value(), 250)

    def test_the_encode_bar_says_as_much_as_the_rip_bar(self):
        from discrip import proc
        from discrip.jobqueue import RUNNING, Job
        self.addCleanup(proc.resume_by_user)
        self.win.worker.stop()
        self.win.worker.join(5)
        bar, stats = self.win.enc_bar, self.win.enc_stats.values
        job = self.win.queue.add(Job("a.mkv", "A.mkv", "p.json", "P", label="E08"))
        self.win.queue.update(job, status=RUNNING, started="2026-12-29 13:28:49")
        self.win.worker.current = job
        self.win.refresh_queue()
        self.assertEqual(bar.format(), "Starting the encode")
        from discrip.step import Step
        now = [0.0]
        job.step = Step("Comparing its subtitles", clock=lambda: now[0])     # minutes on a slow drive: never silent
        self.win.refresh_queue()
        now[0] = 65
        self.win._tick_step()
        self.assertEqual(bar.format(), "Getting ready  —  now: Comparing its subtitles (01:05 so far)")
        job.step = None
        last = Job("b.mkv", "B.mkv", "p.json", "P", label="E07")             # checked while E08 already encodes
        last.step, self.win.worker.checking = Step("Checking its subtitles", clock=lambda: now[0]), last
        now[0] += 190
        self.win.on_encode_progress(job.id, "E08", 0.2, "569 fps", 524)
        self.assertTrue(self.win.enc_label.text().endswith("·  E07: Checking its subtitles (03:10 so far)"))
        self.win.worker.checking = None
        self.win.on_encode_progress(job.id, "E08", 0.213, "pass 1/2, 569 fps", 524)
        self.assertRegex(bar.format(), r"^21\.3%  —  about 0?8:44 left \(done around \d\d:\d\d\)  Encoding, pass 1 of 2$")
        self.assertEqual(stats["Started"].text(), "13:28:49")
        self.assertEqual(stats["Speed"].text(), "569 fps")
        self.win.refresh_queue()
        self.assertIn("done around", bar.format())                       # a refresh leaves it alone
        self.win.pause_btn.setChecked(True)
        self.assertEqual(bar.format(), "21.3%  —  paused")               # no "done around" that isn't true
        self.win.pause_btn.setChecked(False)
        self.win.on_encode_progress(job.id, "E08", 1.0, "569 fps", 0)
        self.assertEqual(bar.format(), "100.0%  —  Finishing the file")
        self.win.worker.current = None
        for stage, said in (("encoded", "Waiting to be checked"), ("checking", "Checking the finished file"),
                            ("moving", "Moving it into your library")):
            self.win.queue.update(job, stage=stage)
            self.win.refresh_queue()
            self.assertEqual(bar.format(), f"Encoded  —  now: {said}")
            self.assertEqual(bar.value(), 0)                             # a full bar would look finished
        self.assertEqual(stats["Speed"].text(), "–")
        self.assertNotIn("#2e9d42", bar.styleSheet())                    # not green before it is in the library

    def test_the_copy_into_the_library_is_shown(self):
        from discrip.jobqueue import DONE, RUNNING, Job
        from discrip.step import Step
        self.win.worker.stop()
        self.win.worker.join(5)
        bar, stats, now = self.win.enc_bar, self.win.enc_stats.values, [0.0]
        job = self.win.queue.add(Job("a.mkv", "A.mkv", "p.json", "P", label="A film"))
        self.win.queue.update(job, status=RUNNING, stage="checking", started="2026-12-29 21:16:09")
        self.win._enc_moved = (job.id, 1.0, -10_000.0)                   # the encode's last sign of life
        self.win.worker.checking = job
        job.step = Step("Checking that it plays", clock=lambda: now[0])
        now[0] = 42
        self.win.refresh_queue()
        self.assertEqual((bar.format(), bar.value()),
                         ("Encoded  —  now: Checking that it plays (00:42 so far)", 0))
        self.assertEqual(self.win._stuck_why(), "")                      # HandBrake is done, not stuck
        self.win.queue.update(job, stage="moving")
        job.step = step = Step("Copying to library", 10_000_000_000, clock=lambda: now[0])
        for _ in range(40):
            now[0] += 1
            step.add(100_000_000)
        self.win._tick_step()
        self.assertRegex(bar.format(), r"^40\.0%  —  about 0?1:00 left \(done around \d\d:\d\d\)  Copying to library$")
        self.assertEqual(bar.value(), 400)
        self.assertEqual([stats[k].text() for k in ("Speed", "Size")], ["100 MB/s", "4.0 of 10.0 GB"])
        now[0] += 35
        self.win._tick_step()
        self.assertEqual(bar.format(), "40.0%  —  waiting for the library, nothing copied for 00:35")
        self.assertEqual(self.win._stuck_why(), "")
        now[0] += 100
        self.assertIn("Copying into your library looks stuck", self.win._stuck_why())
        step.add(6_000_000_000)
        self.win.refresh_queue()
        self.assertTrue(bar.format().startswith("99.9%"))
        self.assertLess(bar.value(), 1000)
        self.assertNotIn("#2e9d42", bar.styleSheet())
        step.text, step.retry_at = "The library doesn't answer", 0
        self.win._tick_step()
        self.assertIn("The library doesn't answer, trying again at", bar.format())
        job.step = self.win.worker.checking = None
        self.win.queue.update(job, status=DONE, stage="")
        self.win.refresh_queue()
        self.assertEqual((bar.format(), bar.value()), ("Done", 1000))
        self.assertIn("#2e9d42", bar.styleSheet())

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
        self.assertTrue(self.win.undo_rename_btn.isVisibleTo(self.win.undo_rename_btn.parentWidget()))
        self.win.undo_rename_btn.click()
        self.assertEqual((Path(b.dst).name, b.label), ("b.mkv", "B"))
        self.assertFalse(self.win.undo_rename_btn.isVisibleTo(self.win.undo_rename_btn.parentWidget()))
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

    def test_poster_size_slider(self):
        from discrip.config import load_config
        from discrip.gui.dialogs import SettingsDialog
        s = SettingsDialog(self.cfg.source)
        slider = s.fields[("behavior", "poster_size")]
        self.assertEqual(type(slider).__name__, "QSlider")
        self.assertEqual((slider.minimum(), slider.maximum(), slider.value()), (80, 400, 150))
        slider.setValue(240)
        s._save()
        self.assertIn("poster_size = 240", self.cfg.source.read_text())
        cfg, _ = load_config(self.cfg.source)
        self.assertEqual(cfg.behavior.poster_size, 240)

    def test_continue_a_show_says_what_is_missing(self):
        from discrip import series
        store = series.SessionStore(self.cfg.state_dir)
        s = store.start("Firefly", 1)
        s.episode_titles = {str(n): "" for n in range(1, 15)}
        s.episode_titles["4"] = "Shindig"
        s.record_disc("D1", "FIREFLYUS_D1", [1, 2, 3, 4])
        store.save(s)
        store.start("Other show", 2)                                      # another show is the current one
        folder = series.show_dir(self.cfg, "Firefly")
        folder.mkdir(parents=True)
        for n in [1, 2, 3, *range(5, 15)]:
            (folder / f"S1.E{n} ∙ X.mkv").write_bytes(b"x")
        offered = []

        def pick(parent, title, label, items, current, editable):
            offered.extend(items)
            return next(i for i in items if i.startswith("Firefly")), True
        with mock.patch("discrip.gui.mainwindow.QInputDialog.getItem", pick), \
                mock.patch("discrip.gui.mainwindow.QMessageBox.information") as info:
            self.win.continue_act.trigger()
        self.assertIn("Firefly — season 1  (13 of 14 in your library)", offered)
        self.assertEqual(store.active().show, "Firefly")                  # carrying on with Firefly now
        text = info.call_args[0][2]
        self.assertIn("E04 Shindig — on FIREFLYUS_D1", text)
        self.assertIn("Missing from your library: E04 Shindig (on FIREFLYUS_D1)", self.win.session_label.text())

    def test_series_tab_shows_the_language_answer_and_asks_again(self):
        from discrip import series
        store = series.SessionStore(self.cfg.state_dir)
        s = store.start("Firefly", 1)
        s.language_answer = []
        store.save(s)
        self.win.refresh_session()
        self.assertIn("Other languages: no", self.win.session_label.text())
        self.win.session_label.linkActivated.emit("ask-languages")
        self.assertIsNone(store.active().language_answer)                 # the next disc asks again
        self.assertNotIn("Other languages", self.win.session_label.text())

    def test_notes_are_saved_and_note_the_disc(self):
        win = self.win
        win._disc = {"name": "Firefly", "stage": "rip"}
        win.notes_btn.click()
        notes = win._notes
        notes.edit.setPlainText("E04 looks like Shindig")
        notes.stamp()
        self.assertRegex(notes.edit.toPlainText(), r"E04 looks like Shindig\n\d{4}-\d\d-\d\d \d\d:\d\d · Firefly: $")
        notes.close()                                                     # saved on close (and as you type)
        self.assertIn("· Firefly: ", (self.cfg.state_dir / "notes.txt").read_text(encoding="utf-8"))
        win.notes_btn.click()
        self.assertIs(win._notes, notes)                                  # one notepad, brought back

    def test_copy_all_copies_every_note(self):
        from PySide6.QtWidgets import QApplication
        self.win.notes_btn.click()
        notes = self.win._notes
        notes.edit.setPlainText("")
        self.assertFalse(notes.copy_btn.isEnabled())                      # nothing to copy
        text = "\n".join(f"Line {n}: æøå looks wrong" for n in range(5000))
        notes.edit.setPlainText(text)
        notes.copy_btn.click()
        self.assertEqual(QApplication.clipboard().text(), text)
        self.assertEqual(notes.copy_btn.text(), "Copied")
        notes.edit.appendPlainText("one more")
        self.assertEqual(notes.copy_btn.text(), "Copy all")

    def test_cut_empties_the_notes_and_put_back_undoes_it(self):
        from PySide6.QtWidgets import QApplication
        saved = self.cfg.state_dir / "notes.txt"
        self.assertTrue(self.win.notes_mark.isHidden())                   # nothing written: no question mark
        self.win.notes_mark.clicked.emit()                                # a click opens the notes
        notes = self.win._notes
        self.assertFalse(notes.cut_btn.isEnabled())
        self.assertTrue(notes.back_btn.isHidden())
        notes.edit.setPlainText("  \n")
        self.assertTrue(self.win.notes_mark.isHidden())
        for text in ("first æøå\n\nline 3", "second"):
            notes.edit.setPlainText(text)
            self.assertFalse(self.win.notes_mark.isHidden())
            notes.cut_btn.click()
            self.assertEqual(QApplication.clipboard().text(), text)
            self.assertEqual(notes.edit.toPlainText(), "")
            self.assertEqual(saved.read_text(encoding="utf-8"), "")       # at once, not a moment later
            self.assertTrue(self.win.notes_mark.isHidden())
        QApplication.clipboard().setText("something else")
        notes.edit.setPlainText("written since")
        notes.back_btn.click()
        self.assertEqual(notes.edit.toPlainText(), "second\nwritten since")
        notes.back_btn.click()                                            # the cut before it
        self.assertEqual(saved.read_text(encoding="utf-8"), "first æøå\n\nline 3\nsecond\nwritten since")
        self.assertTrue(notes.back_btn.isHidden())
        self.assertFalse(self.win.notes_mark.isHidden())

    def test_a_cut_that_isnt_safe_removes_nothing(self):
        from PySide6.QtWidgets import QApplication
        from discrip import cutnotes
        self.win.show_notes()
        notes = self.win._notes
        notes.edit.setPlainText("keep me")
        with mock.patch.object(type(QApplication.clipboard()), "text", return_value="another program's"):
            notes.cut_btn.click()
        self.assertEqual(notes.edit.toPlainText(), "keep me")
        self.assertIn("Not cut", notes.saved.text())
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        (self.cfg.state_dir / cutnotes.FILE).write_text("broken")         # never written over
        notes.cut_btn.click()
        self.assertEqual(notes.edit.toPlainText(), "keep me")
        self.assertEqual((self.cfg.state_dir / cutnotes.FILE).read_text(), "broken")

    def test_question_mark_for_notes_from_last_time(self):
        from discrip.gui.mainwindow import MainWindow
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        (self.cfg.state_dir / "notes.txt").write_text("fix this", encoding="utf-8")
        win = MainWindow(self.cfg)
        try:
            self.assertFalse(win.notes_mark.isHidden())
            sizes = [win.notes_mark.at(n / 20)[0] for n in range(52)]     # one round: in, stay, out, gone
            self.assertEqual((sizes[0], min(sizes)), (0, 0))
            self.assertIn(1.0, sizes)
            self.assertTrue(all(win.notes_mark.at(n / 20)[1] > 0 for n in range(200)))
        finally:
            with mock.patch("PySide6.QtWidgets.QApplication.quit"):
                win.shutdown()
            win.deleteLater()

    def test_done_volume_slider_and_play(self):
        from discrip.config import load_config
        from discrip.gui.dialogs import SettingsDialog
        s = SettingsDialog(self.cfg.source, state_dir=self.cfg.state_dir)
        s.fields[("behavior", "done_volume")].setValue(100)
        with mock.patch("discrip.sounds.play_done") as play:              # heard before it is saved
            s.play_btn.click()
        heard = play.call_args.args[0]
        self.assertEqual((heard.behavior.done_volume, heard.state_dir), (100, self.cfg.state_dir))
        s._save()
        self.assertEqual(load_config(self.cfg.source)[0].behavior.done_volume, 100)

    def test_only_a_disc_being_read_can_be_stuck(self):
        from discrip.gui import mainwindow
        win = self.win
        win.rip_thread = SimpleNamespace(is_alive=lambda: False)          # the rip is winding up
        win._rip_moved = (1.0, time.monotonic() - mainwindow.RIP_STUCK_SECONDS - 60)
        win._disc = {"name": "Firefly", "stage": "encode"}                # the last disc rips no more
        self.assertNotIn("Ripping looks stuck", win._stuck_why())
        win._disc["stage"] = "rip"                                        # reading a disc: it counts
        self.assertIn("Ripping looks stuck", win._stuck_why())
        win.rip_thread = None

    def test_about_window_and_window_choice(self):
        from discrip import __version__
        from discrip.gui.dialogs import AboutDialog, SettingsDialog
        about = AboutDialog(self.cfg.source)
        self.assertEqual(about.windowTitle(), "About DiscRip")
        labels = [lab.text() for lab in about.findChildren(type(about.about_text))]
        self.assertIn(f"DiscRip {__version__}", labels)
        text = about.about_text.text()
        self.assertIn("github.com/mikk720h/dshbn", text)
        self.assertIn(str(self.cfg.source), text)                        # where your settings are
        s = SettingsDialog(self.cfg.source)
        self.assertNotIn("About", [s.tabs.tabText(i) for i in range(s.tabs.count())])   # it is under File
        self.assertNotIn(("behavior", "window"), s.fields)              # one window: nothing to choose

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
        self.win.worker.stop()                                    # the test sets the worker's state itself
        self.win.worker.join(10)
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

    def test_subtitle_check_fixes_a_wrong_language_tag(self):
        from discrip import subcheck
        from discrip.gui.dialogs import SubtitleCheckDialog
        reports = [subcheck.TrackReport(1, 3, "eng"), subcheck.TrackReport(2, 4, "jpn")]
        dlg = SubtitleCheckDialog(Path("ep.mkv"), reports, [], "file")
        self.assertEqual(dlg.languages(), {})                              # nothing changed yet
        self.assertIn("Japanese", dlg.lang_boxes[1].currentText())
        dlg.lang_boxes[1].setCurrentIndex(dlg.lang_boxes[1].findData("eng"))
        self.assertEqual(dlg.languages(), {2: "eng"})
        from discrip.sublang import Guess
        read = SubtitleCheckDialog(Path("ep.mkv"), reports, [], "file", read_as={1: Guess("eng", 200),
                                                                                  2: Guess("eng", 180)})
        self.assertEqual(read.languages(), {2: "eng"})        # "Japanese" reads as English: suggested
        disc = SubtitleCheckDialog(Path("s.mkv"), reports, [], "disc")
        self.assertEqual(disc.lang_boxes, [])                              # a disc sample: nothing to re-tag

    def test_which_subtitle_is_english_window(self):
        from discrip import playlist
        from discrip.gui.dialogs import SubtitleLanguageDialog
        cands = [playlist.SubTrack(4, "jpn", 290, "VobSub", 2, 61.0), playlist.SubTrack(5, "jpn", 280, "VobSub", 3, 70.0)]
        d = SubtitleLanguageDialog("eng", Path("title.mkv"), cands, vlc="vlc.exe")
        self.assertIn("English", d.windowTitle())
        self.assertEqual(d.answer(), 4)
        d.choices[1][0].setChecked(True)
        self.assertEqual(d.answer(), 5)
        d.choices[-1][0].setChecked(True)
        self.assertEqual(d.answer(), playlist.NONE_OF_THEM)
        calls = []
        d._play = lambda *a: calls.append(a)
        from PySide6.QtWidgets import QPushButton
        d.findChildren(QPushButton)[1].click()
        self.assertEqual(calls[-1], ("vlc.exe", Path("title.mkv"), 70.0, 3))

    def test_subtitle_check_plays_moments_in_vlc(self):
        from discrip import subcheck
        from discrip.gui.dialogs import SubtitleCheckDialog
        from tests.stubs.pgs import make_sup
        reports = [subcheck.TrackReport(n, n + 1, "eng", events=subcheck.parse_sup(make_sup(lines)))
                   for n, lines in ((1, 3), (2, 12))]
        moments = subcheck.sample_moments(reports, 4)
        audio = [(1, "jpn", "Japanese"), (2, "eng", "English AAC 5.1")]
        dlg = SubtitleCheckDialog(Path("ep.mkv"), reports, moments, "file", audio=audio, vlc="vlc.exe")
        self.assertEqual(len(dlg.play_buttons), len(moments) * 2)       # every moment of every track
        self.assertEqual(dlg.audio_box.currentData(), 2)                 # English audio chosen
        calls = []
        dlg._play = lambda *a: calls.append(a)
        button, moment, sub = dlg.play_buttons[3]
        button.click()
        self.assertEqual(calls, [("vlc.exe", Path("ep.mkv"), moment, sub, 2)])
        whole = []
        dlg._play_whole = lambda *a: whole.append(a)
        reports[1].play_number = 3                                       # a disc sample: track 2 is 3 in it
        dlg.boxes[0].setChecked(False)
        dlg.boxes[1].setChecked(True)
        dlg.whole_btn.click()
        self.assertEqual(whole, [("vlc.exe", Path("ep.mkv"), 3, 2)])
        no_vlc = SubtitleCheckDialog(Path("ep.mkv"), reports, moments, "file", audio=audio, vlc=None)
        self.assertEqual(no_vlc.play_buttons, [])

    def test_failed_disc_check_leaves_no_sample(self):
        from discrip import samplerip
        folder = samplerip.sample_folder(self.cfg)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "half.mkv").write_bytes(b"x")
        with mock.patch("PySide6.QtWidgets.QMessageBox.warning"):
            self.win._show_disc_subtitles(samplerip.SampleError("disc not readable"))
        self.assertFalse(folder.exists())

    def test_shutdown_when_everything_is_done(self):
        from PySide6.QtWidgets import QMessageBox
        from discrip.jobqueue import DONE, Job
        from tests import POWER_CALLS
        POWER_CALLS.clear()
        self.win.worker.stop()                                    # the test moves the job itself
        self.win.shutdown_box.setChecked(True)
        self.win.refresh_queue()
        self.assertEqual(POWER_CALLS, [])                         # ticked, nothing to wait for: nothing
        job = self.win.queue.add(Job("a.mkv", "A.mkv", "p.json", "P", label="Show S01E01"))
        self.win.refresh_queue()
        self.assertEqual(POWER_CALLS, [])                         # still working
        self.win.queue.update(job, status=DONE)
        self.win.refresh_queue()
        self.assertEqual(len(POWER_CALLS), 1)                     # done -> shutdown scheduled
        self.assertFalse(self.win.shutdown_box.isChecked())       # once only
        self.win.refresh_queue()
        self.assertEqual(len(POWER_CALLS), 1)
        notice = self.win._shutdown_notice
        cancel = next(b for b in notice.buttons() if b.text() == "Cancel shutdown")
        cancel.click()
        self.assertEqual(len(POWER_CALLS), 2)                     # the cancel command

    def test_rip_later(self):
        from datetime import datetime, timedelta
        from discrip.gui.dialogs import RipLaterDialog
        dlg = RipLaterDialog()
        dlg.in_spin.setValue(3)
        now = datetime(2026, 11, 22, 20, 0)
        self.assertEqual(dlg.target(now), now + timedelta(hours=3))
        self.assertEqual(dlg.in_spin.maximum(), 24)
        win = self.win
        win.on_drives([_drive()])
        when = datetime.now() + timedelta(hours=1)
        win.schedule_rip(when)
        self.assertIn(f"The rip starts at <b>{when:%H:%M}", win.rip_later_label.text())
        self.assertEqual(win.rip_later_btn.text(), "Cancel delayed start")
        with mock.patch.object(win, "start_rip") as start:
            with mock.patch.object(type(win), "busy", return_value=True):
                win._tick_rip_later(now=when + timedelta(seconds=1))
            self.assertIn("as soon as the current rip", win.rip_later_label.text())
            win.on_drives([])                                     # the drive is gone: waits for one
            win._tick_rip_later(now=when + timedelta(seconds=2))
            self.assertIn("as soon as there is a disc drive", win.rip_later_label.text())
            start.assert_not_called()
            win.on_drives([_drive()])
            win._tick_rip_later(now=when + timedelta(seconds=3))
            start.assert_called_once()                            # time's up: the rip starts
        self.assertIsNone(win.rip_at)
        self.assertEqual(win.rip_later_btn.text(), "Rip later…")
        win.schedule_rip(when)
        win.rip_later_btn.click()                                 # the same button cancels
        self.assertIsNone(win.rip_at)

    def test_no_disc_drive_turns_the_top_bar_into_need_disc_drive(self):
        win = self.win
        shown = lambda b: b.isVisibleTo(win)                      # noqa: E731
        buttons = (win.rip_btn, win.cancel_btn, win.pause_btn, win.rip_later_btn)
        win.resize(1440, 920)
        win.on_drives([_drive()])
        self.assertTrue(all(map(shown, buttons)))
        self.assertFalse(shown(win.need_drive_btn))
        win.on_drives([])
        self.assertTrue(shown(win.need_drive_btn))
        self.assertEqual(win.rip_title.text(), "No disc drive")
        self.assertFalse(any(map(shown, buttons)))
        self.assertFalse(any(a.isEnabled() for a in win._drive_actions))
        self.assertEqual(len(win._drive_actions), 4)
        with mock.patch("discrip.gui.mainwindow.pipeline.rip_disc") as rip:
            win.start_rip()                                       # Ctrl+R, the menu: nothing to rip from
            rip.assert_not_called()
        self.assertIsNone(win.rip_thread)
        win.rip_thread = SimpleNamespace(is_alive=lambda: True)   # an ISO file dropped on the window rips
        win._set_busy(True)
        self.assertFalse(shown(win.need_drive_btn))
        self.assertTrue(shown(win.cancel_btn) and shown(win.pause_btn))
        self.assertFalse(shown(win.rip_btn))
        win.rip_thread = None
        win._set_busy(False)
        self.assertTrue(shown(win.need_drive_btn))
        with mock.patch.object(type(win), "poll_drives") as look:
            win.need_drive_btn.click()                            # look again
            look.assert_called_once()
        win.on_drives([_drive()])                                 # plugged in
        self.assertTrue(all(map(shown, buttons)))
        self.assertTrue(all(a.isEnabled() for a in win._drive_actions))

    def test_an_error_is_not_the_same_as_no_drive(self):
        win = self.win
        win.drives, win._drives_known = [], False
        win.on_drives(RuntimeError("MakeMKV is too old"))
        self.assertIn("Can't check", win.need_drive_btn.text())
        self.assertIn("Can't check", win.rip_title.text())
        self.assertIn("too old", win.drive_status.text())
        win.on_drives([])
        self.assertEqual(win.need_drive_btn.text(), "Need disc drive")

    def test_a_disc_file_rips_without_a_drive(self):
        win = self.win
        win.on_drives([])
        go = threading.Event()

        def ripping(*a):
            go.wait(10)
            raise RuntimeError("stop here")
        with mock.patch("discrip.gui.mainwindow.pipeline.rip_disc", side_effect=ripping) as rip, \
                mock.patch.object(win, "_ensure_tools", return_value=True), \
                mock.patch("discrip.gui.mainwindow.QMessageBox"):
            win.start_rip("iso:film.iso")
            self.assertTrue(win.pause_btn.isEnabled())                # from the start
            self.assertEqual(win.rip_title.text(), "film.iso")        # not "No disc drive"
            win._show_studio_status([])
            self.assertIn("Ripping from film.iso", win.studio_status.text())
            go.set()
            win.rip_thread.join(10)
            self.app.processEvents()
        self.assertEqual(rip.call_args.args[3].source, "iso:film.iso")

    def test_window_look(self):
        from discrip.gui import theme
        app = self.app
        try:
            self.assertTrue(theme.apply(app, "dark"))
            self.assertEqual(app.style().name().lower(), "fusion")
            self.assertFalse(theme.apply(app, "light"))
            with mock.patch.object(theme, "windows_is_dark", return_value=True):
                self.assertTrue(theme.apply(app, "auto"))
            with mock.patch.object(theme, "windows_is_dark", return_value=False):
                self.assertFalse(theme.apply(app, "auto"))
        finally:
            theme.apply(app, "light")

    def test_email_checkbox(self):
        from discrip import mailer
        from discrip.gui import mainwindow
        with mock.patch.object(mainwindow.QMessageBox, "information") as told,                 mock.patch.object(self.win, "open_settings") as settings:
            self.win.mail_box.setChecked(True)                    # no address/password yet
        told.assert_called_once()
        settings.assert_called_once()
        self.assertFalse(self.win.mail_box.isChecked())
        self.assertFalse(self.win.cfg.email.enabled)
        self.win.cfg.email.address = "me@example.com"
        mailer.save_password(self.win.cfg.state_dir, "app password")
        text = self.cfg.source.read_text()
        self.cfg.source.write_text(text + '\n[email]\naddress = "me@example.com"\n')
        self.win.mail_box.setChecked(True)
        self.assertTrue(self.win.cfg.email.enabled)
        self.assertTrue(self.win.worker.cfg.email.enabled)
        self.assertIn("enabled = true", self.cfg.source.read_text().split("[email]")[1])
        self.win.mail_box.setChecked(False)
        self.assertIn("enabled = false", self.cfg.source.read_text().split("[email]")[1])

    def test_drag_to_reorder_the_queue(self):
        from discrip.jobqueue import Job
        self.win.worker.stop()
        self.win.worker.join(5)
        jobs = [self.win.queue.add(Job(f"s{i}", f"d{i}", "p", "n", label=f"job {i}")) for i in range(3)]
        self.win.refresh_queue()
        self.win.queue_table.moved.emit([jobs[2].id], 0)
        self.assertEqual([self.win.queue_table.item(r, 1).text() for r in range(3)], ["job 2", "job 0", "job 1"])
        self.assertEqual(self.win.queue.next_pending().label, "job 2")

    def test_email_settings_keep_the_password_out_of_the_config(self):
        from discrip import config, mailer
        from discrip.gui.dialogs import SettingsDialog
        s = SettingsDialog(self.cfg.source)
        s.fields[("email", "enabled")].setChecked(True)
        s.fields[("email", "address")].setText("me@example.com")
        s.password_edit.setText("abcd efgh ijkl mnop")
        s.fields[("languages", "duplicate_subtitles")].setCurrentText("dub")
        s._save()
        text = self.cfg.source.read_text()
        self.assertIn('address = "me@example.com"', text)
        self.assertIn('duplicate_subtitles = "dub"', text)
        self.assertNotIn("abcd", text)
        self.assertEqual(mailer.load_password(config.user_config_dir()), "abcd efgh ijkl mnop")
        self.assertEqual(SettingsDialog(self.cfg.source).password_edit.placeholderText(), "saved (type to replace)")

    def test_disc_name_and_cover_while_ripping(self):
        from PySide6.QtCore import QBuffer, QByteArray
        from PySide6.QtGui import QImage
        img = QImage(20, 30, QImage.Format_RGB32)
        img.fill(0x336699)
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QBuffer.WriteOnly)
        img.save(buf, "PNG")
        cache = self.win.cfg.cache_dir / "posters" / "tv Show 2001.jpg"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(bytes(data))
        self.win._disc = {"label": "SHOW_D2", "stage": "rip", "jobs": []}
        self.win._on_identified("Show", 2001, "tv", "disc 2 of 6")
        self.assertIn("Show (disc 2 of 6)", self.win.timeline_label.text())
        self.assertFalse(self.win.poster_label.pixmap().isNull())
        self.win._on_disc_ripped(SimpleNamespace(label="SHOW_D2", note="disc 2 of 6", jobs=[]))
        self.assertIn("Show (disc 2 of 6)", self.win.timeline_label.text())

    def test_encode_poster_and_green_bars(self):
        from PySide6.QtCore import QBuffer, QByteArray
        from PySide6.QtGui import QImage
        from discrip.gui.mainwindow import poster_key
        img = QImage(20, 30, QImage.Format_RGB32)
        img.fill(0x336699)
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QBuffer.WriteOnly)
        img.save(buf, "PNG")
        cache = self.win.cfg.cache_dir / "posters" / "tv Show 2001.jpg"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(bytes(data))
        ep = SimpleNamespace(label="Show S01E03 Pilot", dst="x.mkv", kind="episode")
        self.assertEqual(poster_key(ep), ("Show", None, "tv"))
        self.assertEqual(poster_key(SimpleNamespace(label="Alien (1979)", dst="", kind="movie")),
                         ("Alien", 1979, "movie"))
        self.win._show_encode_poster(ep)
        self.assertFalse(self.win.enc_poster.pixmap().isNull())
        self.win._mark_done(self.win.rip_bar, True)
        self.assertIn("#2e9d42", self.win.rip_bar.styleSheet())
        self.win._mark_done(self.win.rip_bar, False)
        self.assertNotIn("#2e9d42", self.win.rip_bar.styleSheet())    # green only when done

    def test_names_that_may_be_mixed_up_are_asked_without_red_bars(self):
        from discrip import epcheck
        from discrip.jobqueue import Job
        a, b = (self.win.queue.add(Job(src="x", dst=f"/tv/Show/S1.E{n}.mp4", preset_file="p", preset_name="n",
                                       kind="episode", label=f"Show S01E0{n}", status="done")) for n in (7, 8))
        for j, word in ((a, "duel"), (b, "matchmaker")):
            self.win.queue.update(j, ask_with=[a.id, b.id], flag=f"{epcheck.MAYBE}E8 ({word})")
        self.win._disc = {"stage": "encode", "label": "Show", "jobs": [a.id, b.id]}
        self.win._check_suspect_jobs([a, b])
        self.assertEqual(self.win._enc_suspect, "")
        press = lambda text: next(x for x in self.win._name_box.buttons() if text in x.text()).click()   # noqa: E731
        self.win._tell_names([a, b])
        self.assertIn("duel", self.win._name_box.text())
        press("Later")
        self.win._tell_names([a, b])                         # not again until DiscRip starts again
        self.assertIsNone(self.win._name_box)
        self.assertEqual(a.ask_with, [a.id, b.id])
        self.win._names_later.clear()
        self.win._tell_names([a, b])
        press("names are right")
        self.assertEqual((a.ask_with, a.flag, a.names_ok), ([], "", True))
        self.win.queue.update(a, swapped=[a.id, b.id])
        with mock.patch.object(self.win, "notify") as notify:
            self.win._tell_names([a, b])
            self.win._tell_names([a, b])
        self.assertEqual(notify.call_count, 1)

    def test_bars_red_when_suspect(self):
        self.win._mark_done(self.win.rip_bar, True)
        self.win._rip_suspect = "Check this disc: 40 read errors"
        self.win._paint_bars()
        for bar in (self.win.rip_bar, self.win.enc_bar):
            self.assertIn("#d23f3f", bar.styleSheet())
            self.assertIn("read errors", bar.toolTip())
        self.win._rip_suspect = ""
        job = SimpleNamespace(id="j1", label="Alien (1979)", status="failed", flag="", ask_with=[])
        self.win._disc = {"stage": "encode", "jobs": ["j1"]}
        self.win._check_suspect_jobs([job])
        self.assertIn("#d23f3f", self.win.enc_bar.styleSheet())
        job.status = "done"
        self.win._check_suspect_jobs([job])
        self.assertIn("#2e9d42", self.win.rip_bar.styleSheet())
        self.assertNotIn("#d23f3f", self.win.enc_bar.styleSheet())
        self.assertNotIn("#2e9d42", self.win.enc_bar.styleSheet())

    def test_bars_red_when_stuck(self):
        import time
        self.win._enc_moved = ("j1", 0.4, time.monotonic() - 3600)
        self.win._stuck = self.win._stuck_why()
        self.win._paint_bars()
        self.assertIn("#d23f3f", self.win.rip_bar.styleSheet())
        self.assertIn("Encoding looks stuck", self.win.enc_bar.toolTip())
        self.win._enc_moved = ("j1", 0.4, time.monotonic())
        self.win._stuck = self.win._stuck_why()
        self.win._paint_bars()
        self.assertNotIn("#d23f3f", self.win.enc_bar.styleSheet())

    def test_pause_button(self):
        import time
        from discrip import proc
        from discrip.jobqueue import RUNNING, Job
        self.addCleanup(proc.resume_by_user)
        self.win.worker.stop()
        self.assertFalse(self.win.pause_btn.isEnabled())                 # nothing to pause
        job = self.win.queue.add(Job("a.mkv", "A.mkv", "p.json", "P", label="E08"))
        self.win.queue.update(job, status=RUNNING)
        self.win.refresh_queue()
        self.assertTrue(self.win.pause_btn.isEnabled())                  # an encode waits
        self.win._enc_moved = ("j1", 0.4, time.monotonic() - 3600)
        self.win.pause_btn.setChecked(True)
        self.assertTrue(proc.user_paused())
        self.assertEqual(self.win.pause_btn.text(), "Resume")
        self.assertIn("paused, press Resume", self.win.enc_label.text())
        self.assertEqual(self.win._stuck_why(), "")                     # paused is not stuck
        before = self.win._enc_moved[2]
        time.sleep(0.2)
        self.win.pause_btn.setChecked(False)
        self.assertFalse(proc.user_paused())
        self.assertEqual(self.win.pause_btn.text(), "Pause")
        self.assertGreater(self.win._enc_moved[2], before)               # the paused time doesn't count

    def test_timeline_and_queue_total(self):
        from types import SimpleNamespace
        from discrip.jobqueue import DONE, RUNNING, Job
        self.win.worker.stop()
        self.win._disc = {"label": "EVA D2", "stage": "scan", "jobs": []}
        self.win._show_timeline()
        self.assertIn("● scan", self.win.timeline_label.text())
        self.win.on_rip_progress(0.1, "Saving")
        self.assertIn("✓ scan", self.win.timeline_label.text())
        self.assertIn("● rip", self.win.timeline_label.text())
        a = self.win.queue.add(Job("a.mkv", "A.mkv", "p.json", "P", label="E08", expected_duration=1400))
        b = self.win.queue.add(Job("b.mkv", "B.mkv", "p.json", "P", label="E09", expected_duration=1400))
        self.win._on_disc_ripped(SimpleNamespace(label="EVA D2", jobs=[a, b]))
        self.assertIn("encode 0/2", self.win.timeline_label.text())
        self.win.queue.update(a, status=RUNNING)
        with mock.patch("time.monotonic", side_effect=[1000.0, 1140.0]):
            self.win.on_encode_progress(a.id, "E08", 0.0, "", 300)
            self.win.on_encode_progress(a.id, "E08", 0.5, "", 140)    # 140 s for half of 1400 s: rate 0.2
        self.assertAlmostEqual(self.win._enc_rate, 0.2)
        self.win.refresh_queue()
        total = self.win.total_label.text()
        self.assertIn("2 encode(s) left", total)
        self.assertIn("done around", total)                           # 140 s left + 1400 s x 0.2
        self.win.queue.update(a, status=DONE)
        self.win.refresh_queue()
        self.assertIn("encode 1/2", self.win.timeline_label.text())
        self.win.queue.update(b, status=DONE)
        self.win.refresh_queue()
        self.assertIn("✓ done", self.win.timeline_label.text())
        self.assertEqual(self.win.total_label.text(), "")

    def test_drop_files_onto_the_window(self):
        from PySide6.QtCore import QMimeData, QUrl
        iso = self.dir / "Film.iso"
        iso.write_bytes(b"x")
        mkv = self.dir / "Some_Film_t00.mkv"
        mkv.write_bytes(b"x")
        disc = self.dir / "DISC"
        (disc / "BDMV").mkdir(parents=True)
        other = self.dir / "notes.txt"
        other.write_text("x")

        def event(path):
            data = QMimeData()
            data.setUrls([QUrl.fromLocalFile(str(path))])
            return mock.Mock(mimeData=lambda: data)
        self.assertEqual(self.win._dropped(event(iso)), ("iso", iso))
        self.assertEqual(self.win._dropped(event(disc)), ("folder", disc))
        self.assertEqual(self.win._dropped(event(mkv)), ("videos", [mkv]))
        self.assertIsNone(self.win._dropped(event(other)))
        with mock.patch.object(self.win, "start_rip") as start:
            self.win.dropEvent(event(iso))
            self.win.dropEvent(event(disc))
        self.assertEqual([c.args[0] for c in start.call_args_list], [f"iso:{iso}", f"file:{disc}"])
        from discrip.gui import mainwindow

        def accept(dlg):
            dlg.name_edits[0].setText("Some Film (2001)")
            return QDialog.Accepted
        with mock.patch.object(mainwindow.AddFilesDialog, "exec", accept):
            self.win.dropEvent(event(mkv))
        job = self.win.queue.jobs[-1]
        self.assertEqual((job.src, Path(job.dst).name, job.delete_raw), (str(mkv), "Some Film (2001).mkv", False))

    def test_add_files_and_folders_to_encode(self):
        from discrip.gui import mainwindow
        folder = self.dir / "old rips"
        (folder / "Season 01").mkdir(parents=True)
        (folder / "The.Matrix.1999.1080p.BluRay.mkv").write_bytes(b"x")
        (folder / "Season 01" / "Matador.S01E02.Title.mkv").write_bytes(b"x")
        (folder / "notes.txt").write_text("x")
        seen = {}

        def accept(dlg):
            seen["rows"] = [(e.kind, e.name) for e in dlg.values()]
            dlg.disc_boxes[0].setCurrentIndex(1)                     # the episode came from a DVD
            dlg.delete_box.setChecked(True)
            return QDialog.Accepted
        with mock.patch.object(mainwindow.AddFilesDialog, "exec", accept):
            self.assertEqual(self.win.add_to_queue([folder]), 2)
        self.assertEqual(seen["rows"], [("episode", "Matador - S01E02 - Title"), ("movie", "The Matrix (1999)")])
        ep, movie = self.win.queue.jobs[-2:]
        self.assertEqual(Path(ep.dst).relative_to(self.win.cfg.paths.series_dir).as_posix(),
                         "Matador/Matador - S01E02 - Title.mkv")
        self.assertEqual(Path(movie.dst).name, "The Matrix (1999).mkv")
        self.assertTrue(ep.delete_raw and movie.delete_raw)
        self.assertEqual(ep.kind, "episode")
        with mock.patch.object(mainwindow.QMessageBox, "information") as told:
            self.assertEqual(self.win.add_to_queue([self.dir / "empty"]), 0)
        told.assert_called_once()

    def test_double_click_plays_a_finished_file(self):
        from discrip.jobqueue import DONE, Job
        out = self.dir / "Done.mkv"
        out.write_bytes(b"x")
        job = self.win.queue.add(Job("r.mkv", str(out), "p.json", "P", label="Done", status=DONE))   # done from
        self.win.refresh_queue()                                   # the start: the encoder never picks it up
        row = next(r for r in range(self.win.queue_table.rowCount())
                   if self.win.queue_table.item(r, 0).data(Qt.UserRole) == job.id)
        with mock.patch.object(self.win, "play_file") as play:
            self.win._play_row(row)
        play.assert_called_once_with(out)

    def test_quit_after_this_rip(self):
        from types import SimpleNamespace
        self.win._quit_after_rip = True
        with mock.patch.object(self.win, "close") as close:
            self.win.on_rip_finished(SimpleNamespace(ripped=[], skipped="", label="X", jobs=[], flagged=""), None)
            self.app.processEvents()
        close.assert_called_once()
        self.assertTrue(self.win._quitting)
        self.win._quitting = False

    def test_close_while_busy_asks(self):
        self.win.worker.current = object()   # pretend an encode is running
        with mock.patch("PySide6.QtWidgets.QMessageBox.exec") as ex, \
                mock.patch("PySide6.QtWidgets.QMessageBox.clickedButton", return_value=None):
            self.assertFalse(self.win.close())  # "Keep open"
            ex.assert_called_once()
        self.win.worker.current = None

    def click(self, label):
        """Patch QMessageBox so its button `label` is clicked; returns the patches' labels seen."""
        from PySide6.QtWidgets import QMessageBox
        seen = []

        def exec_(box):
            seen.extend(b.text() for b in box.buttons())
            box._picked = next(b for b in box.buttons() if b.text() == label)
            return 0
        return seen, mock.patch.object(QMessageBox, "exec", exec_), \
            mock.patch.object(QMessageBox, "clickedButton", lambda box: box._picked)

    def test_update_and_restart_when_you_close(self):
        from discrip import selfupdate
        self.win._self_update = selfupdate.Update("0.12.1", "0.12.2", 1)
        seen, ex, clicked = self.click("Update and restart")
        try:
            with ex, clicked, mock.patch("PySide6.QtWidgets.QApplication.quit"), \
                    mock.patch.object(selfupdate, "apply", return_value=(True, "DiscRip is updated to 0.12.2")) as ap:
                closed = self.win.close()
        finally:
            restart, self.win._update_on_quit = self.win.restart_after, False      # tearDown mustn't update
            self.win._quitting, self.win.restart_after = False, False
        self.assertTrue(closed)
        self.assertEqual(sorted(seen), ["Just close", "Keep open", "Update and restart"])
        ap.assert_called_once()
        self.assertTrue(restart)

    def install_new(self, found, problem="", head="a"):
        from discrip import selfupdate
        from discrip.gui import mainwindow
        self.win._started_on = "a"
        with mock.patch.object(selfupdate, "look", return_value=(found, problem)), \
                mock.patch.object(selfupdate, "head_commit", return_value=head), \
                mock.patch.object(mainwindow.QMessageBox, "information") as info, \
                mock.patch.object(mainwindow.QMessageBox, "warning") as warn, \
                mock.patch.object(self.win, "close") as close:
            self.win.install_new_things()
            end = time.monotonic() + 5
            while self.win._installing_new and time.monotonic() < end:
                self.app.processEvents()
                time.sleep(0.01)
        updating = self.win._update_on_quit
        self.win._update_on_quit = self.win._quitting = False
        return info, warn, close, updating

    def test_restart_waits_for_a_running_job(self):
        win = self.win
        with mock.patch.object(win, "close") as close, mock.patch("discrip.gui.mainwindow.QMessageBox"):
            with mock.patch.object(type(win), "jobs_running", return_value=True):
                win.restart_discrip()
                win._check_update_when_done()
            close.assert_not_called()
            self.assertFalse(win.restart_after)
            with mock.patch.object(type(win), "jobs_running", return_value=False):
                win._check_update_when_done()                     # it's done: now it restarts
                self.app.processEvents()
            close.assert_called_once()
            self.assertTrue(win.restart_after)
        win._quitting = False

    def test_close_and_install_new_things(self):
        from discrip import selfupdate
        new = selfupdate.Update("0.12.1", "0.12.2", 1)
        info, warn, close, updating = self.install_new(new)
        close.assert_called_once()
        self.assertTrue(updating)
        info, warn, close, updating = self.install_new(None)               # nothing new
        self.assertIn("nothing new", info.call_args[0][2])
        close.assert_not_called()
        info, warn, close, updating = self.install_new(None, head="b")     # the folder is newer already
        close.assert_called_once()
        info, warn, close, updating = self.install_new(None, "GitHub couldn't be reached")
        warn.assert_called_once()
        close.assert_not_called()
        self.win.worker.current = object()                                 # an encode is running: afterwards
        info, warn, close, updating = self.install_new(new)
        close.assert_not_called()
        self.assertTrue(self.win._update_when_done)
        self.win.worker.current, self.win._update_when_done = None, False

    def test_just_close_does_not_update(self):
        from discrip import selfupdate
        self.win._self_update = selfupdate.Update("0.12.1", "0.12.2", 1)
        seen, ex, clicked = self.click("Just close")
        with ex, clicked, mock.patch("PySide6.QtWidgets.QApplication.quit"), \
                mock.patch.object(selfupdate, "apply") as ap:
            self.assertTrue(self.win.close())
        ap.assert_not_called()
        self.assertFalse(self.win.restart_after)
        self.win._quitting = False

    def test_busy_offers_update_too(self):
        from discrip import selfupdate
        self.win._self_update = selfupdate.Update("0.12.1", "0.12.2", 1)
        self.win.worker.current = object()   # an encode is running
        seen, ex, clicked = self.click("Keep open")
        with ex, clicked:
            self.assertFalse(self.win.close())
        self.assertIn("Cancel jobs, update and restart", seen)
        self.assertIn("Update and restart when everything is done", seen)
        self.win.worker.current = None

    def test_update_when_everything_is_done(self):
        from discrip import selfupdate
        self.win._self_update = selfupdate.Update("0.12.1", "0.12.2", 1)
        self.win.worker.current = object()   # an encode is running
        seen, ex, clicked = self.click("Update and restart when everything is done")
        with ex, clicked:
            self.assertFalse(self.win.close())                 # stays open and carries on
        self.assertTrue(self.win._update_when_done)
        waiting = SimpleNamespace(status="pending")
        self.win.worker.current = None
        with mock.patch.object(self.win, "close") as close, \
                mock.patch.object(self.win, "queue", SimpleNamespace(jobs=[waiting])):
            self.win._check_update_when_done()                 # one encode still waits
            close.assert_not_called()
            waiting.status = "done"
            self.win._check_update_when_done()
            self.app.processEvents()
            close.assert_called_once()
        self.assertTrue(self.win._update_on_quit)
        self.win._update_on_quit, self.win._quitting = False, False

    def test_update_can_wait_for_the_rip(self):
        from discrip import selfupdate
        win = self.win
        win.resize(1400, 900)                                      # room for all the words
        win._self_update = selfupdate.Update("0.12.1", "0.12.2", 1)
        waiting = SimpleNamespace(status="pending")
        busy = mock.patch.object(type(win), "busy", return_value=True)
        with mock.patch.object(win, "queue", SimpleNamespace(jobs=[waiting])), \
                mock.patch.object(win, "close") as close:
            seen, ex, clicked = self.click("When the rip is done")
            with busy, ex, clicked:
                win._version_clicked()
                self.assertIn("When everything is done", seen)
                self.assertIn("updates when the rip is done", win.version_btn.text())
                win._check_update_when_done()                      # still ripping
            seen, ex, clicked = self.click("Don't update")         # called off ...
            with busy, ex, clicked:
                win._version_clicked()
            win._check_update_when_done()
            self.app.processEvents()
            close.assert_not_called()
            _, ex, clicked = self.click("When the rip is done")    # ... and asked for again
            with busy, ex, clicked:
                win._version_clicked()
            win._finishing_rip = True                              # its messages come first
            win._check_update_when_done()
            self.assertFalse(win._quitting)
            win._finishing_rip = False
            win._check_update_when_done()                          # the rip is over; an encode still waits
            self.app.processEvents()
            close.assert_called_once()
        self.assertTrue(win._update_on_quit)
        win._update_on_quit, win._quitting = False, False

    def test_no_update_no_question(self):
        self.win._self_update = None
        with mock.patch("PySide6.QtWidgets.QMessageBox.exec") as ex, \
                mock.patch("PySide6.QtWidgets.QApplication.quit"):
            self.assertTrue(self.win.close())
        ex.assert_not_called()
        self.win._quitting = False


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class EditionsDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_click_the_versions_and_their_places(self):
        from discrip.gui.dialogs import EditionsDialog
        from tests.helpers import make_title
        t1, t2 = make_title(1, 7000), make_title(2, 8000)
        d = EditionsDialog("Alien (1979)", [t1, t2], {1: "Standard Cut", 2: "Final Cut"})
        (_, c1, e1, p1), (_, c2, e2, p2) = d.rows
        self.assertEqual((c1.currentText(), e1.isEnabled()), ("Standard Cut", False))
        self.assertEqual((c2.currentText(), e2.text()), (EditionsDialog.OTHER, "Final Cut"))   # typed name
        c1.setCurrentText("Director's Cut")
        p1.setValue(2)
        p2.setValue(1)
        self.assertEqual(d.answer(), {1: ("Director's Cut", 2), 2: ("Final Cut", 1)})
        e2.setText("")
        self.assertFalse(d.bb.button(d.bb.StandardButton.Ok).isEnabled())    # "Another name" needs a name


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class SplitCountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_split_a_title_into_four(self):
        from discrip import series
        from discrip.gui.dialogs import EpisodeReviewDialog
        from tests.helpers import make_title
        plans = [series.EpisodePlan(make_title(i, 5000 if i == 1 else 1300, chapters=6), True, 1, 1 + i)
                 for i in range(3)]
        d = EpisodeReviewDialog(plans, "Show", "{show} - S{season:02d}E{episode:02d}", 1)
        d.tree.setCurrentItem(d.tree.topLevelItem(1))
        d.tree.topLevelItem(1).setSelected(True)
        self.assertEqual((d.split_btn.text(), d.split_count.value(), d.split_count.maximum()), ("Split into", 2, 6))
        d.split_count.setValue(4)
        d._split()
        self.assertEqual([p.episode for p in d.plans], [1, 2, 3, 4, 5, 6])
        self.assertEqual(sum(getattr(p, "split_from", None) is not None for p in d.plans), 4)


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
