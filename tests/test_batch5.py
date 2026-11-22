import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import config, dubmatch, mailer, power, tracks, updates
from discrip.jobqueue import DONE, FAILED, EncodeQueue, EncodeWorker, Job
from discrip.subcheck import SubEvent, TrackReport
from tests import AWAKE_CALLS
from tests.helpers import make_config


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout):
        self.calls = [("connect", host, port)]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        FakeSMTP.sent.append(self.calls)

    def starttls(self, context):
        self.calls.append(("starttls",))

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, msg):
        self.calls.append(("send", msg["To"], msg["Subject"], msg.get_content()))


class MailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"DISCRIP_HOME": str(Path(self.tmp.name) / "home")})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = make_config(Path(self.tmp.name), email={"enabled": True, "address": "me@example.com"})
        FakeSMTP.sent = []

    def test_password_is_not_stored_as_text(self):
        mailer.save_password(self.cfg.state_dir, "abcd efgh ijkl mnop")
        raw = mailer.password_path(self.cfg.state_dir).read_bytes()
        if sys.platform == "win32":
            self.assertNotIn(b"abcd", raw)
        self.assertEqual(mailer.load_password(self.cfg.state_dir), "abcd efgh ijkl mnop")
        self.assertNotIn("abcd", (Path(self.tmp.name) / "config.toml").read_text()
                         if (Path(self.tmp.name) / "config.toml").exists() else "")
        mailer.forget_password(self.cfg.state_dir)
        self.assertEqual(mailer.load_password(self.cfg.state_dir), "")

    def test_mail_when_encodes_are_done(self):
        mailer.save_password(self.cfg.state_dir, "secret")
        jobs = [Job("a", "/tv/Show S01E01.mkv", "p", "n", label="Show S01E01", status=DONE),
                Job("b", "/tv/Show S01E02.mkv", "p", "n", label="Show S01E02", status=FAILED, error="disk full")]
        self.assertTrue(mailer.encodes_done(self.cfg, jobs, FakeSMTP))
        calls = FakeSMTP.sent[0]
        self.assertEqual(calls[0], ("connect", "smtp.gmail.com", 587))
        self.assertEqual(calls[1], ("starttls",))
        self.assertEqual(calls[2], ("login", "me@example.com", "secret"))
        _, to, subject, body = calls[3]
        self.assertEqual((to, subject), ("me@example.com", "DiscRip: Show S01E01 done, 1 failed"))
        self.assertIn("Show S01E01", body)
        self.assertIn("disk full", body)

    def test_mail_tells_what_is_done(self):
        from tests.helpers import stub_tool
        d = Path(self.tmp.name)
        out = d / "Show - S01E01 - Pilot.mkv"
        out.write_bytes(b"x" * 2048)
        Path(str(out) + ".tracks.json").write_text(json.dumps({"duration": 1440, "tracks": [
            {"type": "video", "lang": "und"},
            {"type": "audio", "lang": "eng", "name": "English (dub)"},
            {"type": "audio", "lang": "jpn", "name": "Japanese (original)"},
            {"type": "subtitles", "lang": "eng"}]}))
        raw = d / "raw.mkv"
        raw.write_bytes(b"r")
        jobs = [Job("r0", str(out), "p", "n", label="Show S01E01", status=DONE, flag="two cuts ripped",
                    started="2026-11-22 12:00:00", finished="2026-11-22 12:18:00"),
                Job(str(raw), str(d / "E02.mkv"), "p", "n", label="Show S01E02", status=FAILED, error="disk full")]
        waiting = [Job("a", "b.mkv", "p", "n", label="Show S01E03")]
        subject, body = mailer.summary(jobs, stub_tool("mkvmerge", "fake_mkvmerge.py"), waiting)
        self.assertEqual(subject, "DiscRip: Show S01E01 done, 1 failed")
        self.assertIn("1 encode(s) done, 1 failed", body)
        self.assertIn(str(out), body)
        self.assertIn("24 min long", body)
        self.assertIn("encoded in 18 min (done 12:18)", body)
        self.assertIn("Audio: English (dub), Japanese (original)", body)
        self.assertIn("Subtitles: English", body)
        self.assertIn("Check: two cuts ripped", body)
        self.assertIn("Show S01E02 FAILED", body)
        self.assertIn("disk full", body)
        self.assertIn(f"The rip is kept: {raw}", body)
        self.assertIn("Still waiting:\n  • Show S01E03", body)
        many = [Job("a", f"/x/{i}.mkv", "p", "n", label=f"Ep {i}", status=DONE) for i in range(5)]
        self.assertEqual(mailer.summary(many)[0], "DiscRip: Ep 0, Ep 1 and 3 more done")

    def test_no_password_or_switched_off(self):
        self.assertFalse(mailer.encodes_done(self.cfg, [Job("a", "b", "p", "n", status=DONE)], FakeSMTP))
        with self.assertRaises(mailer.MailError):
            mailer.send(self.cfg, "x", "y", FakeSMTP)
        off = make_config(Path(self.tmp.name))
        self.assertFalse(mailer.encodes_done(off, [Job("a", "b", "p", "n", status=DONE)], FakeSMTP))
        self.assertEqual(FakeSMTP.sent, [])

    def test_worker_mails_once_the_queue_is_empty(self):
        q = EncodeQueue(Path(self.tmp.name) / "queue.json")
        w = EncodeWorker(q, self.cfg, SimpleNamespace(), exit_when_idle=True)
        w.batch = [Job("a", "b", "p", "n", status=DONE)]
        with mock.patch.object(mailer, "encodes_done") as sent:
            w.run()
        sent.assert_called_once()
        self.assertEqual(w.batch, [])

    def test_address_needed_when_enabled(self):
        with self.assertRaises(config.ConfigError):
            make_config(Path(self.tmp.name), email={"enabled": True, "address": ""})


class UpdateTests(unittest.TestCase):
    PAGES = {
        "makemkv.com": b"<li>MakeMKV v1.18.3 (25.1.2026)</li><a>MakeMKV 2.0.0 for Windows</a><li>MakeMKV v1.18.4</li>",
        "github.com": json.dumps({"tag_name": "1.11.2"}).encode(),
        "mkvtoolnix": b"<mkvtoolnix-releases><latest-source><version>103.0</version></latest-source></mkvtoolnix-releases>",
    }

    def fetch(self, url):
        return next(v for k, v in self.PAGES.items() if k in url)

    def test_latest_versions(self):
        self.assertEqual([updates.latest_version(n, self.fetch) for n in updates.SOURCES], ["2.0.0", "1.11.2", "103.0"])

    def test_report(self):
        with mock.patch.object(updates, "installed_version", side_effect=["1.18.3", "1.11.2", ""]):
            res = updates.check(None, self.fetch)
        self.assertEqual([r.newer for r in res], [True, False, False])
        self.assertIn("2.0.0 is out (you have 1.18.3)", res[0].line())
        self.assertIn("is the latest", res[1].line())
        self.assertIn("not found", res[2].line())
        bad = updates.check(None, lambda url: (_ for _ in ()).throw(OSError("offline")))
        self.assertTrue(all("could not check" in r.line() for r in bad))

    def test_once_a_week(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(updates.due(Path(d)))
            updates.mark_checked(Path(d), [], now=1000.0)
            self.assertFalse(updates.due(Path(d), now=1000.0 + 86400))
            self.assertTrue(updates.due(Path(d), now=1000.0 + 8 * 86400))

    def test_installed_version_from_the_tool(self):
        tool = SimpleNamespace(cmd=lambda *a: ["x"])
        out = SimpleNamespace(stdout='MSG:1005,0,1,"MakeMKV v1.18.3 win(x64-release) started"', stderr="")
        with mock.patch("discrip.proc.capture", return_value=out):
            self.assertEqual(updates.installed_version("MakeMKV", SimpleNamespace(makemkvcon=tool)), "1.18.3")
        self.assertEqual(updates.installed_version("HandBrake", SimpleNamespace(handbrake=None)), "")


class PortableTests(unittest.TestCase):
    def test_switch_on_and_off(self):
        with tempfile.TemporaryDirectory() as d:
            prog, appdata = Path(d) / "DiscRip", Path(d) / "AppData"
            prog.mkdir()
            (appdata / "discrip").mkdir(parents=True)
            (appdata / "discrip" / "config.toml").write_text("x = 1")
            env = {k: v for k, v in os.environ.items() if k != "DISCRIP_HOME"}
            env.update(APPDATA=str(appdata), XDG_CONFIG_HOME=str(appdata))
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(config, "program_dir", return_value=prog):
                self.assertFalse(config.is_portable())
                where = config.set_portable(True)
                self.assertEqual(where, prog / "data")
                self.assertTrue(config.is_portable())
                self.assertEqual(config.user_config_dir(), prog / "data")
                self.assertEqual((prog / "data" / "config.toml").read_text(), "x = 1")      # copied over
                self.assertEqual(config.set_portable(False), appdata / "discrip")
                self.assertFalse((prog / config.PORTABLE_MARKER).exists())


class AwakeTests(unittest.TestCase):
    def test_nested_keep_awake(self):
        AWAKE_CALLS.clear()
        with power.keep_awake():
            with power.keep_awake():
                pass
            self.assertEqual(len(AWAKE_CALLS), 1)
        self.assertEqual(AWAKE_CALLS, [power._ES_CONTINUOUS | power._ES_SYSTEM_REQUIRED, power._ES_CONTINUOUS])
        AWAKE_CALLS.clear()
        with power.keep_awake(False):
            pass
        self.assertEqual(AWAKE_CALLS, [])


class QueueMoveTests(unittest.TestCase):
    def test_move(self):
        with tempfile.TemporaryDirectory() as d:
            q = EncodeQueue(Path(d) / "q.json")
            jobs = [q.add(Job(f"s{i}", f"d{i}", "p", "n", label=str(i))) for i in range(4)]
            ids = lambda: [j.label for j in q.jobs]  # noqa: E731
            self.assertTrue(q.move([jobs[3].id], 0))
            self.assertEqual(ids(), ["3", "0", "1", "2"])
            self.assertTrue(q.move([jobs[3].id], 4))                     # to the end
            self.assertEqual(ids(), ["0", "1", "2", "3"])
            self.assertTrue(q.move([jobs[0].id, jobs[1].id], 3))         # two rows down, between 2 and 3
            self.assertEqual(ids(), ["2", "0", "1", "3"])
            self.assertFalse(q.move([jobs[2].id], 0))                    # already there
            self.assertEqual([j.label for j in EncodeQueue(Path(d) / "q.json").jobs], ["2", "0", "1", "3"])
            self.assertEqual(q.next_pending().label, "2")


def cues(times, length=2.0):
    return [SubEvent(t, t + length) for t in times]


class DubTimingTests(unittest.TestCase):
    def curve(self, speech, total=600.0):
        steps = int(total / dubmatch.STEP)
        loud = [0.5] * steps
        for t in speech:
            for i in range(int(t / dubmatch.STEP), int((t + 2.0) / dubmatch.STEP)):
                loud[i] = 3.0
        return loud

    def test_track_that_follows_the_voices_wins(self):
        voices = [10 + 9 * i for i in range(60)]
        curve = self.curve(voices)
        dub = cues(voices)
        other = cues([t + 4.5 for t in voices])             # translated from the original: other timing
        self.assertGreater(dubmatch.score(dub, curve, 0.0), dubmatch.score(other, curve, 0.0) + dubmatch.MARGIN)
        scores = {1: dubmatch.score(dub, curve, 0.0), 2: dubmatch.score(other, curve, 0.0)}
        self.assertEqual(dubmatch.winner([1, 2], scores), 1)
        self.assertIsNone(dubmatch.winner([1, 2], {1: 0.50, 2: 0.48}))         # too close: count lines
        self.assertIsNone(dubmatch.winner([1, 2], {1: 0.9}))

    def test_loudness(self):
        quiet, loud = [0] * 2000, [10000, -10000] * 1000
        curve = dubmatch.loudness(quiet + loud)
        self.assertEqual(len(curve), 2)
        self.assertLess(curve[0], curve[1])

    def test_timing_scores_listen_to_the_same_language(self):
        voices = [10 + 9 * i for i in range(60)]
        reports = [TrackReport(1, 3, "dan", events=cues(voices)), TrackReport(2, 4, "dan", events=cues([t + 4.5 for t in voices])),
                   TrackReport(3, 5, "eng", events=cues(voices))]
        asked = []

        def decode(audio, start, seconds):
            asked.append((audio, start))
            samples = []
            for i in range(int(600 / dubmatch.STEP)):
                on = any(v <= i * dubmatch.STEP < v + 2 for v in voices)
                samples += [8000, -8000] * 1000 if on else [50, -50] * 1000
            return samples
        with mock.patch("discrip.subcheck.audio_tracks", return_value=[(1, "jpn", ""), (2, "dan", "")]):
            scores = dubmatch.timing_scores(None, Path("x.mkv"), reports, decode=decode)
        self.assertEqual(asked, [(2, 0.0)])                           # only Danish has two subtitles + audio
        self.assertEqual(dubmatch.winner([1, 2], scores), 1)
        self.assertNotIn(3, scores)
        with mock.patch("discrip.subcheck.audio_tracks", return_value=[(1, "jpn", "")]):
            self.assertEqual(dubmatch.timing_scores(None, Path("x.mkv"), reports, decode=decode), {})

    def test_choice_uses_timing_then_lines(self):
        choice = tracks.TrackChoice(expected={"subtitle": ["dan", "dan", "eng", "eng"]}, by_lines=[[1, 2], [3, 4]])
        out = tracks.apply_line_counts(choice, {1: 900, 2: 500, 3: 100, 4: 700}, {1: 0.2, 2: 0.9})
        self.assertEqual(out.subtitles, [2, 4])                       # timing for Danish, lines for English
        self.assertEqual(out.decided, "timing")


if __name__ == "__main__":
    unittest.main()
