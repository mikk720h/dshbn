import json
import os
import tempfile
import threading
import time
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import cli, makemkv, pipeline, series
from discrip.jobqueue import DONE, FAILED, PENDING, RUNNING, EncodeQueue, EncodeWorker, Job, run_job
from discrip.tools import Toolset
from discrip.verify import VerifyError
from tests.helpers import FIXTURES, make_config, stub_cmdline, stub_tool

PRESET = FIXTURES / "handbrake" / "my-preset.json"


def toolset():
    return Toolset(stub_tool("makemkvcon", "fake_makemkvcon.py"), stub_tool("handbrake", "fake_handbrake.py"),
                   stub_tool("mkvmerge", "fake_mkvmerge.py"), None)


def ep(name, minutes, playlist, segments):
    return {"name": name, "duration": f"0:{minutes:02d}:00", "size": "5 GB", "bytes": 5_000_000_000,
            "chapters": 8, "file": playlist, "segments": segments, "streams": [
                ["Video", "", "", "V_MPEG4/ISO/AVC", "MPEG-4 AVC", 0, ""],
                ["Audio", "dan", "Danish", "A_AC3", "DD", 0, "2.0"],
                ["Subtitles", "dan", "Danish", "S_HDMV/PGS", "PGS", 0, ""]]}


SERIES_DISC = {"name": "Matador", "volume": "MATADOR_D1", "titles": [
    ep("Ep A", 50, "00001.mpls", "10,11"), ep("Ep B", 52, "00002.mpls", "20,21"),
    ep("Ep C", 49, "00003.mpls", "30,31"), ep("Ep D", 51, "00004.mpls", "40,41"),
    {**ep("Play all", 0, "00005.mpls", "10,11,20,21,30,31,40,41"), "duration": "3:22:00"},
    ep("Bonus", 8, "00006.mpls", "90"),
]}


class ScriptedUI(pipeline.UI):
    def __init__(self, titles=None, confirm=None, text=None, review=True, edit=None, keep_session=True,
                 languages=None):
        self._titles, self._confirm, self._text, self._review, self._edit = titles, confirm, text or {}, review, edit
        self._keep_session = keep_session
        self._languages = languages
        self.asked = []
        self.language_asks = []

    def ask_languages(self, question, offered, suggested):
        self.asked.append(("languages", question))
        self.language_asks.append((question, list(offered), list(suggested)))
        return suggested if self._languages == "suggested" else self._languages

    def ask_titles(self, candidates, why):
        self.asked.append(("titles", why))
        return self._titles

    def confirm(self, question, default=True):
        self.asked.append(("confirm", question))
        if question.startswith("Continue the series session"):
            return self._keep_session
        return self._confirm

    def ask_text(self, question, default=""):
        self.asked.append(("text", question))
        return self._text.get(question, default) if self._text is not None else None

    def review_episodes(self, plans, show, naming, first_episode, session):
        self.asked.append(("review", [p.code for p in plans if p.include]))
        if self._edit:
            self._edit(plans)
        return self._review


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.home = self.dir / "home"
        self.env = mock.patch.dict(os.environ, {
            "DISCRIP_HOME": str(self.home),
            "FAKE_MAKEMKV_SETTINGS": str(self.dir / "makemkv" / "settings.conf"),
        })
        self.env.start()
        # The fake drive is /dev/sr0; on Windows that falls back to "the only optical drive", i.e. a real
        # disc in this PC's drive would be hashed (wrong disc type, ContentHash, known discs). Never look.
        self.no_mount = mock.patch("discrip.discid.find_mount_point", return_value=None)
        self.no_mount.start()
        self.addCleanup(self.no_mount.stop)
        self.cfg = make_config(self.dir, handbrake={"preset_file": str(PRESET), "preset_name": "My Preset"})
        self.tools = toolset()
        self.queue = EncodeQueue(self.cfg.state_dir / "queue.json")

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def use_disc(self, disc):
        path = self.dir / "disc.json"
        path.write_text(json.dumps(disc))
        os.environ["FAKE_MAKEMKV_DISC"] = str(path)
        self.addCleanup(os.environ.pop, "FAKE_MAKEMKV_DISC", None)

    def run_worker(self):
        w = EncodeWorker(self.queue, self.cfg, self.tools, exit_when_idle=True)
        w.start()
        w.join(60)
        self.assertFalse(w.is_alive())


# --------------------------------------------------------------------------- queue

class QueueTests(Base):
    def test_persist_recover_retry_clear(self):
        a = self.queue.add(Job("a.mkv", "A.mkv", "p.json", "P"))
        b = self.queue.add(Job("b.mkv", "B.mkv", "p.json", "P"))
        self.queue.update(a, status=RUNNING)
        self.queue.update(b, status=FAILED, error="x")
        q2 = EncodeQueue(self.cfg.state_dir / "queue.json")          # "restart"
        self.assertEqual(q2.recover(), 1)
        self.assertEqual(q2.get(a.id).status, PENDING)
        self.assertEqual(q2.retry_failed(), 1)
        self.assertEqual(q2.get(b.id).status, PENDING)
        q2.update(q2.get(a.id), status=DONE)
        self.assertEqual(q2.clear_done(), 1)
        self.assertEqual([j.id for j in EncodeQueue(self.cfg.state_dir / "queue.json").jobs], [b.id])

    def test_clear_failed_remove_and_rename(self):
        a = self.queue.add(Job(src="a.mkv", dst=str(self.dir / "m" / "Alien (1979)" / "Alien (1979).mkv"),
                               preset_file="p", preset_name="n", label="Alien (1979)"))
        b = self.queue.add(Job(src="b.mkv", dst=str(self.dir / "b.mkv"), preset_file="p", preset_name="n"))
        c = self.queue.add(Job(src="c.mkv", dst=str(self.dir / "c.mkv"), preset_file="p", preset_name="n"))
        self.queue.update(b, status=FAILED, error="raw file is gone")
        self.queue.update(c, status=RUNNING)
        self.assertEqual(self.queue.clear_failed(), 1)
        self.assertEqual([j.id for j in EncodeQueue(self.queue.path).jobs], [a.id, c.id])
        self.assertFalse(self.queue.remove(c))                 # never a running job
        # rename a finished movie: file and its folder move
        Path(a.dst).parent.mkdir(parents=True)
        Path(a.dst).write_bytes(b"x")
        Path(a.dst).with_suffix(".da.srt").write_text("1")
        self.queue.update(a, status=DONE)
        from discrip.jobqueue import rename_job
        rename_job(self.queue, a, "Aliens: Director's Cut (1986)")
        new = self.dir / "m" / "Aliens - Director's Cut (1986)" / "Aliens - Director's Cut (1986).mkv"
        self.assertTrue(new.is_file())
        self.assertTrue(new.with_suffix(".da.srt").is_file())  # its subtitles go with it
        self.assertEqual((Path(a.dst), a.label), (new, "Aliens - Director's Cut (1986)"))
        self.assertFalse((self.dir / "m" / "Alien (1979)").exists())
        self.assertTrue(self.queue.remove(a))
        self.assertTrue(new.is_file())                         # removing from the list keeps the file
        # a folder with its TMDB id: renamed too, and the id (of the old film) goes
        tagged = self.dir / "m" / "Alien (1979) [tmdbid-348]" / "Alien (1979).mkv"
        tagged.parent.mkdir(parents=True)
        tagged.write_bytes(b"x")
        d = self.queue.add(Job(src="d.mkv", dst=str(tagged), preset_file="p", preset_name="n", label="Alien"))
        self.queue.update(d, status=DONE)
        rename_job(self.queue, d, "Aliens (1986)")
        self.assertTrue((self.dir / "m" / "Aliens (1986)" / "Aliens (1986).mkv").is_file())
        self.assertFalse(tagged.parent.exists())
        # undo: the old name and the old folder with its id are back, also after a restart
        from discrip.jobqueue import can_undo_rename, undo_rename
        again = EncodeQueue(self.queue.path)
        d = again.get(d.id)
        self.assertTrue(can_undo_rename(d))
        undo_rename(again, d)
        self.assertTrue(tagged.is_file())
        self.assertEqual((d.dst, d.label), (str(tagged), "Alien"))
        self.assertFalse((self.dir / "m" / "Aliens (1986)").exists())
        self.assertFalse(can_undo_rename(d))                   # once
        rename_job(again, d, "Aliens (1986)")
        tagged.parent.mkdir()
        tagged.write_bytes(b"another film")                    # the old name is taken: nothing is overwritten
        with self.assertRaises(ValueError):
            undo_rename(again, d)
        self.assertEqual(tagged.read_bytes(), b"another film")
        again.update(d, dst=str(self.dir / "moved.mkv"))       # moved by something else since
        self.assertFalse(can_undo_rename(d))

    def test_broken_queue_file_is_moved_aside(self):
        p = self.cfg.state_dir / "queue.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{not json")
        self.assertEqual(EncodeQueue(p).jobs, [])
        self.assertTrue(p.with_suffix(".broken.json").exists())


class WorkerTests(Base):
    def raw(self, duration=8177):
        src = self.dir / "raw" / "x_t00.mkv"
        src.parent.mkdir(exist_ok=True)
        src.write_bytes(b"\0" * 2048)
        Path(str(src) + ".tracks.json").write_text(json.dumps({"duration": duration, "tracks": [
            {"type": "video", "lang": "und"}, {"type": "audio", "lang": "dan"}, {"type": "subtitles", "lang": "dan"}]}))
        return src

    def job(self, src, expected=8177, **kw):
        return Job(str(src), str(self.dir / "out" / "X (2000)" / "X (2000).mkv"), str(PRESET), "My Preset",
                   expected_duration=expected, label="X (2000)", **kw)

    def _wait(self, cond, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def test_an_encode_windows_blocks_is_tried_again(self):
        from discrip import jobqueue, proc
        real, blocks = jobqueue.encode_job, [2]

        def encode(*a, **kw):
            if blocks[0]:
                blocks[0] -= 1
                raise proc.Blocked("HandBrakeCLI.exe")
            return real(*a, **kw)
        job = self.queue.add(self.job(self.raw()))
        w = EncodeWorker(self.queue, self.cfg, self.tools)
        w.BLOCKED_WAIT = 0
        with mock.patch.object(jobqueue, "encode_job", encode):
            w.start()
            try:
                self.assertTrue(self._wait(lambda: self.queue.get(job.id).status == DONE))
                self.assertEqual(self.queue.get(job.id).attempts, 1)
                blocks[0] = 99                                          # never let through: it stops trying
                job = self.queue.add(self.job(self.raw()))
                self.assertTrue(self._wait(lambda: self.queue.get(job.id).status == FAILED))
                self.assertIn("Windows blocked HandBrakeCLI.exe", self.queue.get(job.id).error)
            finally:
                w.stop()

    def test_no_new_encode_while_a_disc_rips(self):
        job = self.queue.add(self.job(self.raw()))
        w = EncodeWorker(self.queue, self.cfg, self.tools)
        try:
            with self.queue.ripping():
                w.start()
                time.sleep(1.5)
                self.assertEqual(self.queue.get(job.id).status, PENDING)     # waits for the rip
            self.assertTrue(self._wait(lambda: self.queue.get(job.id).status == DONE))   # then goes
        finally:
            w.stop()
            w.join(30)

    def test_running_encode_is_paused_during_a_rip(self):
        from discrip import proc
        job = self.queue.add(self.job(self.raw()))
        seen = []
        real = pipeline._rip_and_verify

        def rip_and_look(*a, **kw):
            seen.append([proc.is_paused(p) for p in list(proc._active) if "fake_handbrake" in " ".join(p.args)])
            return real(*a, **kw)
        with mock.patch.dict(os.environ, {"FAKE_HB_SLOW": "0.6"}):
            w = EncodeWorker(self.queue, self.cfg, self.tools)
            w.start()
            try:
                self.assertTrue(self._wait(lambda: self.queue.get(job.id).status == RUNNING))
                time.sleep(0.5)                                         # HandBrake is under way
                with mock.patch.object(pipeline, "_rip_and_verify", rip_and_look):
                    pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999),
                                      ScriptedUI())
                self.assertEqual(seen, [[True]])                        # frozen while the disc ripped
                self.assertFalse([p for p in list(proc._active) if proc.is_paused(p)])
                self.assertTrue(self._wait(lambda: self.queue.get(job.id).status == DONE, 60))   # then done
            finally:
                w.stop()
                w.join(30)

    def test_encode_while_ripping_setting(self):
        self.cfg.behavior.encode_while_ripping = True
        job = self.queue.add(self.job(self.raw()))
        w = EncodeWorker(self.queue, self.cfg, self.tools)
        try:
            with self.queue.ripping():
                w.start()
                self.assertTrue(self._wait(lambda: self.queue.get(job.id).status == DONE))
        finally:
            w.stop()
            w.join(30)

    def test_empty_picked_subtitle_is_flagged(self):
        src = self.raw()
        side = Path(str(src) + ".tracks.json")
        info = json.loads(side.read_text())
        info["tracks"][2]["lines"] = 0
        info["tracks"][2]["codec"] = "PGS"
        side.write_text(json.dumps(info))
        job = self.job(src, subtitle_tracks=[1])
        run_job(job, self.cfg, self.tools)
        self.assertIn("subtitle 1 is empty", job.flag)

    def test_success_deletes_raw(self):
        src = self.raw()
        job = self.job(src)
        out = run_job(job, self.cfg, self.tools)
        self.assertTrue(out.is_file())
        self.assertFalse(src.exists())
        self.assertFalse(list(out.parent.glob("*.part")))                  # only the whole file in the library
        side = json.loads((self.cfg.paths.rip_dir / ".encoding" / f"{job.id}.incomplete.mkv.tracks.json").read_text())
        self.assertEqual([t.get("name") for t in side["tracks"] if t["type"] == "audio"], ["Danish"])   # named

    def test_verify_failure_keeps_raw(self):
        src = self.raw(duration=8177)
        with self.assertRaises(VerifyError):
            run_job(self.job(src, expected=9000), self.cfg, self.tools)
        self.assertTrue(src.exists())
        self.assertTrue(list(self.cfg.paths.rip_dir.glob("*.CHECK-ME.mkv")))   # kept to look at, outside
        self.assertFalse(list((self.dir / "out").rglob("*.mkv")))               # the library

    def test_library_only_sees_the_finished_file(self):
        from discrip import jobqueue
        seen = []
        real = jobqueue.into_library

        def look(work, dst, *a, **kw):           # the moment the file goes in, it has been checked
            seen.append((sorted(p.name for p in (self.dir / "out").rglob("*")), work.parent.name))
            return real(work, dst, *a, **kw)
        with mock.patch.object(jobqueue, "into_library", side_effect=look):
            out = run_job(self.job(self.raw()), self.cfg, self.tools)
        self.assertEqual(seen, [([], ".encoding")])                         # nothing in the library before
        self.assertEqual(sorted(p.name for p in (self.dir / "out").rglob("*")), ["X (2000)", "X (2000).mkv"])
        self.assertEqual(out, self.dir / "out" / "X (2000)" / "X (2000).mkv")

    def test_library_on_another_drive_gets_a_whole_file(self):
        from discrip import jobqueue
        work = self.dir / "w.mkv"
        work.write_bytes(b"abc")
        dst = self.dir / "lib" / "A.mkv"
        real = os.replace
        parts = []

        def other_drive(a, b):
            if Path(a) == work:
                raise OSError(18, "Invalid cross-device link")
            parts.append(Path(a).name)
            return real(a, b)
        with mock.patch.object(jobqueue.os, "replace", side_effect=other_drive):
            out = jobqueue.into_library(work, dst, job=(job := Job("a", str(dst), "p", "n")))
        self.assertEqual((job.step.done, job.step.total), (3, 3))              # the window can show how far it is
        self.assertNotIn("step", asdict(job))                                  # and it isn't saved
        self.assertEqual((out, out.read_bytes(), work.exists(), parts), (dst, b"abc", False, ["A.mkv.part"]))

    def test_library_away_for_a_moment_is_tried_again(self):
        from discrip import jobqueue
        work = self.dir / "w.mkv"
        work.write_bytes(b"abc")
        dst = self.dir / "lib" / "A.mkv"
        real, calls = Path.mkdir, []

        def flaky(path, *a, **kw):
            if path == dst.parent and len(calls) < 2:
                calls.append(1)
                raise OSError("the network name is no longer available")
            return real(path, *a, **kw)
        with mock.patch.object(Path, "mkdir", flaky):
            self.assertEqual(jobqueue.into_library(work, dst, wait=0.01), dst)
        with mock.patch.object(Path, "mkdir", side_effect=OSError("gone")):
            work.write_bytes(b"x")
            with self.assertRaises(OSError) as e:
                jobqueue.into_library(work, self.dir / "lib2" / "B.mkv", wait=0.01)
            self.assertIn("Retry puts it there without encoding it again", str(e.exception))
        self.assertTrue(work.exists())                                       # the encode is kept

    def test_retry_after_the_library_was_away_does_not_encode_again(self):
        from discrip import jobqueue
        job = self.queue.add(self.job(self.raw()))
        log = self.dir / "hb.log"
        with mock.patch.dict(os.environ, {"FAKE_HB_LOG": str(log)}), \
                mock.patch.object(jobqueue, "MOVE_TRIES", 1), \
                mock.patch.object(jobqueue, "into_library", side_effect=OSError("library away")):
            self.run_worker()
        job = self.queue.get(job.id)
        self.assertEqual((job.status, job.stage), (FAILED, "moving"))
        self.assertTrue(Path(job.work).is_file())
        self.assertEqual(len(log.read_text().splitlines()), 1)
        self.queue.retry_failed()
        with mock.patch.dict(os.environ, {"FAKE_HB_LOG": str(log)}):
            self.run_worker()
        job = self.queue.get(job.id)
        self.assertEqual(job.status, DONE, job.error)
        self.assertTrue(Path(job.dst).is_file())
        self.assertEqual(len(log.read_text().splitlines()), 1)              # HandBrake ran once only

    def test_next_encode_starts_while_the_last_is_checked(self):
        from discrip import jobqueue
        first = self.queue.add(self.job(self.raw()))
        src2 = self.dir / "raw2" / "y_t00.mkv"
        src2.parent.mkdir()
        src2.write_bytes(b"\0" * 2048)
        Path(str(src2) + ".tracks.json").write_text((self.dir / "raw" / "x_t00.mkv.tracks.json").read_text())
        second = self.queue.add(Job(str(src2), str(self.dir / "out" / "Y.mkv"), str(PRESET), "My Preset",
                                    expected_duration=8177, label="Y"))
        release, order = threading.Event(), []
        real = jobqueue.finish_job

        def slow_check(job, *a, **kw):
            order.append(("check", job.label))
            if job.id == first.id:
                release.wait(30)
            return real(job, *a, **kw)
        real_encode = jobqueue.encode_job

        def encode(job, *a, **kw):
            order.append(("encode", job.label))
            out = real_encode(job, *a, **kw)
            if job.id == second.id:
                release.set()
            return out
        with mock.patch.object(jobqueue, "finish_job", side_effect=slow_check), \
                mock.patch.object(jobqueue, "encode_job", side_effect=encode):
            self.run_worker()
        self.assertEqual(order[:3], [("encode", "X (2000)"), ("check", "X (2000)"), ("encode", "Y")])
        self.assertEqual([self.queue.get(j.id).status for j in (first, second)], [DONE, DONE])

    def test_existing_output_not_overwritten(self):
        dst = self.dir / "out" / "X (2000)" / "X (2000).mkv"
        dst.parent.mkdir(parents=True)
        dst.write_text("keep me")
        out = run_job(self.job(self.raw()), self.cfg, self.tools)
        self.assertEqual(out.name, "X (2000) - 2.mkv")
        self.assertEqual(dst.read_text(), "keep me")

    def test_worker_marks_failures_and_continues(self):
        bad = self.queue.add(Job(str(self.dir / "missing.mkv"), str(self.dir / "o.mkv"), str(PRESET), "My Preset"))
        good = self.queue.add(self.job(self.raw()))
        self.run_worker()
        self.assertEqual((self.queue.get(bad.id).status, self.queue.get(good.id).status), (FAILED, DONE))

    def test_interrupted_encode_is_requeued(self):
        job = self.queue.add(self.job(self.raw()))
        with mock.patch.dict(os.environ, {"FAKE_HB_SLOW": "1"}):
            w = EncodeWorker(self.queue, self.cfg, self.tools, exit_when_idle=True)
            w.start()
            for _ in range(100):
                if self.queue.get(job.id).status == RUNNING:
                    break
                time.sleep(0.05)
            time.sleep(0.3)
            w.stop()
            from discrip import proc
            proc.kill_all()
            w.join(30)
        self.assertEqual(self.queue.get(job.id).status, PENDING)
        self.assertTrue(Path(job.src).exists())
        self.assertFalse(list((self.dir / "out").rglob("*.mkv")))


class ShutdownOptionTests(Base):
    def test_queue_run_shutdown(self):
        import argparse
        from tests import POWER_CALLS
        POWER_CALLS.clear()
        args = argparse.Namespace(retry=False, clear=False, clear_failed=False, run=True, shutdown=True)
        with mock.patch.object(cli, "detect_tools", return_value=self.tools):
            self.assertEqual(cli.cmd_queue(self.cfg, args), 0)
        self.assertEqual(len(POWER_CALLS), 1)
        args.shutdown = False
        with mock.patch.object(cli, "detect_tools", return_value=self.tools):
            cli.cmd_queue(self.cfg, args)
        self.assertEqual(len(POWER_CALLS), 1)


# --------------------------------------------------------------------------- movie pipeline

class MoviePipelineTests(Base):
    def test_rip_encode_organize(self):
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999), ScriptedUI())
        self.assertEqual(len(res.jobs), 1)
        self.assertEqual(Path(res.jobs[0].dst), self.dir / "movies" / "The Matrix (1999)" / "The Matrix (1999).mkv")
        self.run_worker()
        self.assertTrue(Path(res.jobs[0].dst).is_file())
        self.assertFalse(Path(res.ripped[0]).exists())               # raw deleted after verified encode
        # MakeMKV settings were restored (file only had our keys -> keys removed again)
        conf = self.dir / "makemkv" / "settings.conf"
        self.assertNotIn("app_DefaultSelectionString", conf.read_text() if conf.exists() else "")
        known = json.loads((self.cfg.state_dir / "known_discs.json").read_text())
        self.assertEqual(known["label:THE_MATRIX"]["titles"][0]["source_file"], "00800.mpls")
        self.assertEqual(known["label:THE_MATRIX"]["name"], "")      # only the label's name: looked up again next time

    def test_dvd_and_bluray_get_their_own_preset(self):
        self.cfg = make_config(self.dir, handbrake={"preset_file": str(PRESET), "preset_name": "My Preset",
                                                    "dvd_preset_file": str(PRESET), "dvd_preset_name": "Bad Preset"})
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999), ScriptedUI())
        self.assertEqual(res.jobs[0].preset_name, "My Preset")              # "Blu-ray disc"
        from tests.stubs.fake_makemkvcon import DISC
        self.use_disc({**DISC, "type": "DVD disc"})
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999), ScriptedUI())
        self.assertEqual(res.jobs[0].preset_name, "Bad Preset")

    def test_auto_output_ext_follows_each_preset(self):
        data = json.loads(PRESET.read_text())
        mp4 = {**data["PresetList"][0]["ChildrenArray"][0], "PresetName": "DVD", "FileFormat": "av_mp4"}
        data["PresetList"][0]["ChildrenArray"].append(mp4)
        presets = self.dir / "presets.json"
        presets.write_text(json.dumps(data))
        self.cfg = make_config(self.dir, handbrake={"preset_file": str(presets), "preset_name": "My Preset",
                                                    "dvd_preset_name": "DVD", "output_ext": "auto"})
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999), ScriptedUI())
        self.assertEqual(Path(res.jobs[0].dst).suffix, ".mkv")                 # Blu-ray: MKV preset
        from tests.stubs.fake_makemkvcon import DISC
        self.use_disc({**DISC, "type": "DVD disc"})
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(name="Dvd Film", year=2001),
                                ScriptedUI())
        self.assertEqual(Path(res.jobs[0].dst), self.dir / "movies" / "Dvd Film (2001)" / "Dvd Film (2001).mp4")
        self.run_worker()
        self.assertTrue(Path(res.jobs[0].dst).is_file())
        self.assertEqual(self.queue.get(res.jobs[0].id).status, DONE)

    def test_dvd_without_dvd_preset_uses_main_preset(self):
        from tests.stubs.fake_makemkvcon import DISC
        self.use_disc({**DISC, "type": "DVD disc"})
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999), ScriptedUI())
        self.assertEqual(res.jobs[0].preset_name, "My Preset")

    def test_one_time_extra_language_is_ripped_and_encoded(self):
        def langs(path, kind="audio"):
            data = json.loads(Path(str(path) + ".tracks.json").read_text())
            return [t["lang"] for t in data["tracks"] if t["type"] == kind]

        res = pipeline.rip_disc(self.cfg, self.tools, self.queue,
                                pipeline.RipOptions(year=1999, extra_languages=["ger"]), ScriptedUI())
        self.assertIn("ger", langs(res.ripped[0]))
        self.assertIn("ger", langs(res.ripped[0], "subtitles"))
        self.assertEqual(res.jobs[0].extra_languages, ["ger"])
        self.assertEqual(self.cfg.languages.audio, ["dan", "eng"])           # config itself untouched
        self.assertEqual(EncodeQueue(self.queue.path).jobs[0].extra_languages, ["ger"])   # survives a restart
        self.run_worker()
        self.assertEqual(self.queue.get(res.jobs[0].id).status, DONE)
        # the fake encoder's track list stays in rip_dir/.encoding under the .incomplete name
        self.assertIn("ger", langs(self.cfg.paths.rip_dir / ".encoding" / f"{res.jobs[0].id}.incomplete.mkv"))

    def test_without_extra_language_german_is_dropped(self):
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999), ScriptedUI())
        data = json.loads(Path(str(res.ripped[0]) + ".tracks.json").read_text())
        self.assertNotIn("ger", [t["lang"] for t in data["tracks"]])
        self.assertEqual(res.jobs[0].extra_languages, [])

    def test_interrupted_movie_disc_rips_only_the_missing_title(self):
        real = pipeline._rip_and_verify
        count = []

        def stop_after_one(*a, **kw):
            if count:
                raise pipeline.Cancelled("closed")
            count.append(1)
            return real(*a, **kw)
        opts = pipeline.RipOptions(year=1999, titles=[0, 1])
        with mock.patch.object(pipeline, "_rip_and_verify", stop_after_one), self.assertRaises(pipeline.Cancelled):
            pipeline.rip_disc(self.cfg, self.tools, self.queue, opts, ScriptedUI())
        self.assertEqual(len(self.queue.jobs), 1)
        ui = ScriptedUI()
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, opts, ui)
        self.assertEqual(len(res.jobs), 1)
        self.assertNotEqual(res.jobs[0].title_key, self.queue.jobs[0].title_key)     # the other title
        self.assertTrue(any(kind == "confirm" and "already ripped" in q for kind, q in ui.asked))
        # a raw file that is gone doesn't count as ripped
        for j in self.queue.jobs:
            Path(j.src).unlink(missing_ok=True)
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, opts, ScriptedUI())
        self.assertEqual(len(res.jobs), 2)

    def test_read_errors_flag_the_disc(self):
        with mock.patch.dict(os.environ, {"FAKE_MAKEMKV_READ_ERRORS": "4"}):
            res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999), ScriptedUI())
        self.assertIn("4 read errors", res.flagged)
        self.assertIn("clean the disc", res.flagged)
        with mock.patch.dict(os.environ, {"FAKE_MAKEMKV_READ_ERRORS": "1"}):
            res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999),
                                    ScriptedUI(confirm=True))
        self.assertNotIn("read errors", res.flagged)                       # one recovered error: just logged

    def test_disc_without_wanted_audio_asks_to_keep_what_it_has(self):
        from tests.stubs.fake_makemkvcon import DISC
        jpn = {**DISC, "titles": [{**DISC["titles"][0], "streams": [
            ["Video", "", "", "V_MPEG4/ISO/AVC", "MPEG-4 AVC", 0, ""],
            ["Audio", "jpn", "Japanese", "A_AC3", "DD", 0, "5.1"],
            ["Subtitles", "eng", "English", "S_HDMV/PGS", "PGS", 0, ""]]}]}
        self.use_disc(jpn)
        ui = ScriptedUI()                                                  # nobody answers: keep it
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999), ui)
        self.assertTrue(any("only jpn" in q for kind, q in ui.asked if kind == "confirm"))
        side = json.loads(Path(str(res.ripped[0]) + ".tracks.json").read_text())
        self.assertEqual([t["lang"] for t in side["tracks"] if t["type"] == "audio"], ["jpn"])
        with self.assertRaises(VerifyError):                               # "no": a rip without sound
            pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999),
                              ScriptedUI(confirm=False))

    def _other_language_disc(self, tmdb_answer):
        from dataclasses import replace
        from tests.stubs.fake_makemkvcon import DISC
        akira = {**DISC, "titles": [{**DISC["titles"][0], "streams": [
            ["Video", "", "", "V_MPEG4/ISO/AVC", "MPEG-4 AVC", 0, ""],
            ["Audio", "fre", "French", "A_AC3", "DD", 0, "5.1"],          # a dub listed first
            ["Audio", "eng", "English", "A_AC3", "DD", 0, "5.1"],
            ["Audio", "jpn", "Japanese", "A_AC3", "DD", 0, "5.1"],
            ["Subtitles", "eng", "English", "S_HDMV/PGS", "PGS", 0, ""],
            ["Subtitles", "jpn", "Japanese", "S_HDMV/PGS", "PGS", 0, ""]]}]}
        self.use_disc(akira)
        self.cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k" * 32))
        return [mock.patch.object(pipeline, "_tmdb_film_language", return_value=tmdb_answer),
                mock.patch.object(pipeline.series, "name_kind", return_value=("movie", "test")),
                mock.patch.object(pipeline.series, "tmdb_info", return_value=("", "", None)),
                mock.patch("urllib.request.urlopen", side_effect=OSError("no network in tests"))]

    def _rip(self, ui):
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1988), ui)
        side = json.loads(Path(str(res.ripped[0]) + ".tracks.json").read_text())
        return res, {k: [t["lang"] for t in side["tracks"] if t["type"] == k] for k in ("audio", "subtitles")}

    def test_film_made_in_another_language_asks_to_keep_it_too(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            for p in self._other_language_disc(("jpn", "TMDB: Akira, made in JP")):
                stack.enter_context(p)
            ui = ScriptedUI(languages="suggested")                         # keep what's ticked: Japanese
            res, kept = self._rip(ui)
            self.assertEqual(len(ui.language_asks), 1)                     # asked once, not again after
            question, offered, suggested = ui.language_asks[0]
            self.assertIn("originally in Japanese", question)
            self.assertIn("Are you sure you don't want Japanese too?", question)
            self.assertEqual((offered, suggested), ([("fre", True, False), ("jpn", True, True)], ["jpn"]))
            self.assertIn("jpn", kept["audio"])
            self.assertEqual(res.jobs[0].extra_languages, ["jpn"])
            # subtitles only
            res, kept = self._rip(ScriptedUI(languages=["jpn/s"]))
            self.assertNotIn("jpn", kept["audio"])
            self.assertEqual(res.jobs[0].extra_languages, ["jpn/s"])
            # nothing ticked: ripped with yours only
            res, kept = self._rip(ScriptedUI(languages=[]))
            self.assertNotIn("jpn", kept["audio"])

    def test_a_shows_other_discs_use_your_first_answer(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            for p in self._other_language_disc(("jpn", "TMDB: Akira, made in JP")):
                stack.enter_context(p)
            store = series.SessionStore(self.cfg.state_dir)
            s = store.start("The Matrix", 1)                               # the disc is THE_MATRIX
            s.language_answer = []                                         # you said no on disc 1
            store.save(s)
            ui = ScriptedUI(languages="suggested")
            res, kept = self._rip(ui)
            self.assertEqual(ui.language_asks, [])                         # not asked again
            self.assertNotIn("jpn", kept["audio"])
            s.language_answer = ["jpn"]                                    # you said yes on disc 1
            store.save(s)
            ui = ScriptedUI(languages=[])
            res, kept = self._rip(ui)
            self.assertEqual(ui.language_asks, [])
            self.assertIn("jpn", kept["audio"])
            self.assertEqual(res.jobs[0].extra_languages, ["jpn"])

    def test_when_tmdb_cant_tell_the_discs_other_languages_are_offered(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            for p in self._other_language_disc(("", "")):                 # TMDB doesn't know it
                stack.enter_context(p)
            ui = ScriptedUI(languages=["fre/a"])
            res, kept = self._rip(ui)
            question, offered, suggested = ui.language_asks[0]
            self.assertIn("couldn't tell which language", question)
            self.assertIn("French, Japanese audio", question)
            self.assertEqual(suggested, [])                                # nothing ticked by itself
            self.assertIn("fre", kept["audio"])
        with ExitStack() as stack:                                         # TMDB is sure it's English: no box
            for p in self._other_language_disc(("eng", "TMDB: Alien, made in US")):
                stack.enter_context(p)
            ui = ScriptedUI(languages="suggested")
            self._rip(ui)
            self.assertFalse(ui.language_asks)

    def test_language_box_trusts_the_country_not_the_first_track(self):
        from types import SimpleNamespace
        from discrip.thediscdb import _urllib_fetch  # noqa: F401 - patched below

        def tmdb(movie):
            def fetch(url, data, headers, timeout):
                return json.dumps({"results": [{"id": 1}]} if "/search/" in url else movie).encode()
            return fetch
        alien = {"title": "Alien", "original_language": "fr", "production_countries": [{"iso_3166_1": "US"}]}
        akira = {"title": "Akira", "original_language": "ja", "production_countries": [{"iso_3166_1": "JP"}]}
        with mock.patch("discrip.thediscdb._urllib_fetch", tmdb(alien)):
            self.assertEqual(pipeline._tmdb_film_language("k" * 32, ("movie",), "Alien", None), ("", ""))
        with mock.patch("discrip.thediscdb._urllib_fetch", tmdb(akira)):
            self.assertEqual(pipeline._tmdb_film_language("k" * 32, ("movie",), "Akira", None)[0], "jpn")
        # TMDB's name search finds nothing: IMDb finds the film, TMDB is asked by its IMDb id
        from discrip import imdb
        calls = []

        def by_imdb(url, data, headers, timeout):
            calls.append(url)
            if "/search/" in url:
                return b'{"results": []}'
            if "/find/tt0047478" in url:
                return b'{"movie_results": [{"id": 346}]}'
            return json.dumps({"title": "Seven Samurai", "original_language": "ja",
                               "production_countries": [{"iso_3166_1": "JP"}]}).encode()
        samurai = imdb.ImdbTitle("tt0047478", "movie", "Seven Samurai", 1954, 207, 380000)
        with mock.patch("discrip.thediscdb._urllib_fetch", by_imdb),                 mock.patch.object(imdb, "search", return_value=[samurai]):
            got = pipeline._tmdb_film_language("k" * 32, ("movie",), "Shichinin no samurai", None, self.dir)
        self.assertEqual(got, ("jpn", "TMDB: Seven Samurai, made in JP"))
        self.assertTrue(any("/find/tt0047478" in c for c in calls))
        # no TMDB: nothing is asked, whatever the first audio track is
        sc = SimpleNamespace(info=SimpleNamespace(titles=[]), db=None, label="X")
        self.assertEqual(pipeline.original_language(self.cfg, sc), ("", ""))

    def test_name_override_and_no_encode(self):
        res = pipeline.rip_disc(self.cfg, self.tools, None, pipeline.RipOptions(name="Matrix (1999)", encode=False),
                                ScriptedUI())
        self.assertEqual(res.jobs, [])
        self.assertTrue(res.ripped[0].is_file())

    def test_wrong_length_rip_stops_before_encoding(self):
        with mock.patch.dict(os.environ, {"FAKE_MAKEMKV_DURATION_OFFSET": "-900"}), self.assertRaises(VerifyError):
            pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(), ScriptedUI())
        self.assertEqual(self.queue.jobs, [])

    def test_settings_restored_after_failed_rip(self):
        conf = self.dir / "makemkv" / "settings.conf"
        conf.parent.mkdir(parents=True)
        conf.write_text('app_Key = "K"\napp_DefaultSelectionString = "MINE"\n')
        with mock.patch.dict(os.environ, {"FAKE_MAKEMKV_FAIL_RIP": "1"}), self.assertRaises(Exception):
            pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(), ScriptedUI())
        self.assertEqual(conf.read_text(), 'app_Key = "K"\napp_DefaultSelectionString = "MINE"\n')

    # -- the raw folder when a rip doesn't finish
    def raw_folders(self):
        return [p for p in self.cfg.paths.rip_dir.iterdir() if p.is_dir() and p.name != ".encoding"] \
            if self.cfg.paths.rip_dir.is_dir() else []

    def stop_on_second_title(self, exc):
        real, count = pipeline._rip_and_verify, []

        def rip(cfg, tools, sc, title, raw_dir, *a, **kw):
            if count:
                (raw_dir / "title_t01.mkv").write_bytes(b"half a rip")
                raise exc
            count.append(1)
            return real(cfg, tools, sc, title, raw_dir, *a, **kw)
        return mock.patch.object(pipeline, "_rip_and_verify", rip)

    def test_cancelled_rip_deletes_the_half_file_and_keeps_the_finished_title(self):
        opts = pipeline.RipOptions(year=1999, titles=[0, 1])
        with self.stop_on_second_title(pipeline.Cancelled("closed")), self.assertRaises(pipeline.Cancelled):
            pipeline.rip_disc(self.cfg, self.tools, self.queue, opts, ScriptedUI())
        [folder] = self.raw_folders()
        names = {p.name for p in folder.iterdir()}
        self.assertNotIn("title_t01.mkv", names)                   # the half file
        self.assertNotIn(".discrip-ripping", names)
        self.assertIn(Path(self.queue.jobs[0].src).name, names)    # finished: waiting for its encode
        self.run_worker()                                          # encoded: the folder goes as usual
        self.assertEqual(self.raw_folders(), [])

    def test_failed_rip_with_nothing_finished_deletes_the_folder(self):
        with mock.patch.dict(os.environ, {"FAKE_MAKEMKV_FAIL_RIP": "1"}), self.assertRaises(Exception):
            pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(), ScriptedUI())
        self.assertEqual(self.raw_folders(), [])
        with mock.patch.dict(os.environ, {"FAKE_MAKEMKV_DURATION_OFFSET": "-900"}), self.assertRaises(VerifyError):
            pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(), ScriptedUI())
        self.assertEqual(self.raw_folders(), [])                   # a wrong-length rip is not kept either

    def test_ctrl_c_without_encoding_keeps_the_finished_rip(self):
        opts = pipeline.RipOptions(year=1999, titles=[0, 1], encode=False)
        with self.stop_on_second_title(KeyboardInterrupt()), self.assertRaises(KeyboardInterrupt):
            pipeline.rip_disc(self.cfg, self.tools, None, opts, ScriptedUI())
        [folder] = self.raw_folders()
        mkvs = [p.name for p in folder.glob("*.mkv")]
        self.assertEqual(len(mkvs), 1)                             # --no-encode: the rip is the result
        self.assertNotIn("title_t01.mkv", mkvs)

    def test_finished_rip_leaves_no_marker(self):
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999), ScriptedUI())
        self.assertFalse((res.ripped[0].parent / ".discrip-ripping").exists())

    def test_folder_of_a_killed_rip_is_cleaned_on_the_next_rip(self):
        from discrip import rawdir
        rip_dir = self.cfg.paths.rip_dir
        dead, alive = rip_dir / "Killed 20261123", rip_dir / "Running elsewhere 20261123"
        for folder, pid in ((dead, 111), (alive, 222)):
            folder.mkdir(parents=True)
            (folder / "done.mkv").write_bytes(b"x")
            (folder / "half.mkv").write_bytes(b"x")
            (folder / rawdir.MARKER).write_text(json.dumps({"pid": pid, "keep": ["done.mkv"]}))
        empty = rip_dir / "Killed early 20261123"
        empty.mkdir()
        (empty / "half.mkv").write_bytes(b"x")
        (empty / rawdir.MARKER).write_text(json.dumps({"pid": 333, "keep": []}))
        with mock.patch("discrip.ripmark.pid_alive", lambda pid: pid == 222):
            pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999), ScriptedUI())
        self.assertEqual(sorted(p.name for p in dead.iterdir()), ["done.mkv"])
        self.assertFalse(empty.exists())
        self.assertEqual(len(list(alive.iterdir())), 3)            # still ripping: untouched


# --------------------------------------------------------------------------- series pipeline

DVD_SERIES = {**SERIES_DISC, "volume": "MATADOR_DVD", "type": "DVD disc"}


class OneRunDvdTests(Base):
    """A series DVD is ripped in one MakeMKV run (MakeMKV checks the disc once, not before every episode)."""

    def setUp(self):
        super().setUp()
        self.log = self.dir / "makemkv-calls.jsonl"
        os.environ["FAKE_MAKEMKV_LOG"] = str(self.log)
        self.addCleanup(os.environ.pop, "FAKE_MAKEMKV_LOG", None)
        self.store = series.SessionStore(self.cfg.state_dir)
        self.store.start("Matador", 1)

    def rips(self):
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [[a for a in c if not a.startswith("-")][2] for c in calls if "mkv" in c]

    def rip(self):
        return pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(), ScriptedUI(review=True))

    def test_dvd_episodes_come_from_one_run(self):
        self.use_disc(DVD_SERIES)
        res = self.rip()
        self.assertEqual(self.rips(), ["all"])
        self.assertEqual(len(res.jobs), 4)
        raws = {Path(j.src).name for j in res.jobs}
        self.assertEqual(raws, {f"Ep_{c}_t{i:02d}.mkv" for i, c in enumerate("ABCD")})
        left = {p.name for p in (self.dir / "rips").rglob("*.mkv")}
        self.assertEqual(left, raws)                        # the play-all title and the bonus are gone
        self.run_worker()
        self.assertTrue(all(self.queue.get(j.id).status == DONE for j in res.jobs))

    def test_blu_ray_is_ripped_title_by_title(self):
        self.use_disc(SERIES_DISC)
        self.rip()
        self.assertEqual(self.rips(), ["0", "1", "2", "3"])

    def test_can_be_turned_off(self):
        self.cfg.makemkv.dvd_one_run = False
        self.use_disc(DVD_SERIES)
        self.rip()
        self.assertEqual(self.rips(), ["0", "1", "2", "3"])

    def test_a_file_that_fails_its_check_is_ripped_again_by_itself(self):
        self.use_disc(DVD_SERIES)
        real, failed = pipeline.verify_probe, []

        def verify(path, *a, **kw):
            if Path(path).name == "Ep_B_t01.mkv" and not failed:
                failed.append(path)
                raise VerifyError("too short")
            return real(path, *a, **kw)

        with mock.patch.object(pipeline, "verify_probe", verify):
            res = self.rip()
        self.assertEqual(self.rips(), ["all", "1"])
        self.assertEqual(len(res.jobs), 4)

    def test_a_failed_run_keeps_what_it_finished(self):
        self.use_disc(DVD_SERIES)
        real = makemkv.rip_all

        def half(*a, **kw):
            files, _ = real(*a, **kw)
            for f in files:
                if f.name.startswith(("Ep_C", "Ep_D")):
                    f.unlink()
            return [f for f in files if f.exists()], "Rip of title all failed (exit code 1)"

        with mock.patch.object(makemkv, "rip_all", half):
            res = self.rip()
        self.assertEqual(self.rips(), ["all", "2", "3"])
        self.assertEqual(len(res.jobs), 4)

    def test_no_room_for_the_whole_disc_rips_title_by_title(self):
        import shutil
        self.use_disc(DVD_SERIES)
        info = makemkv.disc_info(self.tools.makemkvcon, "disc:0", 0)
        sc = SimpleNamespace(kind="dvd", source="disc:0", label="X", stats={}, info=info)
        room = SimpleNamespace(free=10 ** 9, total=10 ** 12, used=0)     # 1 GB: not enough for the disc
        with mock.patch.object(shutil, "disk_usage", return_value=room), \
                mock.patch.object(makemkv, "rip_all") as rip_all:
            got = pipeline.rip_disc_at_once(self.cfg, self.tools, sc, info.titles[:4], self.dir / "rips", [],
                                            ScriptedUI())
        self.assertEqual(got, {})
        rip_all.assert_not_called()


class LostTitlesTests(Base):
    """A scan the drive broke off (a spot it couldn't read): asked before anything is ripped."""

    def setUp(self):
        super().setUp()
        self.log = self.dir / "makemkv-calls.jsonl"
        os.environ["FAKE_MAKEMKV_LOG"] = str(self.log)
        self.addCleanup(os.environ.pop, "FAKE_MAKEMKV_LOG", None)
        lost = mock.patch.object(makemkv, "lost_titles", return_value=[1240, 1240, 1176])
        lost.start()
        self.addCleanup(lost.stop)

    def rips(self):
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [c for c in calls if "mkv" in c]

    def test_nothing_is_ripped_unless_you_say_so(self):
        for answer in (None, False):
            ui = ScriptedUI(confirm=answer)
            res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999), ui)
            self.assertIn("clean it and scan it again", res.skipped)
            self.assertEqual(res.jobs, [])
            self.assertIn("3 title(s) of an episode's or film's length (20:40, 20:40, 19:36)", ui.asked[0][1])
            self.assertIn("wipe it with a soft cloth from the middle outwards", ui.asked[0][1])
            self.assertIn("If all 6 titles show up then, rip as usual.", ui.asked[0][1])
        self.assertEqual(self.rips(), [])

    def test_yes_rips_what_was_found(self):
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999),
                                ScriptedUI(confirm=True))
        self.assertEqual(res.skipped, "")
        self.assertEqual(len(res.jobs), 1)

    def test_such_a_scan_is_not_kept(self):
        from discrip import identify
        with mock.patch.object(identify, "_keep_scan") as keep, \
                mock.patch.object(identify, "disc_root", return_value=None):
            identify.scan(self.cfg, self.tools.makemkvcon, "disc:0", [])
        keep.assert_not_called()


class SeriesPipelineTests(Base):
    def setUp(self):
        super().setUp()
        self.use_disc(SERIES_DISC)
        self.store = series.SessionStore(self.cfg.state_dir)

    def rip(self, ui, **opts):
        return pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(**opts), ui)

    def test_series_preset_follows_disc_type(self):
        data = json.loads(PRESET.read_text())
        dvd = {**data["PresetList"][0]["ChildrenArray"][0], "PresetName": "DVD", "FileFormat": "av_mp4"}
        data["PresetList"][0]["ChildrenArray"].append(dvd)
        presets = self.dir / "presets.json"
        presets.write_text(json.dumps(data))
        self.cfg = make_config(self.dir, handbrake={"preset_file": str(presets), "preset_name": "My Preset",
                                                    "dvd_preset_name": "DVD", "output_ext": "auto"})
        self.store = series.SessionStore(self.cfg.state_dir)
        self.store.start("Matador", 1)
        res = self.rip(ScriptedUI(review=True))                                     # Blu-ray disc
        self.assertEqual({(j.preset_name, Path(j.dst).suffix) for j in res.jobs}, {("My Preset", ".mkv")})
        self.store.start("Matador DVD", 1)
        self.use_disc({**SERIES_DISC, "volume": "MATADOR_DVD", "type": "DVD disc"})
        res = self.rip(ScriptedUI(review=True))
        self.assertEqual({(j.preset_name, Path(j.dst).suffix) for j in res.jobs}, {("DVD", ".mp4")})

    def test_whole_disc_rips_before_any_encode(self):
        self.store.start("Matador", 1)
        w = EncodeWorker(self.queue, self.cfg, self.tools)
        seen = []
        real = pipeline._rip_and_verify

        def rip_and_look(*a, **kw):
            time.sleep(0.3)                     # give a (wrongly) eager worker time to start
            seen.append(sorted({j.status for j in self.queue.jobs}))
            return real(*a, **kw)

        w.start()
        try:
            with mock.patch.object(pipeline, "_rip_and_verify", rip_and_look):
                res = self.rip(ScriptedUI(review=True))
            self.assertEqual(len(seen), 4)
            self.assertTrue(all(st in ([], [PENDING]) for st in seen), seen)   # nothing encoded mid-disc
            self.assertFalse(self.queue.is_ripping)
            end = time.monotonic() + 60
            while time.monotonic() < end and any(self.queue.get(j.id).status != DONE for j in res.jobs):
                time.sleep(0.05)
            self.assertTrue(all(self.queue.get(j.id).status == DONE for j in res.jobs))
        finally:
            w.stop()
            w.join(30)

    def test_skip_this_title_goes_on_with_the_next(self):
        self.store.start("Matador", 1)
        skip = pipeline.SkipTitle()
        real, calls = pipeline._rip_once, []

        def bad_second(cfg, tools, sc, title, *a, **kw):
            calls.append(title.id)
            if len(calls) == 2:                  # a bad spot: you press Skip, the window stops MakeMKV
                sc.stats["read_errors"] = sc.stats.get("read_errors", 0) + 5
                skip.press()
                raise makemkv.MakeMKVError(f"Rip of title {title.id} failed (exit code 1)")
            return real(cfg, tools, sc, title, *a, **kw)
        with mock.patch.object(pipeline, "_rip_once", bad_second):
            res = self.rip(ScriptedUI(review=True), skip_title=skip)
        self.assertEqual(len(calls), 4)                                  # no slower second try of the bad one
        self.assertEqual(len(res.jobs), 3)                               # the others are ripped and queued
        self.assertIn("skipped for now", res.flagged)
        self.assertIn("S01E02", res.flagged)
        self.assertFalse(skip.pressed())                                 # used up: the next title is not skipped
        st = series.SessionStore(self.cfg.state_dir).active()
        disc = next(iter(st.discs.values()))
        self.assertEqual(disc["episodes"], [1, 3, 4])                    # E02 is not done
        self.assertEqual([e["episode"] for e in disc["skipped"]], [2])
        self.assertEqual(st.next_episode, 5)                             # the next disc still starts at E05
        self.assertEqual(series.skipped_before(self.cfg, [st], st, "another disc"),
                         [("S01E02", disc["label"])])                    # told when the next disc goes in
        self.assertEqual(series.skipped_before(self.cfg, [st], st, next(iter(st.discs))), [])     # not for its own disc
        ui = ScriptedUI(review=True)
        again = self.rip(ui, skip_title=skip)                            # the disc goes in again
        self.assertFalse([a for a in ui.asked if "already ripped" in str(a)], ui.asked)   # not "rip it again?"
        self.assertIn(("review", ["S01E02"]), ui.asked)
        self.assertEqual([Path(j.dst).stem for j in again.jobs], ["Matador - S01E02"])   # only E02, same number
        st = series.SessionStore(self.cfg.state_dir).active()
        disc = next(iter(st.discs.values()))
        self.assertEqual(disc["episodes"], [1, 2, 3, 4])
        self.assertNotIn("skipped", disc)
        self.assertEqual(st.next_episode, 5)
        ui = ScriptedUI(review=True, confirm=False)
        self.assertEqual(self.rip(ui).skipped, "already ripped in this session")   # now it is done

    def test_a_failed_title_without_skip_still_stops_the_disc(self):
        self.store.start("Matador", 1)

        def broken(cfg, tools, sc, title, *a, **kw):
            raise makemkv.MakeMKVError("Rip of title 1 failed (exit code 1)")
        with mock.patch.object(pipeline, "_rip_once", broken), self.assertRaises(makemkv.MakeMKVError):
            self.rip(ScriptedUI(review=True), skip_title=pipeline.SkipTitle())

    def test_interrupted_disc_resumes_with_the_missing_episodes(self):
        self.store.start("Matador", 1)
        real = pipeline._rip_and_verify
        count = []

        def stop_after_two(*a, **kw):
            if len(count) == 2:
                raise pipeline.Cancelled("power cut")
            count.append(1)
            return real(*a, **kw)
        with mock.patch.object(pipeline, "_rip_and_verify", stop_after_two), self.assertRaises(pipeline.Cancelled):
            self.rip(ScriptedUI(review=True))
        self.assertEqual([Path(j.dst).stem for j in self.queue.jobs], ["Matador - S01E01", "Matador - S01E02"])
        ui = ScriptedUI(review=True)
        res = self.rip(ui)                                    # the disc goes back in
        self.assertEqual([Path(j.dst).stem for j in res.jobs], ["Matador - S01E03", "Matador - S01E04"])
        self.assertEqual(ui.asked[-1], ("review", ["S01E03", "S01E04"]))   # E01/E02 shown unticked
        self.assertEqual(series.SessionStore(self.cfg.state_dir).active().next_episode, 5)

    def test_picked_subtitle_is_used_for_the_disc_and_remembered(self):
        st = series.SessionStore(self.cfg.state_dir)
        st.start("Eva", 1)
        mk = lambda name, disc, status=PENDING: self.queue.add(Job(f"{name}.mkv", f"{name}-out.mkv", "p", "n",
                                                                   kind="episode", disc_key=disc, layout="L1",
                                                                   audio_tracks=[1, 3], status=status))
        a, b, c, other, done = mk("a", "D2"), mk("b", "D2"), mk("c", "D2"), mk("x", "D3"), mk("d", "D2", DONE)
        self.assertEqual(pipeline.use_subtitles_for_disc(self.cfg, self.queue, a, [4]), 3)
        self.assertEqual([j.subtitle_tracks for j in (a, b, c, other, done)], [[4], [4], [4], None, None])
        self.assertEqual(st.active().track_choices, {"L1": {"audio": [1, 3], "subtitles": [4]}})
        self.cfg.series.remember_tracks = False
        st.start("Other", 1)
        pipeline.use_subtitles_for_disc(self.cfg, self.queue, other, [2])
        self.assertEqual(st.active().track_choices, {})

    def test_your_language_answer_is_kept_with_the_show(self):
        self.store.start("Matador", 1)
        self.rip(ScriptedUI(review=True), language_answer=[])               # said no on this disc
        self.assertEqual(self.store.active().language_answer, [])
        found = pipeline.show_session_for(self.cfg, SimpleNamespace(db=None, label="MATADOR_D2"))
        self.assertEqual(found.show, "Matador")                            # disc 2 finds the show
        self.assertIsNone(pipeline.show_session_for(self.cfg, SimpleNamespace(db=None, label="THE_MATRIX")))

    def test_disc_again_rips_only_what_is_missing_from_the_library(self):
        self.store.start("Matador", 1)
        res = self.rip(ScriptedUI(review=True))
        for j in res.jobs:                                 # encoded and in the library, all but E03
            j.status = DONE
            if "E03" not in j.dst:
                Path(j.dst).parent.mkdir(parents=True, exist_ok=True)
                Path(j.dst).write_bytes(b"x")
        ui = ScriptedUI(review=True)
        res2 = self.rip(ui)
        self.assertIn(("review", ["S01E03"]), ui.asked)    # only the missing one is ticked
        self.assertTrue(any(k == "confirm" and "missing from your library" in q for k, q in ui.asked))
        self.assertEqual([Path(j.dst).name for j in res2.jobs], ["Matador - S01E03.mkv"])
        s = self.store.active()
        self.assertEqual(s.next_episode, 5)                # the next disc still starts after this one
        self.assertEqual(list(s.discs.values())[0]["episodes"], [1, 2, 3, 4])   # the disc's episodes are kept

    def test_disc_again_no_to_the_missing_one_asks_to_rip_it_all(self):
        self.store.start("Matador", 1)
        res = self.rip(ScriptedUI(review=True))
        for j in res.jobs:
            j.status = DONE
        res2 = self.rip(ScriptedUI(confirm=False))          # nothing in the library: all four missing
        self.assertEqual(res2.skipped, "already ripped in this session")

    def test_session_disc1_disc2_and_duplicate(self):
        self.store.start("Matador", 1)
        ui = ScriptedUI(review=True)
        res = self.rip(ui)
        self.assertEqual(res.mode, "series")
        self.assertEqual(ui.asked[-1], ("review", ["S01E01", "S01E02", "S01E03", "S01E04"]))
        names = [Path(j.dst).name for j in res.jobs]
        self.assertEqual(names, [f"Matador - S01E0{n}.mkv" for n in range(1, 5)])
        self.assertTrue(all(Path(j.dst).parent == self.dir / "tv" / "Matador" for j in res.jobs))
        self.assertEqual(self.store.active().next_episode, 5)

        # same disc again -> asked, declined -> skipped
        res2 = self.rip(ScriptedUI(confirm=False))
        self.assertEqual(res2.skipped, "already ripped in this session")

        # disc 2 continues numbering
        disc2 = dict(SERIES_DISC, volume="MATADOR_D2")
        self.use_disc(disc2)
        os.environ["FAKE_MAKEMKV_STATE"] = str(self.dir / "state.json")
        self.addCleanup(os.environ.pop, "FAKE_MAKEMKV_STATE", None)
        (self.dir / "state.json").write_text(json.dumps({"inserted": True, "label": "MATADOR_D2"}))
        res3 = self.rip(ScriptedUI(review=True))
        self.assertEqual([Path(j.dst).stem for j in res3.jobs], [f"Matador - S01E0{n}" for n in range(5, 9)])

        self.run_worker()
        self.assertEqual(len(list((self.dir / "tv" / "Matador").glob("*.mkv"))), 8)

    def test_session_ends_when_the_season_is_collected(self):
        s = self.store.start("Matador", 1)
        s.episode_titles = {str(n): f"Episode {n}" for n in range(1, 5)}     # TMDB: the season has 4
        self.store.save(s)
        res = self.rip(ScriptedUI(review=True))
        self.assertEqual(len(res.jobs), 4)
        self.assertEqual(res.season_done, "Matador season 1")
        self.assertIsNone(self.store.active())                  # the next disc is detected afresh

    def test_session_stays_while_episodes_are_missing(self):
        s = self.store.start("Matador", 1)
        s.episode_titles = {str(n): f"Episode {n}" for n in range(1, 9)}     # 8 episodes, 4 on this disc
        self.store.save(s)
        res = self.rip(ScriptedUI(review=True))
        self.assertEqual(res.season_done, "")
        self.assertIsNotNone(self.store.active())

    def test_session_stays_when_the_season_length_is_unknown(self):
        self.store.start("Matador", 1)                          # no TMDB list: the discs can't say it's the end
        res = self.rip(ScriptedUI(review=True))
        self.assertEqual(res.season_done, "")
        self.assertIsNotNone(self.store.active())

    def test_active_session_is_confirmed_and_can_be_replaced(self):
        self.store.start("Southpark17", 17)
        ui = ScriptedUI(keep_session=False, text={"Show name": "South Park", "Season number": "17",
                                                  "First episode on this disc": "1"})
        res = self.rip(ui)
        self.assertTrue(any(q.startswith("Continue the series session 'Southpark17' season 17")
                            for kind, q in ui.asked if kind == "confirm"))
        self.assertEqual(self.store.active().show, "South Park")
        self.assertEqual(Path(res.jobs[0].dst).parent, self.dir / "tv" / "South Park")

    def test_rename_session_moves_queued_and_encoded_episodes(self):
        self.store.start("Southpark17", 17)
        res = self.rip(ScriptedUI())
        self.run_worker()                                   # all four encoded
        done = Path(res.jobs[0].dst)
        self.assertTrue(done.is_file())
        for f in done.parent.glob("*.json"):            # the fake encoder's side files
            f.unlink()
        extra = self.queue.add(Job(src=str(self.dir / "gone.mkv"), dst=str(done.with_name("Southpark17 - S17E09.mkv")),
                                   preset_file="p", preset_name="n", label="Southpark17 S17E09"))
        self.queue.update(extra, status=FAILED)
        sess = self.store.active()
        msgs = pipeline.rename_session(self.cfg, self.queue, self.store, sess, "South Park", 17)
        self.assertTrue(msgs[0].startswith("Session is now 'South Park'"))
        self.assertEqual(self.store.active().show, "South Park")
        self.assertEqual(self.store.active().next_episode, 5)          # progress is kept
        self.assertFalse((self.store.dir / "Southpark17-S17.json").exists())
        new_dir = self.dir / "tv" / "South Park"
        self.assertEqual(sorted(p.name for p in new_dir.glob("*.mkv")),
                         [f"South Park - S17E0{n}.mkv" for n in range(1, 5)])
        self.assertFalse((self.dir / "tv" / "Southpark17").exists())  # old empty folders removed
        self.assertTrue((self.dir / "tv").is_dir())                    # ...but never the TV folder itself
        self.assertEqual(Path(self.queue.get(extra.id).dst), new_dir / "South Park - S17E09.mkv")
        self.assertEqual(self.queue.get(extra.id).label, "South Park S17E09")
        # a new season number renames S17E.. too
        pipeline.rename_session(self.cfg, self.queue, self.store, self.store.active(), "South Park", 18)
        self.assertTrue((self.dir / "tv" / "South Park" / "South Park - S18E01.mkv").is_file())
        with self.assertRaises(ValueError):
            pipeline.rename_session(self.cfg, self.queue, self.store, self.store.active(), "  ", 18)

    def test_a_show_tmdb_spells_differently_is_found_through_imdb(self):
        from discrip import imdb
        from discrip.series import Session
        self.cfg.tmdb.api_key, self.cfg.imdb.enabled = "k", True
        hits = [imdb.ImdbTitle("tt2", "tv", "Agents of SHIELD", 2030, 45, 999),
                imdb.ImdbTitle("tt1", "tv", "Agents of SHIELD", 2013, 45, 10)]
        s = Session("Agents of SHIELD", 1, made=2014)              # (never the one newer than the discs)
        with mock.patch("discrip.series.pin_show", return_value=False), \
                mock.patch("discrip.imdb.search", return_value=hits), \
                mock.patch("discrip.pipeline._imdb_to_tmdb", return_value=1403) as asked:
            self.assertTrue(pipeline.settle_show(self.cfg, s))
        self.assertEqual((s.year, s.tmdb_id, asked.call_args[0][4]), (2013, 1403, 2013))
        self.assertEqual(s.imdb_id, "tt1")                          # (TMDB had none: IMDb's own, that year)

    def test_the_imdb_id_comes_from_tmdb(self):
        from discrip.series import Session
        self.cfg.tmdb.api_key = "k"
        s = Session("Lost", 1, year=2004, tmdb_id=4607)             # a session from before it was kept
        with mock.patch("discrip.series.tmdb_imdb_id", return_value="tt0411008") as asked:
            self.assertTrue(pipeline.settle_show(self.cfg, s))
            pipeline.settle_show(self.cfg, s)
        asked.assert_called_once()
        self.assertEqual((asked.call_args[0][1:3], s.imdb_id), (("tv", 4607), "tt0411008"))

    def test_renamed_session_gets_its_own_year_and_id(self):
        sess = self.store.start("Lsot", 1, year=1999)
        sess.tmdb_id = 7
        job = self.queue.add(Job(src="x.mkv", dst=str(self.dir / "tv" / "Lsot" / "Lsot - S01E01.mkv"), preset_file="p",
                                 preset_name="n", label="Lsot S01E01", disc_key="d"))
        sess.discs["d"] = {"label": "D", "episodes": [1]}

        def pin(session, key, fetch=None):
            self.assertIsNone(session.tmdb_id)              # not the old show's
            session.year, session.tmdb_id = 2004, 4607
            return True
        with mock.patch("discrip.series.pin_show", side_effect=pin):
            pipeline.rename_session(self.cfg, self.queue, self.store, sess, "Lost", 1)
        self.assertEqual(Path(self.queue.get(job.id).dst).parent.name, "Lost (2004) [tmdbid-4607]")
        self.assertEqual((self.store.active().year, self.store.active().tmdb_id), (2004, 4607))

    def test_a_waiting_encode_follows_its_renamed_folder(self):
        from discrip.jobqueue import follow_show_folder
        tv = self.dir / "tv"
        old, new = tv / "Lost (2004) [tmdbid-4607]", tv / "Lost (2004) [imdbid-tt0411008] [tmdbid-4607]"

        def job(folder, kind="episode"):
            j = self.queue.add(Job(src="x.mkv", dst=str(folder / "S1.E1.mkv"), preset_file="p", preset_name="n",
                                   label="Lost S01E01", kind=kind))
            follow_show_folder(self.cfg, self.queue, j)
            return Path(j.dst).parent
        self.assertEqual(job(old), old)                             # a new show: no folder yet
        (tv / "Lost (1999)").mkdir(parents=True)
        self.assertEqual(job(old), old)                             # another show's
        new.mkdir()
        self.assertEqual(job(old), new)
        self.assertEqual(job(tv / "Lost (2004)"), new)
        self.assertEqual(job(old, "movie"), old)
        old.mkdir()
        self.assertEqual(job(old), old)                             # still there: used

    def test_review_edits_are_used(self):
        self.store.start("Matador", 1)

        def edit(plans):
            series.move(plans, 2, 1, 1)
            series.set_title(plans, 2, "Den gode gamle tid")
        res = self.rip(ScriptedUI(review=True, edit=edit))
        self.assertEqual(Path(res.jobs[0].dst).name, "Matador - S01E01 - Den gode gamle tid.mkv")
        self.assertIn("Ep C", "Ep C")  # title 2 is playlist 00003
        self.assertEqual(res.jobs[0].expected_duration, 49 * 60)

    def test_title_of_no_episode_length_is_an_extra(self):
        """30 minutes among 50-minute episodes, and no episode of the season is 30 minutes: an extra."""
        self.store.start("Matador", 1)
        disc = {**SERIES_DISC, "titles": [*SERIES_DISC["titles"][:2], ep("Featurette", 30, "00007.mpls", "70"),
                                          *SERIES_DISC["titles"][2:]]}
        self.use_disc(disc)
        with mock.patch.object(series, "season_runtimes", return_value=[50, 52, 49, 51, 50, 50]):
            res = self.rip(ScriptedUI(review=True))
        names = [Path(j.dst).name for j in res.jobs]
        self.assertEqual(names, [f"Matador - S01E0{n}.mkv" for n in range(1, 5)])     # no gap, no featurette
        self.assertTrue(all(j.expected_duration != 30 * 60 for j in res.jobs))

    def test_short_title_kept_when_the_show_has_such_an_episode(self):
        self.store.start("Matador", 1)
        disc = {**SERIES_DISC, "titles": [*SERIES_DISC["titles"][:2], ep("Short one", 30, "00007.mpls", "70"),
                                          *SERIES_DISC["titles"][2:]]}
        self.use_disc(disc)
        with mock.patch.object(series, "season_runtimes", return_value=[50, 52, 49, 51, 33]):   # last by playlist; 3 min off
            res = self.rip(ScriptedUI(review=True))
        self.assertEqual(len(res.jobs), 5)

    def test_wrong_show_picked_while_ripping(self):
        """Wrong poster, clicked during the first title: that title and the rest get the right show."""
        self.store.start("Matadoor", 1)
        choice = pipeline.ShowChoice()
        real = pipeline._rip_and_verify
        calls = []

        def rip_and_click(*a, **kw):
            calls.append(1)
            if len(calls) == 2:                  # while the second title rips
                choice.set({"id": 7, "name": "Matador", "year": 1978})
            return real(*a, **kw)

        def fill(session, cfg, fetch=None):
            if session.show == "Matador":
                session.episode_titles = {"1": "Den gode gamle tid", "2": "Komme fremmed", "3": "Pengene",
                                          "4": "Fødselsdag", "5": "Fars ord"}   # one left: the session stays
            return True
        ui = ScriptedUI(review=True)
        with mock.patch.object(pipeline, "_rip_and_verify", rip_and_click), \
                mock.patch.object(series, "fill_titles", fill):
            res = self.rip(ui, show_choice=choice)
        names = sorted(Path(j.dst).name for j in res.jobs)
        self.assertEqual(len(names), 4)
        self.assertTrue(all(n.startswith("Matador - S01E0") for n in names), names)
        self.assertIn("Matador - S01E01 - Den gode gamle tid.mkv", names)   # ripped before the click: renamed
        self.assertTrue(all("Matadoor" not in j.label for j in res.jobs))
        self.assertEqual(self.store.active().show, "Matador")
        self.assertEqual(self.store.active().year, 1978)

    def test_series_guess_without_session_asks_show_and_season(self):
        ui = ScriptedUI(confirm=True, text={"Show name": "Matador", "Season number": "2",
                                            "First episode on this disc": "1"})
        res = self.rip(ui)
        self.assertEqual(Path(res.jobs[0].dst).name, "Matador - S02E01.mkv")
        self.assertNotIn("confirm", [a[0] for a in ui.asked])       # three of one length: no film

    def test_watch_mode_holds_naming_until_review(self):
        self.store.start("Matador", 1)
        res = self.rip(pipeline.UI())                  # nobody to ask
        self.assertEqual(res.flagged, "episode naming waits for review")
        self.assertTrue(all(".pending-review" in j.dst and j.review for j in res.jobs))
        # no "Season 01" folder next to the show's loose episodes while they wait (season_folders is off)
        self.assertTrue(all("Season 01" not in Path(j.dst).parts for j in res.jobs))
        self.run_worker()
        sess = self.store.active()
        entry = sess.pending_review[0]
        # rebuild plans like 'discrip series review' does, swap the first two
        plans, _ = series.plan_episodes(_info_from_entry(entry), self.cfg.series, 1, 1)
        series.move(plans, 1, 1, 1)
        msgs = pipeline.apply_review(self.cfg, self.queue, sess, entry, series.included_episodes(plans))
        self.store.save(sess)
        self.assertEqual(len(msgs), 4)
        season = self.dir / "tv" / "Matador"
        self.assertEqual(sorted(p.name for p in season.glob("*.mkv")), [f"Matador - S01E0{n}.mkv" for n in range(1, 5)])
        self.assertFalse((season / ".pending-review").exists())        # emptied and removed
        self.assertFalse((season / "Season 01").exists())
        self.assertEqual(self.store.active().pending_review, [])

    def test_mode_movie_flag(self):
        with self.assertRaises(Exception):          # no title >= min_length_seconds: refuses to guess
            self.rip(ScriptedUI(), mode="movie")
        res = self.rip(ScriptedUI(), mode="movie", titles=[0])
        self.assertEqual(res.mode, "movie")


def _info_from_entry(entry):
    from discrip.robot import AP_DURATION, AP_SOURCE_FILE, DiscInfo, Title
    info = DiscInfo()
    for e in entry["plans"]:
        d = e["duration"]
        info.titles.append(Title(e["title_id"], {AP_DURATION: f"{d // 3600}:{d % 3600 // 60:02d}:{d % 60:02d}",
                                                 AP_SOURCE_FILE: e["source_file"]}))
    return info


# --------------------------------------------------------------------------- watch loop

class WatchTests(Base):
    def test_two_discs_with_background_encode(self):
        from discrip import discplatform
        from discrip.watcher import watch_loop
        state = self.dir / "drive.json"
        state.write_text(json.dumps({"inserted": True, "label": "THE_MATRIX", "name": "The Matrix"}))
        os.environ["FAKE_MAKEMKV_STATE"] = str(state)
        self.addCleanup(os.environ.pop, "FAKE_MAKEMKV_STATE", None)
        self.cfg.behavior.eject_when_done = True
        self.cfg.behavior.poll_interval_seconds = 1
        ejected = []

        def fake_eject(drive, source=""):
            ejected.append(drive.disc_name)
            state.write_text(json.dumps({"inserted": False}))
            if len(ejected) == 1:   # user puts the next disc in a moment later
                threading.Timer(0.5, lambda: state.write_text(
                    json.dumps({"inserted": True, "label": "JAGTEN", "name": "Jagten"}))).start()
            return True

        worker = EncodeWorker(self.queue, self.cfg, self.tools)
        worker.start()
        stop = threading.Event()
        with mock.patch.object(discplatform, "eject", fake_eject):
            handled = watch_loop(self.cfg, self.tools, self.queue, "disc:0", stop, max_discs=2)
        self.assertEqual(handled, 2)
        self.assertEqual(ejected, ["THE_MATRIX", "JAGTEN"])
        for _ in range(200):
            if self.queue.counts().get(DONE) == 2:
                break
            time.sleep(0.05)
        worker.stop()
        worker.join(10)
        self.assertEqual(sorted(p.parent.name for p in (self.dir / "movies").rglob("*.mkv")), ["Jagten", "The Matrix"])

    def test_disc_errors_are_flagged_not_fatal(self):
        from discrip import discplatform
        from discrip.watcher import watch_loop
        self.cfg.behavior.eject_when_done = False
        results = []
        with mock.patch.dict(os.environ, {"FAKE_MAKEMKV_FAIL_RIP": "1"}), \
                mock.patch.object(discplatform, "wait_for_removal", lambda *a: None):
            handled = watch_loop(self.cfg, self.tools, self.queue, "disc:0", threading.Event(), max_discs=1,
                                 on_result=lambda r, e: results.append(e))
        self.assertEqual(handled, 1)
        self.assertIsNotNone(results[0])


# --------------------------------------------------------------------------- CLI smoke tests

class CliTests(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("discrip.cli.setup_logging", return_value=None)  # keep test output quiet
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_config(self):
        p = self.dir / "config.toml"
        p.write_text(f"""
[paths]
rip_dir = "rips"
output_dir = "movies"
makemkvcon = '{stub_cmdline("fake_makemkvcon.py")}'
handbrake = '{stub_cmdline("fake_handbrake.py")}'
mkvmerge = '{stub_cmdline("fake_mkvmerge.py")}'
[makemkv]
settings_file = '{self.dir / "makemkv" / "settings.conf"}'
[handbrake]
preset_file = '{PRESET}'
preset_name = "My Preset"
[thediscdb]
enabled = false
[behavior]
check_playback = false
eject_when_done = false
""")
        return str(p)

    def test_rip_command(self):
        cfg = self.write_config()
        with mock.patch("sys.stdin", None):
            self.assertEqual(cli.main(["-c", cfg, "rip", "--year", "1999"]), 0)
        self.assertTrue((self.dir / "movies" / "The Matrix (1999)" / "The Matrix (1999).mkv").is_file())
        self.assertEqual(cli.main(["-c", cfg, "queue"]), 0)

    def test_encode_command_keeps_source_by_default(self):
        cfg = self.write_config()
        src = self.dir / "old" / "JAGTEN_t00.mkv"
        src.parent.mkdir()
        src.write_bytes(b"\0" * 1000)
        Path(str(src) + ".tracks.json").write_text(json.dumps({"duration": 6900, "tracks": [
            {"type": "video", "lang": "und"}, {"type": "audio", "lang": "dan"}]}))
        self.assertEqual(cli.main(["-c", cfg, "encode", str(src.parent), "--year", "2012"]), 0)
        self.assertTrue((self.dir / "movies" / "Jagten (2012)" / "Jagten (2012).mkv").is_file())
        self.assertTrue(src.exists())

    def test_check_command(self):
        self.assertEqual(cli.main(["-c", self.write_config(), "check"]), 0)

    def test_bad_config_exit_code(self):
        p = self.dir / "bad.toml"
        p.write_text("[paths]\n")
        self.assertEqual(cli.main(["-c", str(p), "check"]), 2)


if __name__ == "__main__":
    unittest.main()
