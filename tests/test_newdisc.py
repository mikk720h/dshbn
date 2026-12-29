"""A disc that goes in is scanned by itself and shown; it is only ripped when Rip disc is pressed."""

import json
import time
import unittest
from unittest import mock

from discrip.robot import DRIVE_LOADING
from tests import test_gui
from tests.test_gui import HAVE_QT, _drive


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class NewDiscTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: test_gui.GuiTests.setUpClass.__func__(cls))
    tearDown = test_gui.GuiTests.tearDown
    wait = test_gui.GuiTests.wait

    def setUp(self):
        test_gui.GuiTests.setUp(self)
        self.wait(lambda: "THE_MATRIX" in self.win.drive_status.text())       # the look at start
        self.calls = self.dir / "calls.txt"
        env = mock.patch.dict("os.environ", {"FAKE_MAKEMKV_LOG": str(self.calls)})
        env.start()
        self.addCleanup(env.stop)
        self.letter = self.win.drives[0].device[:1].upper()                  # "/" for the fake drive

    def scans(self):
        """The disc scans MakeMKV was asked for (not the looks at the drive)."""
        lines = self.calls.read_text().splitlines() if self.calls.exists() else []
        return [a for a in map(json.loads, lines) if "info" in a and "disc:9999" not in a]

    def rips(self):
        lines = self.calls.read_text().splitlines() if self.calls.exists() else []
        return [a for a in map(json.loads, lines) if "mkv" in a]

    def put_in(self):
        self.win._disc_event(True, [self.letter])
        self.win.poll_drives()

    def ready(self):
        return bool((self.win._disc or {}).get("ready"))

    def settle(self, seconds=2.5):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.02)

    def test_a_disc_that_goes_in_is_scanned_and_shown_but_not_ripped(self):
        win = self.win
        self.put_in()
        self.wait(win.scanning)
        self.assertTrue(win.cancel_btn.isEnabled())
        self.assertTrue(win.rip_btn.isEnabled())
        self.wait(self.ready)
        self.assertFalse(win.scanning())
        self.assertEqual(len(self.scans()), 1)
        self.assertIn("MATRIX", win.rip_title.text().upper())
        self.assertIn("Press Rip disc", win.rip_label.text())
        self.assertIn("On the disc:", win.info_text.label.text())
        self.assertGreater(win.disc_tree.topLevelItemCount(), 0)
        self.assertFalse(win.cancel_btn.isEnabled())
        self.assertEqual(win.disc_pct.text(), "")                             # no "0% of the disc done"
        self.assertEqual(win.disc_spin.state, "still")
        self.settle()
        self.assertEqual(self.rips(), [])
        self.assertIsNone(win.rip_thread)
        self.assertEqual(win.queue.jobs, [])
        self.assertEqual(len(self.scans()), 1)                                # and not again and again

    def test_looking_at_the_drive_alone_scans_nothing(self):
        self.win.poll_drives()                                                # after a rip, after Settings
        self.settle()
        self.assertEqual(self.scans(), [])
        self.assertIn("MATRIX", self.win.rip_title.text())                    # but the disc shows
        self.win._disc_event(True, ["Q"])                                     # a USB stick
        self.win.poll_drives()
        self.settle()
        self.assertEqual(self.scans(), [])

    def test_rip_disc_pressed_during_the_scan_waits_for_it(self):
        win, order = self.win, []
        from discrip import identify
        real = identify.scan

        def slow(*a, **kw):
            order.append("scan")
            time.sleep(1)
            result = real(*a, **kw)
            order.append("scanned")
            return result

        def rip(*a, **kw):
            order.append("rip")
            raise RuntimeError("stop here")
        with mock.patch.object(identify, "scan", slow), \
                mock.patch("discrip.gui.mainwindow.pipeline.rip_disc", side_effect=rip), \
                mock.patch("discrip.gui.mainwindow.QMessageBox"):
            self.put_in()
            self.wait(win.scanning)
            win.start_rip()
            self.wait(lambda: win.rip_thread is None)
        self.assertEqual(order, ["scan", "scanned", "rip"])
        self.assertFalse(self.ready())

    def test_cancel_stops_the_scan(self):
        win = self.win
        from discrip import identify
        import threading
        go = threading.Event()

        def scan(*a, **kw):
            go.wait(20)
            raise RuntimeError("stopped")
        with mock.patch.object(identify, "scan", scan):
            self.put_in()
            self.wait(win.scanning)
            win.cancel()
            go.set()
            self.wait(lambda: not win.scanning())
        self.assertEqual(win.rip_label.text(), "Scan cancelled")
        self.assertIsNone(win._disc)

    def test_a_scan_that_fails_says_so_without_a_box(self):
        win = self.win
        from discrip import identify
        with mock.patch.object(identify, "scan", side_effect=RuntimeError("No titles found")), \
                mock.patch("discrip.gui.mainwindow.QMessageBox") as box:
            self.put_in()
            self.wait(lambda: "scan failed" in win.rip_label.text())
            box.warning.assert_not_called()

    def test_the_disc_taken_out_is_forgotten(self):
        win = self.win
        self.put_in()
        self.wait(self.ready)
        win._disc_event(False, [self.letter])
        win.on_drives([_drive()])
        self.assertIsNone(win._disc)
        self.assertEqual(win.rip_title.text(), "Put a disc in")
        self.assertEqual(win.disc_tree.topLevelItemCount(), 0)

    def test_which_disc_is_scanned(self):
        win = self.win
        e = _drive(disc_name="A", has_disc=True)
        with mock.patch.object(win, "scan_new_disc") as scan:
            win._disc_event(True, ["E"])
            for _ in range(5):
                win.on_drives([_drive(state=DRIVE_LOADING)])                  # however long it takes
            win.on_drives([_drive()])                                         # still spinning up: asked again
            scan.assert_not_called()
            self.assertTrue(win.poll_timer.isActive())
            win.on_drives([e])
            scan.assert_called_once_with(e)
            scan.reset_mock()
            win._disc_event(True, ["E"])                                      # told of again during its own scan
            win._scanned_name = "A"
            win.on_drives([e])
            scan.assert_not_called()
            with mock.patch.object(type(win), "busy", return_value=True):     # a rip reads the disc
                win._disc_event(True, ["E"])
                self.assertEqual(win._arrived, {})
                win._disc_event(False, ["E"])                                 # swapped before the rip was over
                win._disc_event(True, ["E"])
            win.on_drives([e])
            scan.assert_called_once_with(e)
            scan.reset_mock()
            win._rip_disc_name = "A"
            with mock.patch.object(type(win), "busy", return_value=True):     # out and back in during the rip
                win._disc_event(False, ["E"])
                win._disc_event(True, ["E"])
            with mock.patch.object(win, "_finish_rip"):
                win.on_rip_finished(None, None)
            win.on_drives([e])
            scan.assert_not_called()
            f = _drive(source="disc:1", device="F:", disc_name="B", has_disc=True)
            win._disc_event(True, ["F"])                                      # the chosen drive is empty
            win.on_drives([_drive(), f])
            scan.assert_called_once_with(f)
            self.assertEqual(win.source, "disc:1")

    @unittest.skipUnless(__import__("os").name == "nt", "Windows messages")
    def test_windows_message_names_the_drive(self):
        import ctypes
        from ctypes import wintypes
        vol = (ctypes.c_uint32 * 5)(20, 2, 0, 1 << 5, 1)                      # F:, the media changed
        msg = wintypes.MSG(None, 0x0219, 0x8000, ctypes.addressof(vol), 0, wintypes.POINT(0, 0))
        self.win.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg))
        self.assertEqual(self.win._arrived, {"F": 0})


if __name__ == "__main__":
    unittest.main()
