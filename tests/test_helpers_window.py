"""Stay on top, the small window, while you were away, the next disc, Copy disc info, quiet at night, missing tools."""

import unittest
from types import SimpleNamespace as NS
from unittest import mock

from discrip import power, sounds
from discrip.jobqueue import DONE, FAILED, Job
from discrip.robot import DRIVE_LOADING, Drive
from discrip.series import Session
from tests.test_window_fit import WindowFitTests as _Window


def _job(label, status=DONE, start="2026-12-29 01:00:00", end="2026-12-29 02:05:00", **kw):
    return Job(label, f"/m/{label}.mkv", "p", "n", label=label, status=status, started=start, finished=end, **kw)


class PlainTests(unittest.TestCase):
    def test_quiet(self):
        cfg = NS(behavior=NS(quiet_from="22:00", quiet_to="8", sound_when_done=True))
        for now, quiet in (("21:59", False), ("22:00", True), ("03:00", True), ("08:00", False)):
            self.assertEqual(sounds.quiet_now(cfg, now), quiet, now)
        cfg.behavior.quiet_to = ""
        self.assertFalse(sounds.quiet_now(cfg, "23:00"))
        cfg.behavior.quiet_from, cfg.behavior.quiet_to = "13:00", "14:30"
        self.assertTrue(sounds.quiet_now(cfg, "14:00"))
        self.assertFalse(sounds.quiet_now(cfg, "15:00"))

    def test_took(self):
        from discrip.gui.queueinfo import took
        self.assertEqual(took(_job("a")), "1 h 5 min")
        self.assertEqual(took(_job("a", end="2026-12-29 01:18:00")), "18 min")
        self.assertEqual(took(_job("a", status=FAILED)), "")

    def test_costs(self):
        from discrip.setupcheck import missing_costs
        self.assertEqual(missing_costs(NS(mkvmerge=1, subtitleedit=1), vlc="v", tesseract="t"), [])
        self.assertEqual([n for n, _ in missing_costs(NS(mkvmerge=1, subtitleedit=1), vlc="v", tesseract="")], ["Tesseract"])

    def test_next_disc(self):
        from discrip.gui.helpers import next_disc_text
        s = Session("Lost", 1, box_discs=3, discs={"a": {"disc": 1}, "b": {"disc": 2}})
        self.assertEqual(next_disc_text(s), "Next: Lost S1, disc 3")
        s.discs["c"] = {"disc": 3}
        self.assertEqual(next_disc_text(s), "")
        self.assertEqual(next_disc_text(Session("Lost", 1, next_episode=9)), "Next: Lost S1, the disc with episode 9")
        self.assertEqual(next_disc_text(None), "")

    def test_away_lines(self):
        from discrip.gui.helpers import away_lines
        jobs = [_job("old", end="2026-12-28 10:00:00"), _job("new"), _job("bad", FAILED, error="no picture")]
        self.assertEqual(away_lines(jobs, "2026-12-29 00:00:00"), [("Finished", ["new"]), ("Failed", ["bad: no picture"])])


class HelperTests(_Window):
    def test_on_top_and_small(self):
        from PySide6.QtCore import Qt
        win = self.open()
        win.on_top_btn.setChecked(True)
        self.assertTrue(win.windowFlags() & Qt.WindowStaysOnTopHint)
        self.assertTrue(win.isVisible())
        self.assertIn("stay_on_top = true", win.cfg.source.read_text())
        win.rip_label.setText("Ripping <b>Lost</b>")
        win.rip_bar.setRange(0, 1000)
        win.rip_bar.setValue(400)
        win.small_btn.click()
        self.assertFalse(win.isVisible())
        self.assertEqual(win._small.rows[0][2].text(), "Ripping Lost")
        self.assertEqual(win._small.rows[0][3].value(), 400)
        win._small.close()
        self.assertTrue(win.isVisible())
        win.on_top_btn.setChecked(False)
        self.assertFalse(win.windowFlags() & Qt.WindowStaysOnTopHint)
        self.close(win)

    def test_away(self):
        win = self.open()
        win.queue.jobs.append(_job("Alien", end="2099-01-01 00:00:00"))
        with mock.patch.object(power, "idle_seconds", return_value=3 * 3600), \
                mock.patch.object(win, "show_away") as show:
            win._check_away(win.queue.jobs)
            show.assert_not_called()
            power.idle_seconds.return_value = 2
            win._check_away(win.queue.jobs)
            win._check_away(win.queue.jobs)
            show.assert_called_once()
        d = win.show_away("2098-01-01 00:00:00", win.queue.jobs)
        self.assertFalse(d.isModal())
        d.close()
        self.assertIsNone(win.show_away("2099-06-01 00:00:00", win.queue.jobs))
        self.close(win)

    def test_next_disc_goes_away_by_itself(self):
        win = self.open()
        store = win._store()
        s = store.start("Lost", 1)
        s.box_discs, s.discs = 3, {"a": {"disc": 1, "episodes": [1]}}
        store.save(s)
        win._next_disc_ripped(NS(ripped=[1], jobs=[NS(kind="episode")], last_disc=False))
        win._show_next_disc(True)                           # the ripped disc is still in
        self.assertFalse(win.next_disc_label.isVisibleTo(win))
        win._show_next_disc(False)
        self.assertTrue(win.next_disc_label.isVisibleTo(win))
        self.assertEqual(win.next_disc_label.text(), "Next: Lost S1, disc 2")
        with mock.patch.object(win, "poll_drives"):
            win.on_drives([Drive(0, DRIVE_LOADING, 0, "Drive", "", "D:")])
        self.assertFalse(win.next_disc_label.isVisibleTo(win))
        win._show_next_disc(False)
        self.assertFalse(win.next_disc_label.isVisibleTo(win))
        self.close(win)

    def test_copy(self):
        win = self.open()
        log_file = win.cfg.state_dir / "discrip.log"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text("2026-12-29 08:00:00,000 INFO old\n2026-12-29 09:00:01,000 INFO scanning\n  more\n")
        win._disc = {"label": "LOST_S1", "name": "Lost", "since": "2026-12-29 09:00:00"}
        win.copy_disc_info()
        text = self.app.clipboard().text()
        self.assertIn("LOST_S1", text)
        self.assertIn("scanning\n  more", text)
        self.assertNotIn("INFO old", text)
        self.close(win)

    def test_missing_tools_box(self):
        win = self.open()
        win.setup_missing = []
        with mock.patch("discrip.setupcheck.missing_costs", return_value=[("VLC", "files aren't test-played")]):
            win._report_tools()
            self.assertTrue(win.setup_box.isVisibleTo(win))
            self.assertIn("test-played", win.setup_label.text())
            win.setup_hide_btn.click()
            self.assertFalse(win.setup_box.isVisibleTo(win))
        self.close(win)


for _name in [n for n in dir(_Window) if n.startswith("test_")]:
    setattr(HelperTests, _name, None)
del _name, _Window


if __name__ == "__main__":
    unittest.main()
