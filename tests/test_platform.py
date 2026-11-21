import io
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from discrip import discid, discplatform, proc, tools
from discrip.robot import Drive


class ChildProcessTests(unittest.TestCase):
    def test_windows_flags_hide_console(self):
        with mock.patch.object(proc, "IS_WINDOWS", True), \
                mock.patch.object(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, create=True), \
                mock.patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
            self.assertEqual(proc.child_flags(), {"creationflags": 0x200 | 0x08000000})

    def test_kill_all_stops_running_child(self):
        done = threading.Event()

        def run():
            try:
                proc.stream([sys.executable, "-c", "import time; print('hi', flush=True); time.sleep(60)"],
                            lambda line: None, check=False)
            finally:
                done.set()
        t = threading.Thread(target=run, daemon=True)
        t.start()
        time.sleep(0.5)
        start = time.monotonic()
        proc.kill_all()
        self.assertTrue(done.wait(10))
        self.assertLess(time.monotonic() - start, 10)

    def test_utf8_output_with_bad_bytes(self):
        lines = []
        proc.stream([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'Bl\\xc3\\xa5 \\xff\\n')"], lines.append)
        self.assertEqual(lines, ["Blå \ufffd"])

    def test_cr_split(self):
        lines = []
        proc.stream([sys.executable, "-c", "import sys; sys.stdout.write('a\\rb\\r\\nc')"], lines.append, split_cr=True)
        self.assertEqual(lines, ["a", "b", "c"])


class CommandSplitTests(unittest.TestCase):
    def test_windows_backslashes_survive(self):
        with mock.patch.object(tools, "IS_WINDOWS", True):
            self.assertEqual(tools.split_command('"C:\\Program Files\\HandBrake\\HandBrakeCLI.exe" --verbose'),
                             ["C:\\Program Files\\HandBrake\\HandBrakeCLI.exe", "--verbose"])

    def test_posix_quotes(self):
        with mock.patch.object(tools, "IS_WINDOWS", False):
            self.assertEqual(tools.split_command("flatpak run '--command=HandBrakeCLI' fr.handbrake.ghb"),
                             ["flatpak", "run", "--command=HandBrakeCLI", "fr.handbrake.ghb"])


class DriveLetterTests(unittest.TestCase):
    DRIVES = [("C", 3, "Windows"), ("E", 5, "THE_MATRIX"), ("F", 5, "")]

    def test_device_letter(self):
        self.assertEqual(discid.pick_cdrom_letter(self.DRIVES, "e:", ""), "E")

    def test_by_label_then_single_drive(self):
        self.assertEqual(discid.pick_cdrom_letter(self.DRIVES, "\\Device\\CdRom0", "the_matrix"), "E")
        self.assertIsNone(discid.pick_cdrom_letter(self.DRIVES, "", "OTHER"))      # two drives, no match
        self.assertEqual(discid.pick_cdrom_letter(self.DRIVES[:2], "", "OTHER"), "E")  # only one optical drive


class MountTests(unittest.TestCase):
    def test_proc_mounts(self):
        mounts = "/dev/sda1 / ext4 rw 0 0\n/dev/sr0 /run/media/me/THE\\040MATRIX udf ro 0 0\n"
        with mock.patch.object(discid.platform, "system", return_value="Linux"), \
                mock.patch("builtins.open", side_effect=lambda *a, **k: io.StringIO(mounts)), \
                mock.patch("os.path.realpath", side_effect=lambda p: p):
            self.assertEqual(discid.find_mount_point("/dev/sr0"), Path("/run/media/me/THE MATRIX"))
            self.assertIsNone(discid.find_mount_point("/dev/sr1"))


class EjectTests(unittest.TestCase):
    DRIVE = Drive(0, 2, 0, "BD-ROM", "THE_MATRIX", "/dev/sr0")

    def ok(self):
        return subprocess.CompletedProcess([], 0, "", "")

    def test_linux(self):
        with mock.patch.object(discplatform, "SYSTEM", "Linux"), \
                mock.patch.object(discplatform.shutil, "which", return_value="/usr/bin/eject"), \
                mock.patch.object(proc, "capture", return_value=self.ok()) as cap:
            self.assertTrue(discplatform.eject(self.DRIVE))
        self.assertEqual(cap.call_args[0][0], ["eject", "/dev/sr0"])

    def test_windows(self):
        drive = Drive(0, 2, 0, "BD-ROM", "THE_MATRIX", "E:")
        with mock.patch.object(discplatform, "SYSTEM", "Windows"), \
                mock.patch.object(discid, "_windows_drives", return_value=[("E", 5, "THE_MATRIX")]), \
                mock.patch.object(proc, "capture", return_value=self.ok()) as cap:
            self.assertTrue(discplatform.eject(drive))
        cmd = cap.call_args[0][0]
        self.assertEqual(cmd[0], "powershell")
        self.assertIn("ParseName('E:')", cmd[-1])

    def test_failure_is_reported_not_raised(self):
        with mock.patch.object(discplatform, "SYSTEM", "Linux"), \
                mock.patch.object(discplatform.shutil, "which", return_value="/usr/bin/eject"), \
                mock.patch.object(proc, "capture", return_value=subprocess.CompletedProcess([], 1, "", "busy")):
            self.assertFalse(discplatform.eject(self.DRIVE))


@unittest.skipUnless(os.name == "nt", "Windows only")
class LongPathTests(unittest.TestCase):
    def test_prefix(self):
        from discrip.naming import long_path
        p = Path("C:\\") / ("x" * 300) / "a.mkv"
        self.assertTrue(str(long_path(p)).startswith("\\\\?\\"))
        self.assertEqual(long_path(Path("C:\\short.mkv")), Path("C:\\short.mkv"))


if __name__ == "__main__":
    unittest.main()
