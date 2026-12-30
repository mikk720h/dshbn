import subprocess
import sys
import time
import unittest
from pathlib import Path

from discrip import proc

# Like makemkvcon on a BD+ disc: prints, starts a helper (MakeMKV's Java) that inherits the output
# and keeps running, then exits itself.
PARENT = r"""
import subprocess, sys
print("MSG:5011,0,0,\"Operation successfully completed\"", flush=True)
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
"""


# Linux: in a session of its own, as DiscRip starts every program, so its helper can be found once it has
# ended. Windows finds it by parent process; a window-less start there would add a console host to the count.
NEW_SESSION = {} if proc.IS_WINDOWS else proc.child_flags()


class LeftoverTests(unittest.TestCase):
    def test_stream_ends_when_the_program_ends(self):
        lines = []
        started = time.monotonic()
        rc = proc.stream([sys.executable, "-c", PARENT], lines.append, check=False)
        took = time.monotonic() - started
        self.assertEqual(rc, 0)
        self.assertEqual(len(lines), 1)
        self.assertLess(took, 20)                       # not the helper's 120 s

    @unittest.skipUnless(proc.IS_WINDOWS or Path("/proc").is_dir(), "process tree lookup needs Windows or /proc")
    def test_leftover_helper_is_stopped(self):
        p = subprocess.Popen([sys.executable, "-c", PARENT], stdout=subprocess.DEVNULL, **NEW_SESSION)
        p.wait()
        time.sleep(0.5)
        left = proc._descendants(p.pid)
        self.assertEqual(len(left), 1)
        self.assertTrue(left[0][1].lower().startswith("python"))
        self.assertEqual(len(proc.kill_leftovers(p.pid)), 1)
        time.sleep(0.5)
        self.assertEqual(proc._descendants(p.pid), [])

    @unittest.skipUnless(proc.IS_WINDOWS or Path("/proc").is_dir(), "process tree lookup needs Windows or /proc")
    def test_terminate_stops_the_whole_tree(self):
        script = r"""
import subprocess, sys, time
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
time.sleep(120)
"""
        p = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.DEVNULL, **NEW_SESSION)
        time.sleep(1.5)
        self.assertEqual(len(proc._descendants(p.pid)), 1)
        proc.terminate(p)
        time.sleep(0.5)
        self.assertIsNotNone(p.poll())
        self.assertEqual(proc._descendants(p.pid), [])
