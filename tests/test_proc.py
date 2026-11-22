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
