"""Start a series: a disc that starts by itself gives the same questions and files as one you press Rip for."""

import json
import os
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from discrip import pipeline, series
from tests import test_newdisc
from tests.test_gui import HAVE_QT

if HAVE_QT:
    from PySide6.QtWidgets import QMessageBox
from tests.test_pipeline import SERIES_DISC, Base, ScriptedUI, ep

DISC_2 = {"name": "Matador", "volume": "MATADOR_D2", "titles": [
    ep("Ep E", 50, "00001.mpls", "10,11"), ep("Ep F", 47, "00002.mpls", "20,21"), ep("Ep G", 53, "00003.mpls", "30,31")]}


class SeriesOnlyTests(Base):
    def rip(self, ui, **kw):
        return pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(source="disc:0", **kw), ui)

    def start(self, answer, disc=None, **kw):
        """Rip as Start a series does, answering the "not the same series" question; what it asked."""
        ui, asked = ScriptedUI(confirm=True, **kw), []
        ui.ask_other_disc = lambda *a: asked.append(a) or answer
        if disc:
            self.use_disc(disc)
        return self.rip(ui, series_only=True, mode="series"), asked, ui

    def active(self):
        return series.SessionStore(self.cfg.state_dir).active()

    def test_a_film_is_asked_about(self):
        series.SessionStore(self.cfg.state_dir).start("Matador", 1, 5)
        r, asked, _ = self.start("back")                  # the stand-in drive holds The Matrix
        self.assertEqual(len(asked), 1)
        self.assertIn("film", asked[0][0])
        self.assertEqual(asked[0][1], "Matador")
        self.assertTrue(r.send_back)
        self.assertEqual(r.ripped, [])
        self.assertFalse(self.start(None)[0].ripped)      # nobody answered: not ripped
        r, _, _ = self.start("new")
        self.assertEqual((r.mode, len(r.ripped)), ("movie", 1))
        self.assertEqual((self.active().show, self.active().next_episode), ("Matador", 5))    # goes on after the film

    def test_another_series_is_asked_about(self):
        store = series.SessionStore(self.cfg.state_dir)
        store.start("Matador", 1, 5)
        other = {**DISC_2, "name": "Lost", "volume": "LOST_S1_D1"}
        r, asked, _ = self.start("back", other)
        self.assertEqual(asked, [("the series 'Lost'", "Matador", False)])
        self.assertTrue(r.send_back)
        self.assertEqual(self.active().show, "Matador")
        r, _, ui = self.start("new", other)
        self.assertEqual((self.active().show, len(r.ripped)), ("Lost", 3))
        self.assertFalse([q for k, q in ui.asked if k == "confirm" and "Continue" in q])      # not asked twice
        self.assertEqual(store.start("Matador", 1).next_episode, 5)                            # kept for later

    def test_the_first_guess_is_the_next_disc(self):
        store = series.SessionStore(self.cfg.state_dir)
        for season, discs in ((1, (1, 2, 3)), (2, (1,))):              # season 1 had 4 episodes a disc
            s = store.start("Matador", season)
            for n in discs:
                s.record_disc(f"k{season}{n}", f"MATADOR_S{season}_D{n}", list(range(n * 4 - 3, n * 4 + 1)))
            store.save(s)
        ui = ScriptedUI(confirm=True)
        self.use_disc({**DISC_2, "volume": "MATADOR_S2_D3"})
        self.rip(ui, series_only=True, in_turn=True)
        self.assertIn(("review", ["S02E05", "S02E06", "S02E07"]), ui.asked)      # not a guess at disc 3's: E09

    def test_after_a_finished_season_comes_the_next_one(self):
        ui = ScriptedUI(confirm=True, text={})
        self.use_disc({**DISC_2, "volume": "DISC_1"})
        self.rip(ui, series_only=True, in_turn=True, follows=("Matador", 1))
        self.assertEqual((self.active().show, self.active().season), ("Matador", 2))
        self.assertIn(("review", ["S02E01", "S02E02", "S02E03"]), ui.asked)
        self.assertIn(("text", "Show name"), ui.asked)                            # still asked, as with Rip

    LONG = {"name": "", "titles": [{**ep("Long", 0, "00001.mpls", "10,11"), "duration": "1:35:00"}]}

    def test_only_a_disc_without_a_name_can_be_the_series_after_all(self):
        series.SessionStore(self.cfg.state_dir).start("Matador", 1, 5)
        r, asked, _ = self.start("same", {**self.LONG, "volume": "THE_MATRIX"})
        self.assertEqual([a[2] for a in asked], [False])
        self.assertTrue(r.send_back)                                     # its own text says The Matrix
        r, asked, ui = self.start("same", {**self.LONG, "volume": "DVD_VIDEO"})
        self.assertEqual([a[2] for a in asked], [True])
        self.assertFalse([q for k, q in ui.asked if k == "confirm" and "Continue" in q])
        self.assertEqual((r.mode, self.active().show), ("series", "Matador"))

    def test_which_names_say_nothing(self):
        for label in ("", "DISC_2", "DVD_VIDEO", "S1_D3", "G51_52495D2", "LOGICAL_VOLUME_ID", "BLU-RAY"):
            self.assertTrue(pipeline._unnamed(SimpleNamespace(db=None, label=label)), label)
        for label in ("THE_MATRIX", "LOST_S1_D1", "HEAT", "UP_DISC", "300", "1917", "Matador"):
            self.assertFalse(pipeline._unnamed(SimpleNamespace(db=None, label=label)), label)

    def test_a_disc_of_the_series_is_not_asked_about(self):
        series.SessionStore(self.cfg.state_dir).start("Matador", 1, 5)
        for volume in ("MATADOR_S1_D2", "MATADOR_D3", "DISC_4"):
            _, asked, _ = self.start("back", {**DISC_2, "volume": volume})
            self.assertEqual(asked, [], volume)

    def test_same_questions_and_files_as_pressing_rip(self):
        def both_discs(series_only):
            ui = ScriptedUI(text={"Show name": "Matador", "Season number": "1"}, confirm=True)
            names = []
            for disc in (SERIES_DISC, DISC_2):
                self.use_disc(disc)
                r = self.rip(ui, series_only=series_only)
                self.assertFalse(r.skipped)
                names.append([p.name for p in r.ripped])
            s = series.SessionStore(self.cfg.state_dir).active()
            return ui.asked, names, s.next_episode, [d.get("episodes") for d in s.discs.values()]
        pressed = both_discs(False)
        self.tearDown()                                    # the same two discs, on a PC that never saw them
        self.setUp()
        by_itself = both_discs(True)
        self.assertEqual(by_itself, pressed)
        self.assertEqual(pressed[2], 8)
        self.assertTrue(pressed[0])


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class SeriesButtonTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: test_newdisc.NewDiscTests.setUpClass.__func__(cls))
    setUp = test_newdisc.NewDiscTests.setUp
    tearDown = test_newdisc.NewDiscTests.tearDown
    wait = test_newdisc.NewDiscTests.wait
    scans = test_newdisc.NewDiscTests.scans
    rips = test_newdisc.NewDiscTests.rips
    put_in = test_newdisc.NewDiscTests.put_in
    settle = test_newdisc.NewDiscTests.settle

    def take_out(self):
        self.win._disc_event(False, [self.letter])

    def use(self, disc):
        p = self.dir / "disc.json"
        p.write_text(json.dumps(disc))
        os.environ["FAKE_MAKEMKV_DISC"] = str(p)
        self.addCleanup(os.environ.pop, "FAKE_MAKEMKV_DISC", None)

    def test_swap_discs_and_each_one_asks_and_rips(self):
        win, asked = self.win, []

        def answer(req):
            asked.append((req.kind, req.args[0] if req.kind != "review" else [p.code for p in req.args[0] if p.include]))
            req.result = {"review": True, "confirm": True, "text": req.args[-1] if req.kind == "text" else None,
                          "languages": []}.get(req.kind)
            req.done.set()
        win.bridge.request.disconnect()
        win.bridge.request.connect(answer)
        self.use({**SERIES_DISC, "volume": "MATADOR_S1_D1"})
        win.series_btn.click()                                    # disc 1 is in: it starts at once
        self.wait(lambda: win.rip_thread is None and "Ripped 4" in win.rip_label.text())
        self.assertEqual(win.series_btn.text(), "Stop the series")
        first = list(asked)
        self.assertIn(("review", ["S01E01", "S01E02", "S01E03", "S01E04"]), first)

        self.put_in()                                             # Windows announces the ripped disc again
        self.settle()
        self.assertIsNone(win.rip_thread)
        self.assertEqual(asked, first)

        self.take_out()
        self.use({**DISC_2, "volume": "MATADOR_S1_D2"})
        self.put_in()                                             # disc 2: nothing pressed
        self.wait(lambda: win.rip_thread is None and "Ripped 3" in win.rip_label.text())
        self.assertIn(("review", ["S01E05", "S01E06", "S01E07"]), asked[len(first):])

        win.series_btn.click()                                    # stopped: a new disc is only scanned
        self.take_out()
        ripped = len(self.rips())
        self.put_in()
        self.wait(lambda: (win._disc or {}).get("ready"))
        self.assertEqual(len(self.rips()), ripped)

    def reopen(self, updated=True):
        """Close DiscRip and open it again; what the first look at the drive started."""
        from discrip.gui.mainwindow import MainWindow
        self.wait(lambda: not self.win._polling)
        with mock.patch("PySide6.QtWidgets.QApplication.quit"):
            self.win.restart_after = updated
            self.win.shutdown()
        self.win.deleteLater()
        with mock.patch.object(MainWindow, "start_rip") as start:
            self.win = MainWindow(self.cfg)
            self.wait(lambda: "THE_MATRIX" in self.win.drive_status.text())
        return start.call_args_list

    def test_an_update_between_two_discs_keeps_the_series_on(self):
        win = self.win
        with mock.patch.object(win, "start_rip"):
            win.series_btn.click()
        win._disc_done, win._series_follows = "ripped", ("Matador", 1)
        self.assertEqual(self.reopen(), [])                       # the ripped disc is still in: not again
        win = self.win
        self.assertTrue(win.series_on)
        self.assertEqual(win._series_follows, ("Matador", 1))
        win._disc_done = ""                                       # it came out, and one went in while DiscRip was closed
        self.assertEqual(self.reopen(), [mock.call(series_only=True)])
        self.assertEqual(self.reopen(updated=False), [])          # you closed DiscRip yourself: off
        self.assertFalse(self.win.series_on)

    def test_questions_stay_in_front_only_while_the_series_is_on(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        from discrip.gui.bridge import Request
        from discrip.gui import seriesrun
        win, top = self.win, []

        def no():
            box = QApplication.activeModalWidget()          # both are kept: Qt deletes them during the click
            button = box.button(QMessageBox.No)
            button.click()

        def ask():
            req = Request("confirm", ("Rip it?", True))
            QTimer.singleShot(1500, no)
            win.on_request(req)
            self.assertTrue(req.done.is_set())
        with mock.patch.object(seriesrun, "keep_on_top", lambda w, on: top.append((w.text(), on))), \
                mock.patch.object(seriesrun.sys, "platform", "win32"), mock.patch.object(win, "start_rip"):
            ask()
            self.assertEqual(top, [])
            win.series_btn.setChecked(True)
            ask()
            self.assertGreaterEqual(len(top), 2)                  # at once, and again a second later
            self.assertEqual(set(top), {("Rip it?", True)})
            count = len(top)
            self.settle(1.3)
            self.assertEqual(len(top), count)                     # answered: nothing is kept on top any more

    def test_the_next_disc_can_wait_for_the_update(self):
        from discrip import selfupdate
        win = self.win
        with mock.patch.object(win, "start_rip") as start, mock.patch.object(win, "look_for_update") as look, \
                mock.patch.object(win, "close") as close:
            win.series_btn.setChecked(True)
            win._disc_done = "ripped"
            start.reset_mock()
            win.wait_box.setChecked(True)
            look.assert_called_once_with(asked=True)
            self.take_out()
            win._disc_done = ""
            self.put_in()                                         # only scanned
            self.wait(lambda: (win._disc or {}).get("ready"))
            self.assertIn("after the next update", win.rip_label.text())
            start.assert_not_called()
            win._wait_tick()
            close.assert_not_called()                             # no newer DiscRip yet
            win._self_update = selfupdate.Update("0.12.5", "0.12.6", 1)
            with mock.patch.object(type(win), "busy", return_value=True):
                win._wait_tick()
            self.app.processEvents()
            close.assert_not_called()                             # not in the middle of a rip
            for status in ("pending", "running"):
                with mock.patch.object(win, "queue", SimpleNamespace(jobs=[SimpleNamespace(status=status)])):
                    win._wait_tick()
            checked = threading.Event()
            check = threading.Thread(target=checked.wait, name="episode-check")
            check.start()
            win._wait_tick()
            checked.set()
            check.join()
            self.app.processEvents()
            close.assert_not_called()                             # ... nor before the disc is encoded and checked
            self.assertFalse(win._quitting)
            win._wait_tick()
            self.app.processEvents()
            close.assert_called_once()
            self.assertTrue(win._update_on_quit and win._quitting)
            start.assert_not_called()
        win._quitting = False
        with mock.patch.object(selfupdate, "apply", return_value=(True, "updated")) as apply:
            self.assertEqual(self.reopen(), [mock.call(series_only=True)])     # the disc that waited starts
        apply.assert_called_once()
        self.assertTrue(self.win.series_on)
        self.assertFalse(self.win.series_waits)

    def test_unticking_starts_the_disc_and_a_plain_restart_keeps_the_tick(self):
        win = self.win
        with mock.patch.object(win, "start_rip"), mock.patch.object(win, "look_for_update"):
            win.series_btn.setChecked(True)
            win.wait_box.setChecked(True)
        with mock.patch("discrip.gui.mainwindow.MainWindow.look_for_update"):
            self.assertEqual(self.reopen(), [])
        win = self.win
        self.assertTrue(win.series_waits)
        with mock.patch.object(win, "start_rip") as start:
            win.wait_box.setChecked(False)
            start.assert_called_once_with(series_only=True)
            win.wait_box.setChecked(True)
            start.reset_mock()
            win.series_btn.setChecked(False)
            start.assert_not_called()
            self.assertTrue(win.wait_box.isChecked())              # the box is there without a series too
            win.series_btn.setChecked(True)                        # pressed with the disc in: that one doesn't wait
            start.assert_called_once_with(series_only=True)

    def test_the_box_is_there_without_a_series(self):
        from discrip import selfupdate
        win = self.win
        self.assertTrue(win.wait_box.isHidden())                   # (tests run as the built program: it can't update)
        with mock.patch.object(selfupdate, "source_dir", return_value=self.dir), \
                mock.patch("discrip.gui.mainwindow.MainWindow.look_for_update"):
            self.assertEqual(self.reopen(), [])
        win = self.win
        self.assertFalse(win.wait_box.isHidden())
        with mock.patch.object(win, "close") as close, mock.patch.object(win, "look_for_update") as look:
            win.wait_box.setChecked(True)
            look.assert_called_once_with(asked=True)
            win._self_update = selfupdate.Update("0.8.3", "0.8.4", 1)
            with mock.patch.object(win, "queue", SimpleNamespace(jobs=[SimpleNamespace(status="pending")])):
                win._wait_tick()
            win.shutdown_box.setChecked(True)                      # the PC is to shut down: no restart before that
            win._wait_tick()
            self.app.processEvents()
            close.assert_not_called()
            win.shutdown_box.setChecked(False)
            win._wait_tick()
            self.app.processEvents()
            close.assert_called_once()
        win._quitting = False
        with mock.patch.object(selfupdate, "apply", return_value=(True, "updated")):
            self.assertEqual(self.reopen(), [])
        self.assertFalse(self.win.series_on or self.win.wait_box.isChecked())

    def test_the_tick_alone_is_kept_over_a_plain_restart(self):
        with mock.patch("discrip.gui.mainwindow.MainWindow.look_for_update"):
            self.win.wait_box.setChecked(True)
            self.assertEqual(self.reopen(), [])
            self.assertTrue(self.win.wait_box.isChecked())
            self.assertFalse(self.win.series_on)
            self.win.wait_box.setChecked(False)

    def click_on_question(self, button, series=True):
        """The Matador disc goes in; the first question is answered with `button`."""
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QDialogButtonBox
        win, seen = self.win, []
        self.use({**SERIES_DISC, "volume": "MATADOR_S1_D1"})
        timer = QTimer()

        def look():
            box = QApplication.activeModalWidget()
            if box is not None and not seen:
                seen.append(type(box).__name__)
                box.findChild(QDialogButtonBox).button(button).click()
        timer.timeout.connect(look)
        timer.start(100)
        win.series_btn.setChecked(True) if series else win.start_rip()
        self.wait(lambda: seen and win.rip_thread is None)
        timer.stop()
        return seen[0]

    def test_cancel_in_a_question_stops_the_series_and_the_disc(self):
        from PySide6.QtWidgets import QDialogButtonBox
        self.click_on_question(QDialogButtonBox.Cancel)
        self.assertFalse(self.win.series_on)
        self.assertEqual(self.rips(), [])
        self.assertIn("cancelled", self.win.rip_label.text())
        self.assertEqual(self.win.series_btn.text(), "Start a series")

    def test_cancel_in_every_kind_of_question(self):
        from discrip.gui import mainwindow as mw
        from discrip.gui.bridge import Request
        win = self.win
        for kind, args, name in (("languages", ("Which?", [], []), "ExtraLanguageDialog"),
                                 ("review", ([], "X", "", 1, None), "EpisodeReviewDialog"),
                                 ("titles", ([], ""), "TitlePickerDialog"), ("tracks", ("t", []), "TrackPickerDialog")):
            for early in (True, False):
                with self.subTest(kind=kind, early=early), mock.patch.object(win, "start_rip"), \
                        mock.patch.object(mw, name) as dialog:
                    dialog.return_value.exec.return_value = 0
                    win.stop.clear()
                    win.series_btn.setChecked(True)
                    req = Request(kind, args, early=early)
                    win.on_request(req)
                    self.assertTrue(req.cancelled and req.done.is_set())
                    self.assertFalse(win.series_on)
                    self.assertEqual(win.stop.is_set(), early)
        win.stop.clear()

    def test_no_is_an_answer_and_cancel_is_beside_it_only_in_a_series(self):
        from discrip.gui.bridge import Request
        win = self.win
        for on in (True, False):
            with mock.patch.object(win, "start_rip"), \
                    mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No) as question:
                win.series_btn.setChecked(on)
                req = Request("confirm", ("Rip it?", True), early=True)
                win.on_request(req)
                self.assertIs(req.result, False)
                self.assertFalse(req.cancelled)
                self.assertEqual(win.series_on, on)
                self.assertEqual(bool(question.call_args.args[3] & QMessageBox.Cancel), on)

    def press(self, wanted):
        """Answer the box with the button that starts with `wanted`."""
        def ex(box):
            self.texts = (box.text(), box.informativeText(), [b.text() for b in box.buttons()])
            self.pick = next(b for b in box.buttons() if b.text().startswith(wanted))
        for name, new in (("exec", ex), ("clickedButton", lambda box: self.pick)):
            p = mock.patch.object(QMessageBox, name, new)
            p.start()
            self.addCleanup(p.stop)

    def test_a_film_asks_and_goes_back_to_the_series(self):
        win = self.win
        win._store().start("Matador", 1, 5)
        self.press("Back to Matador")
        win.series_btn.click()                                    # The Matrix is in the drive
        self.wait(lambda: win.rip_thread is None and "Put the next disc of Matador in" in win.rip_label.text())
        self.assertIn("film", self.texts[0])
        self.assertIn("finish it", self.texts[1])
        self.assertEqual(sorted(self.texts[2]), ["Back to Matador", "Start something new"])
        self.assertEqual(self.rips(), [])
        self.assertIn("episode 5", win._next_disc)
        self.assertTrue(win.series_on)

    def test_a_film_can_be_started(self):
        win = self.win
        win._store().start("Matador", 1, 5)
        self.press("Start something new")
        win.series_btn.click()
        self.wait(lambda: win.rip_thread is None and "Ripped 1" in win.rip_label.text())
        self.assertEqual(win._store().active().next_episode, 5)

    def test_a_disc_sent_back_does_not_ask_again_until_it_goes_in_again(self):
        win = self.win
        self.press("Back to")
        win.series_btn.setChecked(True)
        self.wait(lambda: win.rip_thread is None and "Put the next disc" in win.rip_label.text())
        with mock.patch.object(win, "start_rip") as start:
            self.put_in()
            self.settle()
            start.assert_not_called()
            self.take_out()
            self.put_in()
            self.wait(lambda: start.called)
        start.assert_called_with(series_only=True)
