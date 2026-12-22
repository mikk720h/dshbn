"""VLC gets MakeMKV's file so it can open Blu-ray discs."""

import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip import vlcbluray as vb


def program(path: Path, machine: int, extra: bytes = b"") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ" + bytes(58) + struct.pack("<I", 64) + b"PE\0\0" + struct.pack("<H", machine) + extra)
    return path


class VlcBluRayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        win = mock.patch.object(sys, "platform", "win32")
        win.start()
        self.addCleanup(win.stop)
        self.makemkv = program(d / "MakeMKV" / "makemkvcon64.exe", 0x8664)
        self.dll64 = program(d / "MakeMKV" / "libmmbd64.dll", 0x8664, b"64")
        self.dll32 = program(d / "MakeMKV" / "libmmbd.dll", 0x014C, b"32")
        self.vlc = program(d / "Mikkel's VLC" / "vlc.exe", 0x8664)

    def copy(self, source, code=0):
        def run(script):
            self.script = script
            (self.vlc.parent / "libmmbd.dll").write_bytes(source.read_bytes())
            if "Remove-Item" in script:
                (self.vlc.parent / "libmmbd64.dll").unlink()
            return code
        return run

    def test_the_file_that_fits_vlc(self):
        self.assertEqual(vb.helper(self.makemkv.parent, self.vlc), self.dll64)
        program(self.vlc, 0x014C)
        self.assertEqual(vb.helper(self.makemkv.parent, self.vlc), self.dll32)
        self.vlc.write_bytes(b"not a program")
        self.assertIsNone(vb.helper(self.makemkv.parent, self.vlc))

    def test_set_up_once(self):
        ok, line = vb.set_up(self.makemkv, self.vlc, self.copy(self.dll64))
        self.assertTrue(ok, line)
        self.assertIn("Mikkel''s VLC", self.script)                          # a quote in the folder's name
        never = mock.Mock()
        self.assertIn("already", vb.set_up(self.makemkv, self.vlc, never)[1])
        never.assert_not_called()
        self.dll64.write_bytes(self.dll64.read_bytes() + b"new version")     # MakeMKV was updated: again
        self.assertTrue(vb.set_up(self.makemkv, self.vlc, self.copy(self.dll64))[0])
        self.assertTrue(vb.is_set_up(self.dll64, self.vlc))

    def test_never_under_the_name_that_makes_vlc_loop(self):
        folder = self.vlc.parent
        self.assertTrue(vb.set_up(self.makemkv, self.vlc, self.copy(self.dll64))[0])
        self.assertIn("libmmbd.dll' -Force", self.script)
        self.assertNotIn("Remove-Item", self.script)
        old = folder / "libmmbd64.dll"
        old.write_bytes(self.dll64.read_bytes())                              # from an earlier DiscRip
        self.assertFalse(vb.is_set_up(self.dll64, self.vlc))
        self.assertTrue(vb.set_up(self.makemkv, self.vlc, self.copy(self.dll64))[0])
        self.assertFalse(old.exists())
        old.write_bytes(b"someone else's")                                    # not ours: left alone
        self.assertTrue(vb.is_set_up(self.dll64, self.vlc))

    def test_says_what_is_missing(self):
        self.assertIn("VLC isn't installed", vb.set_up(self.makemkv, None)[1])
        self.assertIn("MakeMKV isn't installed", vb.set_up(None, self.vlc)[1])
        no = vb.set_up(self.makemkv, self.vlc, lambda s: 5)
        self.assertEqual((no[0], "permission" in no[1]), (False, True))
        self.assertIn("Close VLC", vb.set_up(self.makemkv, self.vlc, lambda s: 1)[1])
        self.dll64.unlink()
        self.assertIn("wasn't found", vb.set_up(self.makemkv, self.vlc)[1])


if __name__ == "__main__":
    unittest.main()
