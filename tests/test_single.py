"""Only one DiscRip at a time: a second start brings the first one's window to the front."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

ROOT = Path(__file__).resolve().parent.parent
SECOND = """
import os, sys
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from types import SimpleNamespace
from PySide6.QtWidgets import QApplication
from discrip.gui import app
a = QApplication([])
print('opened' if app._only_one(SimpleNamespace(state_dir=Path(sys.argv[2]))) else 'refused')
"""


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class SingleInstanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from discrip.gui import app
        self.mod = app
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = SimpleNamespace(state_dir=Path(self.tmp.name))
        self.shown = []
        self.old_show = app._First.show
        app._First.show = lambda me: self.shown.append(1)
        self.addCleanup(self.restore)

    def restore(self):
        self.mod._First.show = self.old_show
        if self.mod._first.server is not None:
            self.mod._first.server.close()
            self.mod._first.server = None

    def second_start(self, folder):
        p = subprocess.Popen([sys.executable, "-c", SECOND, str(ROOT), str(folder)], stdout=subprocess.PIPE,
                             text=True)
        start = time.time()
        while p.poll() is None and time.time() - start < 20:
            QCoreApplication.processEvents()
            time.sleep(0.02)
        for _ in range(30):
            QCoreApplication.processEvents()
            time.sleep(0.01)
        return p.stdout.read().strip()

    def test_second_start_shows_the_first(self):
        self.assertTrue(self.mod._only_one(self.cfg))
        self.assertEqual(self.second_start(self.cfg.state_dir), "refused")
        self.assertEqual(self.shown, [1])

    def test_another_folder_may_open(self):
        self.assertTrue(self.mod._only_one(self.cfg))
        with tempfile.TemporaryDirectory() as other:
            self.assertEqual(self.second_start(other), "opened")
        self.assertEqual(self.shown, [])


if __name__ == "__main__":
    unittest.main()
