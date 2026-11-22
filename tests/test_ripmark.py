"""A rip in one DiscRip process keeps the others away from the drive."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from discrip import discplatform, ripmark


def write_marker(state: Path, pid: int) -> Path:
    f = state / "ripping" / f"{pid}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"pid": pid, "source": "disc:0", "started": 0}))
    return f


class RipMarkTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_own_rip_is_not_another(self):
        with ripmark.ripping(self.state, "disc:0"):
            self.assertTrue((self.state / "ripping" / f"{os.getpid()}.json").exists())
            self.assertEqual(ripmark.others(self.state), [])
        self.assertFalse((self.state / "ripping" / f"{os.getpid()}.json").exists())

    def test_rip_in_another_live_process_is_seen(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            write_marker(self.state, child.pid)
            self.assertEqual([e["pid"] for e in ripmark.others(self.state)], [child.pid])
        finally:
            child.kill()
            child.wait()

    def test_marker_of_a_finished_process_is_cleaned_up(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        f = write_marker(self.state, child.pid)
        self.assertEqual(ripmark.others(self.state), [])
        self.assertFalse(f.exists())

    def test_no_folder_no_rips(self):
        self.assertEqual(ripmark.others(self.state / "nothing"), [])


class WatchHoldsOffTests(unittest.TestCase):
    def test_drive_is_not_asked_while_another_process_rips(self):
        stop = threading.Event()
        asked = []
        busy_answers = iter([True, True, False])
        drive = mock.Mock(has_disc=True, drive_name="Drive")

        def drive_for(tool, source):
            asked.append(source)
            return drive

        with mock.patch.object(discplatform, "_drive_for", drive_for):
            got = discplatform.wait_for_disc(None, "disc:0", 0, stop, busy=lambda: next(busy_answers))
        self.assertIs(got, drive)
        self.assertEqual(asked, ["disc:0"])          # only once the other rip was done


if __name__ == "__main__":
    unittest.main()
