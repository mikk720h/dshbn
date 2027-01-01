"""Pause and Cancel for ripping, encoding or both."""

import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from discrip import proc
from discrip.jobqueue import CANCELLED, DONE, FAILED, PENDING, RUNNING, EncodeWorker, Job
from tests import test_gui, test_pipeline

COUNTER = "import time\nfor i in range(400):\n    print(i, flush=True)\n    time.sleep(0.05)"


class Sides(unittest.TestCase):
    def setUp(self):
        self.addCleanup(proc.terminate_matching, "fake-")
        self.addCleanup(proc.resume_by_user)
        self.addCleanup(proc._for_rip.update, rips=0)

    def start(self, marker, thread="rip"):
        lines = []
        threading.Thread(target=lambda: proc.stream([sys.executable, "-c", COUNTER, marker], lines.append, check=False),
                         name=thread, daemon=True).start()
        end = time.monotonic() + 10
        while not lines and time.monotonic() < end:
            time.sleep(0.02)
        return lines

    def moves(self, lines):
        time.sleep(0.2)
        before = len(lines)
        time.sleep(0.6)
        return len(lines) - before > 1

    def test_one_side_stands_still_and_the_other_goes_on(self):
        rip, enc = self.start("fake-makemkvcon"), self.start("fake-handbrake")
        proc.pause_by_user(proc.RIP)
        self.assertFalse(self.moves(rip))
        self.assertTrue(self.moves(enc))
        proc.pause_by_user(proc.ENCODE)
        self.assertFalse(self.moves(enc))
        proc.resume_by_user(proc.RIP)
        self.assertTrue(self.moves(rip))
        self.assertFalse(self.moves(enc))
        self.assertEqual([proc.user_paused(s) for s in proc.SIDES], [False, True])
        proc.resume_by_user()
        self.assertTrue(self.moves(enc))

    def test_an_encode_that_waits_for_the_disc_goes_on_while_the_rip_is_paused(self):
        enc = self.start("fake-handbrake")
        self.assertEqual(proc.rip_begins(), 1)
        self.assertFalse(self.moves(enc))
        proc.pause_by_user(proc.RIP)
        self.assertTrue(self.moves(enc))
        proc.resume_by_user(proc.RIP)
        self.assertFalse(self.moves(enc))                # the disc goes first again
        proc.pause_by_user()                             # both: it doesn't slip through
        self.assertFalse(self.moves(enc))
        proc.resume_by_user(proc.ENCODE)
        self.assertTrue(self.moves(enc))                 # the rip is still paused
        proc.resume_by_user()
        proc.rip_ends()
        self.assertTrue(self.moves(enc))

    def test_mkvmerge_counts_for_who_started_it(self):
        cut, join = self.start("fake-mkvmerge"), self.start("fake-mkvmerge", thread="encode-check")
        proc.pause_by_user(proc.RIP)
        self.assertFalse(self.moves(cut))
        self.assertTrue(self.moves(join))
        proc.resume_by_user()
        self.assertEqual(proc.terminate_side(proc.RIP), 1)           # Cancel ripping leaves the finished file alone
        self.assertTrue(self.moves(join))


class CancelEncoding(test_pipeline.Base):
    raw, job, _wait = (getattr(test_pipeline.WorkerTests, n) for n in ("raw", "job", "_wait"))

    def worker(self):
        w = EncodeWorker(self.queue, self.cfg, self.tools, on_finished=self.told.append)
        self.addCleanup(w.join, 30)
        self.addCleanup(w.stop)
        w.start()
        return w

    def setUp(self):
        super().setUp()
        self.told = []
        for patch in (mock.patch.dict(os.environ, {"FAKE_HB_SLOW": "3"}),):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_running_one_stops_and_the_next_one_goes_on(self):
        a, b = (self.queue.add(self.job(self.raw())) for _ in range(2))
        w = self.worker()
        self.assertTrue(self._wait(lambda: any("fake_handbrake" in " ".join(map(str, p.args)) for p in list(proc._active))))
        self.assertEqual(w.cancel([a]), 1)
        self.assertTrue(self._wait(lambda: a.cancelled))
        self.assertTrue(os.path.isfile(a.src))                        # the rip is kept
        self.assertEqual(list((self.dir / "out").rglob("*.incomplete*")), [])
        self.assertTrue(self._wait(lambda: b.status == DONE and self.told, 60))     # told a moment after
        self.assertEqual(self.told, [b])                              # no "Encode failed" for what you stopped

    def test_cancelled_before_handbrake_has_started(self):
        a = self.queue.add(self.job(self.raw()))
        from discrip import jobqueue
        ready, go, real = threading.Event(), threading.Event(), jobqueue.encode_job

        def slow(*args, **kw):
            ready.set()
            go.wait(20)
            return real(*args, **kw)
        with mock.patch.object(jobqueue, "encode_job", slow):
            w = self.worker()
            self.assertTrue(ready.wait(20))
            w.cancel([a])
            go.set()
            self.assertTrue(self._wait(lambda: a.cancelled))

    def test_all_of_them_and_back_again(self):
        jobs = [self.queue.add(self.job(self.raw())) for _ in range(3)]
        w = self.worker()
        self.assertTrue(self._wait(lambda: w.current is not None))
        self.assertEqual(w.cancel(jobs), 3)
        self.assertTrue(self._wait(lambda: all(j.cancelled for j in jobs)))
        self.assertEqual([j.id for j in self.queue.jobs], [j.id for j in jobs])     # they keep their places
        os.environ["FAKE_HB_SLOW"] = "0"
        self.assertEqual(self.queue.retry_failed(), 3)
        self.assertTrue(self._wait(lambda: all(j.status == DONE for j in jobs), 60))

    def test_what_is_encoded_already_is_still_filed(self):
        a = self.queue.add(self.job(self.raw()))
        a.stage = "encoded"
        self.assertEqual(self.queue.cancel_waiting([a]), 0)
        self.assertEqual(a.status, PENDING)


@unittest.skipUnless(test_gui.HAVE_QT, "PySide6 not installed")
class Window(unittest.TestCase):
    setUpClass = classmethod(test_gui.GuiTests.setUpClass.__func__)
    setUp, tearDown = test_gui.GuiTests.setUp, test_gui.GuiTests.tearDown

    def with_jobs(self, running=True, waiting=2):
        self.addCleanup(proc.resume_by_user)
        win = self.win
        win.worker.stop()
        win.worker.join(5)
        jobs = [win.queue.add(Job(f"{n}.mkv", f"{n}.mkv", "p.json", "P", label=f"Lost S01E0{n}", kind="episode"))
                for n in range(1, waiting + running + 1)]
        if running:
            win.queue.update(jobs[0], status=RUNNING)
            win.worker.current = jobs[0]
            win.on_encode_progress(jobs[0].id, jobs[0].label, 0.63, "", 600)
        win.refresh_queue()
        return jobs

    def texts(self, acts):
        return [(a.text(), a.isEnabled()) for a in acts.values()]

    def press(self, label):
        """Answers the next question with this button; returns what it asked."""
        asked = []
        from PySide6.QtWidgets import QMessageBox

        def answer(box):
            asked.append((box.text(), [b.text() for b in box.buttons()]))
            self._clicked = next(b for b in box.buttons() if b.text() == label)
        for patch in (mock.patch.object(QMessageBox, "exec", answer),
                      mock.patch.object(QMessageBox, "clickedButton", lambda box: self._clicked)):
            patch.start()
            self.addCleanup(patch.stop)
        return asked

    def test_three_choices_each(self):
        win = self.win
        self.assertEqual(self.texts(win._pause_acts), [("Pause ripping", False), ("Pause encoding", False),
                                                       ("Pause both", False)])
        self.with_jobs()
        self.assertEqual(self.texts(win._pause_acts), [("Pause ripping", False), ("Pause encoding", True),
                                                       ("Pause both", True)])
        self.assertEqual(self.texts(win._cancel_acts), [("Cancel ripping", False), ("Cancel encoding", True),
                                                        ("Cancel both", True)])
        win.rip_thread = SimpleNamespace(is_alive=lambda: True, join=lambda *a: None)
        win.refresh_queue()
        self.assertTrue(all(on for _, on in self.texts(win._pause_acts) + self.texts(win._cancel_acts)))
        win._pause_acts[proc.ENCODE].trigger()
        self.assertEqual([proc.user_paused(s) for s in proc.SIDES], [False, True])
        self.assertEqual([t for t, _ in self.texts(win._pause_acts)], ["Pause ripping", "Resume encoding", "Pause both"])
        self.assertIn("Ripping, encoding paused", win.studio_status.text())
        self.assertIn("paused, press Resume", win.enc_label.text())
        win._pause_acts["both"].trigger()
        self.assertEqual([t for t, _ in self.texts(win._pause_acts)], ["Resume ripping", "Resume encoding", "Resume both"])
        win._pause_acts[proc.ENCODE].trigger()
        self.assertIn("Encoding, ripping paused", win.studio_status.text())
        self.assertNotIn("paused", win.enc_label.text())
        win._pause_acts[proc.RIP].trigger()
        self.assertEqual(win.pause_btn.text(), "Pause")

    def test_a_paused_side_is_not_stuck_but_the_other_can_be(self):
        win = self.win
        self.with_jobs()
        win._enc_moved = ("j", 0.5, time.monotonic() - 9999)
        win.set_paused(True, proc.RIP)
        self.assertIn("Encoding looks stuck", win._stuck_why())
        win.set_paused(True, proc.ENCODE)
        self.assertEqual(win._stuck_why(), "")

    def test_cancel_encoding_asks_and_can_take_only_this_one(self):
        win, (now, *waiting) = self.win, self.with_jobs()
        asked = self.press("Keep going")
        win._cancel_acts[proc.ENCODE].trigger()
        self.assertIn("63% done", asked[0][0])
        self.assertIn("2 encodes wait", asked[0][0])
        self.assertEqual(win.worker._cancelled, set())                       # nothing happened
        self.press("Cancel this one")
        win._cancel_acts[proc.ENCODE].trigger()
        self.assertEqual(win.worker._cancelled, {now.id})
        self.assertEqual({j.status for j in waiting}, {PENDING})
        self.press("Cancel all 3")
        win.toggle_pause()
        win._cancel_acts[proc.ENCODE].trigger()
        self.assertTrue(all(j.cancelled for j in waiting))
        self.assertFalse(proc.user_paused(proc.ENCODE))                      # a later encode isn't paused from the start

    def test_cancel_both(self):
        win, jobs = self.win, self.with_jobs()
        win.rip_thread = SimpleNamespace(is_alive=lambda: True, join=lambda *a: None)
        win.refresh_queue()
        self.press("Keep going")
        win._cancel_acts["both"].trigger()
        self.assertFalse(win.stop.is_set())
        self.press("Cancel both")
        win._cancel_acts["both"].trigger()
        self.assertTrue(win.stop.is_set())
        self.assertTrue(all(j.cancelled for j in jobs[1:]))

    def test_cancelled_is_grey_and_not_an_error(self):
        win = self.win
        jobs = self.with_jobs(running=False, waiting=1)
        win.queue.cancel_waiting(jobs)
        win.refresh_queue()
        cell = win.queue_table.item(0, 0)
        self.assertEqual((cell.text(), cell.foreground().color().name()), ("cancelled", "#888888"))
        self.assertEqual(cell.toolTip(), CANCELLED)
        self.assertEqual(win._enc_suspect, "")                               # no red bar
        self.assertTrue(win.retry_btn.isEnabled())
        win.queue.update(jobs[0], status=FAILED, error="disk full")
        win.refresh_queue()
        self.assertIn("encode failed", win._enc_suspect)


if __name__ == "__main__":
    unittest.main()
