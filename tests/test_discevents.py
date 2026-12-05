"""Watch waits for Windows' disc-in/disc-out message instead of asking MakeMKV every few seconds."""

import ctypes
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from discrip import discplatform


class FakeEvents:
    def __init__(self):
        self.changed = threading.Event()


class WatchWaitsForDiscEvents(unittest.TestCase):
    def test_no_drive_checks_while_nothing_happens_then_one_when_a_disc_goes_in(self):
        events, looks, stop = FakeEvents(), [], threading.Event()
        answers = iter([SimpleNamespace(has_disc=False, drive_name="BD", disc_name=""),
                        SimpleNamespace(has_disc=True, drive_name="BD", disc_name="THE_MATRIX")])

        def drive_for(tool, source):
            looks.append(time.monotonic())
            return next(answers)
        got = []
        with mock.patch.object(discplatform, "_events", lambda: events), \
                mock.patch.object(discplatform, "_drive_for", drive_for), \
                mock.patch.object(discplatform, "SETTLE_SECONDS", 0.0):
            t = threading.Thread(target=lambda: got.append(discplatform.wait_for_disc(None, "disc:0", 0.01, stop)))
            t.start()
            time.sleep(1.5)                     # 0.01 s interval: polling would have asked ~150 times
            self.assertEqual(len(looks), 1)
            events.changed.set()                # Windows: a disc went in
            t.join(5)
        self.assertEqual(len(looks), 2)
        self.assertEqual(got[0].disc_name, "THE_MATRIX")

    def test_still_looks_now_and_then_if_an_event_is_missed(self):
        events, looks, stop = FakeEvents(), [], threading.Event()

        def drive_for(tool, source):
            looks.append(1)
            if len(looks) == 2:
                stop.set()
            return SimpleNamespace(has_disc=False, drive_name="BD", disc_name="")
        with mock.patch.object(discplatform, "_events", lambda: events), \
                mock.patch.object(discplatform, "_drive_for", drive_for), \
                mock.patch.object(discplatform, "FALLBACK_SECONDS", 1.0):
            discplatform.wait_for_disc(None, "disc:0", 0.01, stop)
        self.assertEqual(len(looks), 2)

    def test_removal_waits_for_the_event_too(self):
        events, looks, stop = FakeEvents(), [], threading.Event()
        disc = SimpleNamespace(has_disc=True, drive_name="BD", disc_name="THE_MATRIX")
        answers = iter([disc, SimpleNamespace(has_disc=False, drive_name="BD", disc_name="")])
        with mock.patch.object(discplatform, "_events", lambda: events), \
                mock.patch.object(discplatform, "_drive_for", lambda t, s: (looks.append(1), next(answers))[1]), \
                mock.patch.object(discplatform, "SETTLE_SECONDS", 0.0):
            t = threading.Thread(target=discplatform.wait_for_removal, args=(None, "disc:0", disc, 0.01, stop))
            t.start()
            time.sleep(1.0)
            self.assertEqual(len(looks), 1)
            events.changed.set()                # Windows: the disc came out
            t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(looks), 2)


@unittest.skipUnless(os.name == "nt", "Windows only")
class RealListener(unittest.TestCase):
    def test_hidden_window_hears_a_volume_arriving(self):
        from ctypes import wintypes
        from discrip import discevents
        with mock.patch.dict(os.environ, {"DISCRIP_DISC_EVENTS": "1"}):
            ev = discevents.listener()
        self.assertIsNotNone(ev)
        ev.changed.clear()
        hdr = (ctypes.c_uint32 * 3)(12, discevents.DBT_DEVTYP_VOLUME, 0)
        send = ctypes.windll.user32.SendMessageW
        send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        send(ev.hwnd, discevents.WM_DEVICECHANGE, discevents.DBT_DEVICEARRIVAL, ctypes.addressof(hdr))
        self.assertTrue(ev.changed.wait(2))
        ev.changed.clear()                      # a USB mouse etc. (not a volume) doesn't count
        other = (ctypes.c_uint32 * 3)(12, 5, 0)
        send(ev.hwnd, discevents.WM_DEVICECHANGE, discevents.DBT_DEVICEARRIVAL, ctypes.addressof(other))
        self.assertFalse(ev.changed.wait(0.5))


if __name__ == "__main__":
    unittest.main()
