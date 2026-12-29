"""A drive that stops on a hard-to-read spot: the status says so and counts the time, the bar
keeps moving, and the pause is left out of the rip's speed in the time left."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import makemkv, pipeline
from tests.helpers import stub_tool


class PauseMessageTests(unittest.TestCase):
    def test_message_counts_the_time(self):
        self.assertEqual(makemkv.pause_message(75),
                         "Drive is re-reading a hard-to-read spot: paused 01:15; it carries on by itself")


class PausedRipTests(unittest.TestCase):
    def setUp(self):
        self.tool = stub_tool("makemkvcon", "fake_makemkvcon.py")
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"FAKE_MAKEMKV_SETTINGS": str(self.dir / "settings.conf")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_pause_is_shown_and_recorded(self):
        info = makemkv.disc_info(self.tool, "disc:0", 0)
        seen, stats = [], {}
        with mock.patch.object(makemkv, "PAUSE_AFTER", 0.5), \
                mock.patch.dict(os.environ, {"FAKE_MAKEMKV_PAUSE": "3"}):
            makemkv.rip_title(self.tool, "disc:0", info.titles[0], self.dir / "rip", 0,
                              on_progress=lambda f, s: seen.append((f, s)), stats=stats)
        shown = [s for f, s in seen if s.startswith("Drive is re-reading")]
        self.assertTrue(shown)
        self.assertTrue(all(f == 0.25 for f, s in seen if s.startswith("Drive is re-reading")))
        self.assertEqual(len(stats["pauses"]), 1)
        self.assertEqual(stats["pauses"][0]["at"], 0.25)
        self.assertGreaterEqual(stats["pauses"][0]["seconds"], 2)

    def test_stuck_on_the_first_byte_is_seen_too(self):
        info = makemkv.disc_info(self.tool, "disc:0", 0)
        seen = []
        with mock.patch.object(makemkv, "PAUSE_AFTER", 0.5), \
                mock.patch.dict(os.environ, {"FAKE_MAKEMKV_PAUSE": "2", "FAKE_MAKEMKV_PAUSE_AT_START": "1"}):
            makemkv.rip_title(self.tool, "disc:0", info.titles[0], self.dir / "rip", 0,
                              on_progress=lambda f, s: seen.append((f, s)))
        self.assertTrue([s for f, s in seen if f == 0 and s.startswith("Drive is re-reading")])

    def test_your_pause_is_not_a_hard_to_read_spot(self):
        """Pause pressed mid-rip: MakeMKV is frozen and carries on; no stall warning, nothing recorded."""
        import threading
        from discrip import proc
        self.addCleanup(proc.resume_by_user)
        info = makemkv.disc_info(self.tool, "disc:0", 0)
        seen, stats = [], {}

        def press_pause_then_resume():
            end = time.monotonic() + 20
            while not any(f > 0 for f, s in seen) and time.monotonic() < end:
                time.sleep(0.02)
            proc.pause_by_user()
            time.sleep(2.0)                         # well past PAUSE_AFTER
            proc.resume_by_user()
        threading.Thread(target=press_pause_then_resume, daemon=True).start()
        with mock.patch.object(makemkv, "PAUSE_AFTER", 0.5):
            out = makemkv.rip_title(self.tool, "disc:0", info.titles[0], self.dir / "rip", 0,
                                    on_progress=lambda f, s: seen.append((f, s)), stats=stats)
        self.assertTrue(out.is_file())                                         # finished after Resume
        self.assertTrue([s for f, s in seen if s.startswith("Paused")])
        self.assertFalse([s for f, s in seen if s.startswith("Drive is re-reading")])
        self.assertNotIn("pauses", stats)

    def test_no_pause_no_message(self):
        info = makemkv.disc_info(self.tool, "disc:0", 0)
        seen, stats = [], {}
        makemkv.rip_title(self.tool, "disc:0", info.titles[0], self.dir / "rip", 0,
                          on_progress=lambda f, s: seen.append(s), stats=stats)
        self.assertFalse([s for s in seen if s.startswith("Drive is re-reading")])
        self.assertNotIn("pauses", stats)


class PauseAnimationTests(unittest.TestCase):
    """While the drive is paused the bar keeps moving, but the percentage stays the real one."""

    def test_marker_bounces_inside_the_empty_part(self):
        from discrip.progress import PULSE, pulse_track
        seen = set()
        for i in range(40):
            track = pulse_track(20, i / 4)
            self.assertEqual(len(track), 20)
            self.assertIn(PULSE, track)
            seen.add(track.index(PULSE))
        self.assertEqual(seen, set(range(0, 18)))         # every position, there and back

    def test_too_narrow_for_a_marker(self):
        from discrip.progress import pulse_track
        self.assertEqual(pulse_track(3, 1.0), "---")
        self.assertEqual(pulse_track(0, 1.0), "")

    def test_spinner_turns(self):
        from discrip.progress import spinner
        self.assertEqual({spinner(i / 4) for i in range(8)}, set("|/-\\"))

    def test_pause_status_is_recognised(self):
        self.assertTrue(makemkv.is_pause_status(makemkv.pause_message(75)))
        self.assertFalse(makemkv.is_pause_status("Saving to MKV file"))

    def test_bar_pulses_but_keeps_the_real_percentage(self):
        import io
        from discrip.progress import PULSE, ProgressBar
        out = io.StringIO()
        out.isatty = lambda: True
        bar = ProgressBar("Ripping", stream=out, min_interval=0)
        with mock.patch("shutil.get_terminal_size", return_value=os.terminal_size((100, 20))):
            bar.update(0.147, makemkv.pause_message(75), pulse=True)
        line = out.getvalue()
        self.assertIn(PULSE, line)
        self.assertIn(" 14.7%", line)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class PauseEtaTests(unittest.TestCase):
    """The time left measures the speed only while the drive moves."""

    def eta(self):
        clock = Clock()
        return makemkv.RipEta(clock=clock), clock

    def test_plain_speed(self):
        eta, clock = self.eta()
        eta.update(0.0001)
        clock.t = 100
        self.assertAlmostEqual(eta.update(0.1001), 900, delta=1)    # 10% in 100 s: 900 s left

    def test_the_wait_is_not_counted_as_speed(self):
        eta, clock = self.eta()
        eta.update(0.0001)
        clock.t = 100
        eta.update(0.1001)
        clock.t = 400                                               # 5 min stuck at 10%
        self.assertAlmostEqual(eta.update(0.1001, waiting=300), 900, delta=1)

    def test_a_pause_does_not_slow_the_speed_afterwards(self):
        eta, clock = self.eta()
        eta.update(0.0001)
        clock.t = 100
        eta.update(0.1001)
        clock.t = 400
        eta.pause_ended(300)
        clock.t = 500
        self.assertAlmostEqual(eta.update(0.2001), 800, delta=2)    # still 1% a second: 800 s left

    def test_too_early_and_finished(self):
        eta, clock = self.eta()
        self.assertIsNone(eta.update(0.0))
        self.assertIsNone(eta.update(0.001))
        self.assertEqual(eta.update(1.0), 0.0)

    def test_rip_reports_the_eta_before_each_progress(self):
        tool = stub_tool("makemkvcon", "fake_makemkvcon.py")
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"FAKE_MAKEMKV_SETTINGS": str(Path(d) / "settings.conf")}):
            info = makemkv.disc_info(tool, "disc:0", 0)
            calls = []
            makemkv.rip_title(tool, "disc:0", info.titles[0], Path(d) / "rip", 0,
                              on_progress=lambda f, s: calls.append(("progress", f)),
                              on_eta=lambda e: calls.append(("eta", e)))
        kinds = [k for k, _ in calls]
        self.assertTrue(kinds)
        self.assertTrue(all(kinds[i] == "eta" and kinds[i + 1] == "progress" for i in range(0, len(kinds), 2)))


class DriveActivityTests(unittest.TestCase):
    """During a pause: is the drive still being asked (a hard spot), or has it gone quiet (stuck)?"""

    def watch(self, counts):
        clock = Clock()
        values = iter(counts)
        return makemkv.DriveActivity(lambda: next(values), clock=clock), clock

    def run_samples(self, act, clock, n):
        for _ in range(n):
            act.sample()
            clock.t += makemkv.READ_SAMPLE

    def test_still_trying(self):
        act, clock = self.watch(range(100, 10_000, 2))          # 2 reads every 5 s
        self.run_samples(act, clock, 20)                         # 100 s
        clock.t -= makemkv.READ_SAMPLE
        self.assertEqual(act.reads_last_minute(), 24)            # 12 samples a minute
        self.assertEqual(act.silent_for(), 0)
        msg = makemkv.pause_message(130, act.reads_last_minute(), act.silent_for())
        self.assertTrue(msg.endswith("the drive is still trying (24 reads in the last minute)"), msg)

    def test_gone_quiet_may_be_stuck(self):
        act, clock = self.watch([100, 103] + [103] * 100)
        self.run_samples(act, clock, 2 + int(makemkv.STUCK_AFTER / makemkv.READ_SAMPLE))
        clock.t -= makemkv.READ_SAMPLE
        self.assertGreaterEqual(act.silent_for(), makemkv.STUCK_AFTER)
        self.assertEqual(act.reads_last_minute(), 0)
        msg = makemkv.pause_message(400, act.reads_last_minute(), act.silent_for())
        self.assertIn("it may be stuck (Ctrl-C stops the rip)", msg)

    def test_unknown_count_says_nothing_extra(self):
        act, clock = self.watch([None] * 10)
        self.run_samples(act, clock, 5)
        self.assertIsNone(act.reads_last_minute())
        self.assertIsNone(act.silent_for())
        self.assertTrue(makemkv.pause_message(60, None, None).endswith("it carries on by itself"))

    def test_samples_only_every_few_seconds(self):
        calls = []
        clock = Clock()
        act = makemkv.DriveActivity(lambda: calls.append(1) or 5, clock=clock)
        for _ in range(10):                                      # the watcher ticks 4 times a second
            act.sample()
            clock.t += 0.25
        self.assertEqual(len(calls), 1)

    def test_read_count_of_a_real_process(self):
        import subprocess
        import sys
        from discrip import proc
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3)"])
        try:
            import time
            time.sleep(1.0)
            a = proc.read_count(p.pid)
            time.sleep(0.5)
            b = proc.read_count(p.pid)
        finally:
            p.kill()
            p.wait()
        if a is None:
            self.skipTest("this system doesn't report read counts")
        self.assertEqual(a, b)                                   # idle: no new reads
