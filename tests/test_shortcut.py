"""The Start DiscRip shortcut with DiscRip's icon."""

import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip import shortcut


class ShortcutTests(unittest.TestCase):
    def test_ico_holds_every_size(self):
        data = shortcut.ico_bytes({256: b"BIG", 16: b"small"})
        self.assertEqual(struct.unpack("<HHH", data[:6]), (0, 1, 2))
        first = struct.unpack("<BBBBHHII", data[6:22])
        self.assertEqual((first[0], data[first[7]:first[7] + first[6]]), (16, b"small"))
        second = struct.unpack("<BBBBHHII", data[22:38])
        self.assertEqual((second[0], data[second[7]:second[7] + second[6]]), (0, b"BIG"))

    def test_real_icon_opens(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtGui import QIcon
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 not installed")
        self.app = QApplication.instance() or QApplication([])
        from discrip.gui.mainwindow import ICON_SIZES, save_icon
        with tempfile.TemporaryDirectory() as tmp:
            path = save_icon(Path(tmp) / "state" / "discrip.ico")
            self.assertEqual({s.width() for s in QIcon(str(path)).availableSizes()}, set(ICON_SIZES))

    def test_paths_go_in_as_environment(self):
        done = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(sys, "platform", "win32"), mock.patch("subprocess.run", return_value=done) as run:
            self.assertEqual(shortcut.make(Path("i.ico"), Path("C:/Mikkel's films"), Path("x.bat")), "")
        self.assertEqual(run.call_args.kwargs["env"]["DISCRIP_LNK_DIR"], str(Path("C:/Mikkel's films")))
        self.assertNotIn("Mikkel's", " ".join(run.call_args.args[0]))

    def test_starts_the_bat_in_the_source_folder(self):
        self.assertEqual(shortcut.target().name, "Start DiscRip.bat")
        self.assertIsNone(shortcut.target(Path("/nowhere")))

    def test_the_bat_looks_for_python_where_it_installs_it(self):
        text = shortcut.target().read_bytes().decode("ascii")
        self.assertEqual(text.count("\n"), text.count("\r\n"))        # cmd loses its labels without \r\n
        major, minor = re.search(r"PY_VERSION=(\d+)\.(\d+)\.\d+", text).groups()
        self.assertIn(f'\\Programs\\Python\\Python{major}{minor}"', text)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_makes_a_real_shortcut(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(shortcut.make(Path(tmp) / "x.ico", Path(tmp)), "")
            self.assertTrue((Path(tmp) / shortcut.NAME).is_file())


if __name__ == "__main__":
    unittest.main()
