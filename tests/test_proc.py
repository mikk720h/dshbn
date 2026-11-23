import sys
import threading
import time
import unittest

from discrip import proc

COUNTER = "import sys, time\nfor i in range(100000):\n    print(i, flush=True)\n    time.sleep(0.02)\n"


class PauseTests(unittest.TestCase):
    """Freezing a real child process: it stops in place and carries on afterwards."""

    def start_counter(self):
        lines = []
        cmd = [sys.executable, "-c", COUNTER, "fake-handbrake-marker"]
        t = threading.Thread(target=lambda: proc.stream(cmd, lines.append, check=False), daemon=True)
        t.start()
        end = time.monotonic() + 10
        while len(lines) < 5 and time.monotonic() < end:
            time.sleep(0.05)
        self.addCleanup(proc.terminate_matching, "fake-handbrake-marker")
        return lines

    def test_pause_and_resume(self):
        lines = self.start_counter()
        paused = proc.pause_matching("FAKE-HANDBRAKE-marker")          # matching ignores case
        self.assertEqual(len(paused), 1)
        self.assertTrue(proc.is_paused(paused[0]))
        time.sleep(0.3)                                                # lines already in the pipe
        frozen_at = len(lines)
        time.sleep(1.0)
        self.assertLessEqual(len(lines) - frozen_at, 1)                # nothing new while frozen
        self.assertEqual(proc.pause_matching("fake-handbrake-marker"), [])   # already paused
        proc.resume(paused)
        self.assertFalse(proc.is_paused(paused[0]))
        time.sleep(0.6)
        self.assertGreater(len(lines), frozen_at + 5)                  # carries on
        self.assertEqual(int(lines[frozen_at]), frozen_at)            # where it was, nothing lost

    def test_stopping_a_paused_process_works(self):
        self.start_counter()
        paused = proc.pause_matching("fake-handbrake-marker")
        self.assertEqual(proc.terminate_matching("fake-handbrake-marker"), 1)
        self.assertIsNotNone(paused[0].poll())                         # really ended
        self.assertFalse(proc.is_paused(paused[0]))

    def test_nothing_to_pause(self):
        self.assertEqual(proc.pause_matching("no-such-program-anywhere"), [])
        proc.resume([])

    def frozen(self, lines):
        before = len(lines)
        time.sleep(0.8)
        return len(lines) - before <= 1

    def test_pause_button_survives_the_rip_letting_go(self):
        """A rip froze the encode; you press Pause; the rip ends: the encode stays paused until Resume."""
        self.addCleanup(proc.resume_by_user)
        lines = self.start_counter()
        by_rip = proc.pause_matching("fake-handbrake-marker")
        self.assertEqual(proc.pause_by_user(["fake-handbrake-marker"]), 1)
        proc.resume(by_rip)                                            # the rip is done
        time.sleep(0.3)
        self.assertTrue(self.frozen(lines))
        self.assertTrue(proc.user_paused())
        self.assertGreater(proc.resume_by_user(), 0)
        self.assertFalse(proc.user_paused())
        self.assertFalse(self.frozen(lines))                           # carries on

    def test_the_rip_letting_go_does_not_undo_your_pause_the_other_way_round(self):
        """You paused first, the rip froze it too; Resume while the rip still holds it: it stays frozen."""
        self.addCleanup(proc.resume_by_user)
        lines = self.start_counter()
        proc.pause_by_user(["fake-handbrake-marker"])
        by_rip = proc.pause_matching("fake-handbrake-marker")
        proc.resume_by_user()
        time.sleep(0.3)
        self.assertTrue(self.frozen(lines))                            # the rip still wants it frozen
        proc.resume(by_rip)
        self.assertFalse(self.frozen(lines))

    def test_started_while_paused_waits_too(self):
        self.addCleanup(proc.resume_by_user)
        proc.pause_by_user(["fake-handbrake-marker"])
        lines = []
        cmd = [sys.executable, "-c", COUNTER, "fake-handbrake-marker"]
        threading.Thread(target=lambda: proc.stream(cmd, lines.append, check=False), daemon=True).start()
        self.addCleanup(proc.terminate_matching, "fake-handbrake-marker")
        time.sleep(1.0)
        self.assertLessEqual(len(lines), 1)
        proc.resume_by_user()
        end = time.monotonic() + 10
        while len(lines) < 5 and time.monotonic() < end:
            time.sleep(0.05)
        self.assertGreaterEqual(len(lines), 5)
