"""The second pile of green ideas (29 Dec): encodes that help themselves, and what comes with them."""

import json
import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import handbrake, jobqueue, libcheck, pipeline, power, proc, series
from discrip.jobqueue import DONE, FAILED, PENDING, Job
from tests.test_pipeline import PRESET, Base
from tests.test_window_fit import WindowFitTests as _Window

GPU = {"PresetName": "GPU", "VideoEncoder": "nvenc_h265_10bit", "VideoOptionExtra": "cq=1", "FileFormat": "av_mkv",
       "AudioLanguageList": ["any"], "AudioTrackSelectionBehavior": "all", "SubtitleLanguageList": ["any"],
       "SubtitleTrackSelectionBehavior": "all"}


class EncodeBase(Base):
    def raw(self, name="x_t00.mkv", duration=8177):
        src = self.dir / "raw" / name
        src.parent.mkdir(exist_ok=True)
        src.write_bytes(b"\0" * 2048)
        Path(str(src) + ".tracks.json").write_text(json.dumps({"duration": duration, "tracks": [
            {"type": "video", "lang": "und"}, {"type": "audio", "lang": "dan"}, {"type": "subtitles", "lang": "dan"}]}))
        return src

    def job(self, name="X (2000)", preset=None, **kw):
        file, pname = str(PRESET), "My Preset"
        if preset:
            file, pname = str(self.dir / "gpu.json"), preset["PresetName"]
            Path(file).write_text(json.dumps({"PresetList": [preset]}))
        return Job(str(self.raw(f"{name}.mkv")), str(self.dir / "out" / name / f"{name}.mkv"), file, pname,
                   expected_duration=8177, label=name, **kw)


class ProcessorTests(EncodeBase):
    def test_args(self):
        args = handbrake.processor_args(GPU)
        self.assertEqual(args[:2], ["-e", "x265_10bit"])
        self.assertEqual(args[-2:], ["-x", ""])
        self.assertEqual(handbrake.processor_args({"VideoEncoder": "x265"}), [])
        self.assertIn("--disable-hw-decoding", handbrake.processor_args({"VideoEncoder": "qsv_av1", "VideoHWDecode": 1}))

    def run_failing(self, fails):
        real, calls = jobqueue.handbrake.encode, []

        def encode(tool, pf, pn, src, dst, extra=None, cb=None):
            calls.append(list(extra or []))
            if fails(calls):
                raise handbrake.HandBrakeError("HandBrakeCLI failed (exit code 3)")
            return real(tool, pf, pn, src, dst, [], cb)
        with mock.patch.object(jobqueue.handbrake, "encode", encode):
            self.run_worker()
        return calls

    def test_the_processor_takes_over(self):
        job = self.queue.add(self.job(preset=GPU))
        calls = self.run_failing(lambda c: "x265_10bit" not in c[-1])
        self.assertEqual((job.status, len(calls)), (DONE, 2), job.error)

    def test_only_once(self):
        job = self.queue.add(self.job(preset=GPU))
        calls = self.run_failing(lambda c: True)
        self.assertEqual((job.status, len(calls)), (FAILED, 2))

    def test_a_processor_preset_just_fails(self):
        job = self.queue.add(self.job())
        with mock.patch.dict(os.environ, {"FAKE_HB_FAIL": "1"}):
            self.run_worker()
        self.assertEqual((job.status, job.attempts), (FAILED, 1))


class StuckTests(EncodeBase):
    def test_watch(self):
        now = [0.0]
        w = handbrake.StuckWatch(Path("/nowhere"), 600, lambda: now[0])

        def go(seconds, paused=False, finishing=False, step=30):
            for _ in range(seconds // step):
                now[0] += step
                w.tick(paused, finishing)
        go(570)
        w.line(0.1)
        go(570)
        go(6000, paused=True)
        go(570 * 3, finishing=True)
        w.line(0.2)
        now[0] += 9000                      # the PC slept
        w.tick(False)
        with self.assertRaises(handbrake.StuckError):
            for _ in range(30):
                w.line(0.2)                 # the same percent over and over isn't progress
                go(30)

    def test_a_file_that_grows_is_not_stuck(self):
        now, f = [0.0], self.dir / "a.incomplete.mkv"
        w = handbrake.StuckWatch(f, 600, lambda: now[0])
        for n in range(1, 60):
            f.write_bytes(b"x" * n)
            now[0] += 50
            w.tick(False)

    def test_started_again_once(self):
        job = self.queue.add(self.job())
        real, tries = jobqueue.encode_job, []

        def encode(j, *a, **k):
            tries.append(1)
            if len(tries) == 1:
                raise handbrake.StuckError("the encode didn't move for 10 minutes, so it was stopped")
            return real(j, *a, **k)
        with mock.patch.object(jobqueue, "encode_job", encode):
            self.run_worker()
        self.assertEqual((job.status, len(tries), job.unstuck), (DONE, 2, True))

    def test_a_real_program_is_stopped(self):
        started, begun = [], time.monotonic()

        def tick(p):
            started.append(p)
            if time.monotonic() - begun > 1:
                raise handbrake.StuckError("stuck")
        with self.assertRaises(handbrake.StuckError):
            proc.stream([sys.executable, "-c", "import time; time.sleep(60)"], print, on_tick=tick)
        self.assertIsNotNone(started[0].poll())


class LibraryAwayTests(EncodeBase):
    def test_waits_and_goes_on(self):
        job = self.queue.add(self.job())
        other = self.queue.add(self.job("Y (2001)"))
        gone, real = [True], jobqueue.os.replace

        def replace(a, b):
            if gone[0] and "/out/X" in str(b):
                raise OSError("no drive")
            return real(a, b)
        with mock.patch.object(jobqueue.os, "replace", replace), mock.patch.object(jobqueue.shutil, "copyfile",
                               side_effect=OSError("no drive")), mock.patch.object(jobqueue, "MOVE_WAIT", 0), \
                mock.patch.object(jobqueue.into_library, "__defaults__", (lambda: False, 0.0)), \
                mock.patch.object(libcheck, "answers", lambda *a: not gone[0]):
            self.run_worker()
            self.assertEqual((job.status, job.away, other.status), (PENDING, True, DONE), job.error)
            self.assertTrue(Path(job.work).is_file())
            gone[0] = False
            self.run_worker()
        self.assertEqual((job.status, job.away), (DONE, False), job.error)
        self.assertEqual(job.attempts, 1)                    # not encoded again
        self.assertTrue(Path(job.dst).is_file())


def ep(show, s, e, status=PENDING, first=False):
    return Job("a", f"{show}{s}{e}.mkv", "p", "n", label=f"{show} S{s:02d}E{e:02d} T", kind="episode", status=status,
               first=first, id=f"{show}{s}.{e}")


class SeasonFirstTests(unittest.TestCase):
    def order(self, *jobs):
        return [j.id for j in jobqueue._nearly_done_first([j for j in jobs if j.status == PENDING], list(jobs))]

    def test_the_last_of_season_1_before_season_2(self):
        done = [ep("A", 1, n, DONE) for n in range(1, 5)]
        film = Job("f", "f.mkv", "p", "n", label="Alien (1979)", id="film")
        self.assertEqual(self.order(*done, film, ep("A", 2, 1), ep("B", 1, 1), ep("A", 1, 5)),
                         ["film", "A1.5", "A2.1", "B1.1"])
        self.assertEqual(self.order(*done, ep("A", 2, 1, first=True), ep("A", 1, 5)), ["A2.1", "A1.5"])
        self.assertEqual(self.order(*done, ep("A", 2, 1), *(ep("A", 1, n) for n in (5, 6, 7)))[0], "A2.1")

    def test_a_season_already_begun_goes_on(self):
        done = [ep("A", 1, n, DONE) for n in range(1, 5)] + [ep("A", 2, 1, DONE)]
        self.assertEqual(self.order(*done, ep("A", 2, 2), ep("A", 1, 5)), ["A2.2", "A1.5"])


class RestartTests(unittest.TestCase):
    def test_run_once(self):
        store = {}

        class Key:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        reg = SimpleNamespace(HKEY_CURRENT_USER=1, KEY_SET_VALUE=2, REG_SZ=1, CreateKeyEx=lambda *a: Key(),
                              SetValueEx=lambda k, n, r, t, v: store.update({n: v}),
                              DeleteValue=lambda k, n: store.pop(n))
        with mock.patch.dict(sys.modules, {"winreg": reg}), mock.patch.object(power.sys, "platform", "win32"):
            power.open_after_restart(True)
            self.assertIn("Start DiscRip.bat", store[power.OPENS_AS])
            power.open_after_restart(False)
        self.assertEqual(store, {})


class OnTopTests(Base):
    def test_what_needs_you_is_on_top(self):
        jobs = [self.queue.add(Job(f"{c}.mkv", f"{c}.mkv", "p", "n", label=c, created=f"2026-12-29 10:00:0{i}"))
                for i, c in enumerate("abcd")]
        self.queue.update(jobs[2], status=FAILED)
        self.queue.update(jobs[3], status=jobqueue.HELD)
        self.assertEqual([j.label for j in self.queue.jobs], list("cdab"))
        self.queue.update(jobs[3], status=PENDING)
        self.assertEqual([j.label for j in self.queue.jobs], list("cabd"))
        self.queue.retry_failed()
        self.assertEqual([j.label for j in self.queue.jobs], list("abcd"))


class ArchiveTests(Base):
    def test_finished_shows_are_put_away_and_come_back(self):
        store = series.SessionStore(self.cfg.state_dir)
        for n in (1, 2, 3):
            s = store.start("Firefly", n)
            s.record_disc(f"k{n}", f"FF_S{n}", [1, 2])
            store.save(s)
        old = time.time() - 40 * 86400
        for p in store.dir.glob("*-S*.json"):
            os.utime(p, (old, old))
        before = [s.file_name for s in store.all()]
        self.assertEqual(store.put_away(), 2)                         # not the current one
        self.assertEqual(len(list(store.dir.glob("*-S*.json"))), 1)
        self.assertEqual([s.file_name for s in store.all()], before)
        again = store.start("Firefly", 1)
        self.assertEqual(list(again.discs), ["k1"])
        self.assertEqual(len(store.all()), 3)
        again.next_episode = 9
        store.save(again)
        self.assertEqual(store.load(again.file_name).next_episode, 9)
        with self.assertRaises(ValueError):
            store.rename(again, "Firefly", 2)
        self.assertEqual(store.put_away(), 1)                         # season 3, now that 1 is the current one

    def test_an_archive_that_cannot_be_read_is_left_alone(self):
        store = series.SessionStore(self.cfg.state_dir)
        store.start("Firefly", 1)
        store.start("Firefly", 2)
        (store.dir / "archive.json").write_text("{broken")
        self.assertEqual(store.put_away(days=-1), 0)
        self.assertEqual((store.dir / "archive.json").read_text(), "{broken")
        self.assertEqual(len(store.all()), 2)


class YearSearchTests(unittest.TestCase):
    def test_year(self):
        self.assertEqual(pipeline.name_and_year("Heat 1995"), ("Heat", 1995))
        self.assertEqual(pipeline.name_and_year("Heat (1995)"), ("Heat", 1995))
        for no in ("1917", "Blade Runner 2049", "Heat", "Apollo 13"):
            self.assertIsNone(pipeline.name_and_year(no), no)

    def search(self, query, found):
        cfg = SimpleNamespace(tmdb=SimpleNamespace(api_key="k"), imdb=SimpleNamespace(enabled=False),
                              behavior=SimpleNamespace(naming="{title} ({year})"), languages=SimpleNamespace(audio=[]))
        with mock.patch.object(series, "tmdb_candidates", lambda key, kind, q, *a, **k: [dict(f) for f in found.get(q.strip(), [])]), \
                mock.patch("discrip.lookup._langs", lambda cfg: []):
            return [(c["name"], c["year"]) for c in pipeline.film_candidates(cfg, query)]

    def test_only_that_year(self):
        heat = [{"id": i, "name": "Heat", "year": y} for i, y in enumerate((2013, 1995, 1986))]
        self.assertEqual(self.search("Heat 1995", {"Heat": heat}), [("Heat", 1995)])
        self.assertIn(("Heat", 1950), self.search("Heat 1950", {"Heat": heat}))      # none: as you typed it
        ww = [{"id": 1, "name": "Wonder Woman 1984", "year": 2020}]
        self.assertEqual(self.search("Wonder Woman 1984", {"Wonder Woman 1984": ww,
                                                           "Wonder Woman": [{"id": 2, "name": "Wonder Woman", "year": 1984}]})[0],
                         ("Wonder Woman 1984", 2020))


class WindowTests(_Window):
    def test_the_queue_follows_the_encode(self):
        win = self.open()
        win.worker.stop()
        for i in range(60):
            win.queue.jobs.append(Job(f"{i}", f"/m/Film {i}.mkv", "p", "n", label=f"Film {i}"))
        win.queue.jobs[50].status = "running"
        with mock.patch.object(win.queue_table, "scrollToItem") as scroll:
            win.refresh_queue()
            win.refresh_queue()
        self.assertEqual(scroll.call_count, 1)
        self.assertEqual(scroll.call_args.args[0].row(), 50)
        win.queue.jobs[50].status = DONE

    def test_the_review_opens_as_you_left_it(self):
        from discrip.gui.dialogs import EpisodeReviewDialog
        from tests.test_green_ideas3 import plans_of
        for p in (plans := plans_of(45, 45)):
            p.title.source_file = "1.mpls"

        def show():
            return EpisodeReviewDialog(plans, "Show", "{show} {episode}", 1, state_dir=self.dir)
        d = show()
        d.resize(700, 444)
        d.reject()
        d = show()
        self.assertEqual((d.width(), d.height()), (700, 444))
        d.tree.header().resizeSection(3, 321)
        d._sizes.kept = True                                          # as a drag does
        d.reject()
        d = show()
        self.assertEqual(d.tree.columnWidth(3), 321)
        d._renumber()
        self.assertEqual(d.tree.columnWidth(3), 321)


for _n in [n for n in dir(_Window) if n.startswith("test_")]:
    setattr(WindowTests, _n, None)
del EncodeBase, Base, _Window

if __name__ == "__main__":
    unittest.main()
