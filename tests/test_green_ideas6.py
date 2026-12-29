"""The second pile of green ideas (29 Dec): bad discs, widescreen, subtitles for the hard of hearing, questions, and an
episode that lacks a language."""

import shutil
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import drivespeed, hearing, pipeline, readtest, seasonhelp, titlepick, tracknames
from discrip.config import LanguagesConfig
from discrip.series import Session
from discrip.tools import Tool
from tests.helpers import make_disc, make_title
from tests.test_pipeline import Base, ScriptedUI
from tests.test_window_fit import WindowFitTests as _Window


class ScratchTests(Base):
    def test_the_file_with_the_bad_spot_is_known(self):
        folder = self.dir / "disc" / "BDMV" / "STREAM"
        folder.mkdir(parents=True)
        for n in (800, 801):
            with open(folder / f"{n:05d}.m2ts", "wb") as f:
                f.truncate(40 * 1024 * 1024)

        def read(path, offset):
            if path.name == "00801.m2ts" and offset > 30 * 1024 * 1024:
                raise OSError("medium error")
        with mock.patch.object(readtest, "QUICK_NO", 0.0):
            test = readtest.run(self.dir / "disc", read=read)
        self.assertEqual(test.files, {"00801.M2TS"})

    def test_it_goes_last(self):
        t = [make_title(0, 2600, segments=[801]), make_title(1, 2600, segments=[802]), make_title(2, 2600, segments=[803])]
        self.assertEqual([x.id for x in readtest.last(t, {"00801.M2TS"})], [1, 2, 0])
        self.assertEqual([x.id for x in readtest.last(t, set())], [0, 1, 2])
        sc = SimpleNamespace(info=make_disc(t), stats={"bad_files": {"00802.M2TS"}})
        self.assertEqual(pipeline._scratched_last(sc, ["a", "b", "c"], lambda x: t["abc".index(x)]), ["a", "c", "b"])

    def test_the_drive_is_slowed_only_after_read_errors(self):
        asked = []
        sc = SimpleNamespace(source="disc:0", kind="dvd", mount=Path("E:/"), stats={})
        with mock.patch.object(drivespeed, "ask", lambda s, speed: asked.append(speed) or True):
            with drivespeed.slower(sc, False):
                pass
            self.assertEqual(asked, [])
            with self.assertRaises(ValueError), drivespeed.slower(sc):
                raise ValueError
        self.assertEqual(asked, [2770, drivespeed.FULL])
        self.assertFalse(drivespeed.ask(SimpleNamespace(source="iso:x", mount=None, kind=None), 1))


class WidescreenTests(unittest.TestCase):
    def pick(self, *titles, ask=None):
        info = make_disc([t for t, _ in titles], "FILM")
        for t, shape in titles:
            t.streams[0].attrs[titlepick.AP_VIDEO_ASPECT] = shape
        return titlepick.pick_titles(info, langs=LanguagesConfig(), min_length=600, ask=ask)

    def test_widescreen_is_taken(self):
        p = self.pick((make_title(0, 6000), "4:3"), (make_title(1, 6010), "16:9"), ask=lambda *a: self.fail("asked"))
        self.assertEqual([t.id for t in p.titles], [1])
        self.assertEqual(titlepick.other_films(p.titles[0], p.candidates), [])

    def test_other_shapes_are_left_alone(self):
        asked = []
        self.pick((make_title(0, 6000), "16:9"), (make_title(1, 6010), "16:9"), ask=lambda *a: asked.append(1) or [0])
        self.assertEqual(asked, [1])                                                  # two cuts: still a question
        p = self.pick((make_title(0, 6000), "4:3"), ask=None)
        self.assertEqual([t.id for t in p.titles], [0])
        asked.clear()                                                                 # the square one has the dub
        self.pick((make_title(0, 6000, audio=("eng", "dan")), "4:3"), (make_title(1, 6010), "16:9"),
                  ask=lambda *a: asked.append(1) or [0])


SRT = "{n}\n00:{m:02d}:{s:02d},000 --> 00:{m:02d}:{e:02d},000\n{t}\n\n"


def srt(path, lines, minutes=30):
    text = "".join(SRT.format(n=i + 1, m=i * minutes // len(lines), s=i % 50, e=i % 50 + 1, t=t) for i, t in enumerate(lines))
    Path(path).write_text(text)


class HearingTests(Base):
    PLAIN = ["Where were you last night?", "I was at home.", "(laughs) No.", "Come on, let us go."] + ["Yes, I know."] * 56
    SOUNDS = ["[door slams]", "JOHN: Where were you?", "I was at home.", "(engine starts)", "Come on."] * 12

    def test_the_words(self):
        self.assertTrue(hearing.for_hard_of_hearing(self.SOUNDS))
        self.assertFalse(hearing.for_hard_of_hearing(self.PLAIN))
        self.assertFalse(hearing.for_hard_of_hearing(["♪ la la la ♪"] * 20))

    @unittest.skipUnless(shutil.which("mkvmerge") and shutil.which("ffmpeg"), "needs MKVToolNix and ffmpeg")
    def test_with_real_files(self):
        srt(self.dir / "a.srt", self.SOUNDS)
        srt(self.dir / "b.srt", self.PLAIN)
        srt(self.dir / "c.srt", self.PLAIN)
        video = self.dir / "v.mkv"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=16x16:r=1:d=1800", str(video)], check=True)
        out = self.dir / "film.mkv"
        subprocess.run(["mkvmerge", "-q", "-o", str(out), str(video), "--language", "0:eng", str(self.dir / "a.srt"),
                        "--language", "0:eng", str(self.dir / "b.srt"), "--language", "0:dan", str(self.dir / "c.srt")], check=True)
        tool = Tool("mkvmerge", (shutil.which("mkvmerge"),))
        self.assertEqual(hearing.look(tool, out, None, ["dan", "eng"]), ([2, 1, 3], [1]))
        self.assertIsNone(hearing.look(tool, out, [1, 3]))
        tracknames.name_subtitles(tool, out)
        import json
        subs = [t["properties"] for t in json.loads(subprocess.run(["mkvmerge", "-J", str(out)], capture_output=True).stdout)
                ["tracks"] if t["type"] == "subtitles"]
        self.assertEqual(subs[0]["track_name"], "English SDH")
        self.assertTrue(subs[0]["flag_hearing_impaired"])
        self.assertEqual(hearing.look(tool, out, None, ["dan", "eng"]), ([2, 1, 3], [1]))      # by its name now


class LanguageTests(unittest.TestCase):
    WANT = {"audio": ["dan", "eng"], "subtitle": ["dan"]}

    def session(self, *episodes):
        s = Session("Show", 1)
        s.record_disc("a", "D1", list(range(1, len(episodes) + 1)))
        s.discs["a"]["languages"] = {str(n): {"audio": a, "subtitle": b} for n, (a, b) in enumerate(episodes, 1)}
        return s

    def test_one_without(self):
        full = (["dan", "eng"], ["dan"])
        self.assertEqual(seasonhelp.lacking(self.session(full, full, full, (["eng"], ["dan"])), "a", self.WANT),
                         {4: "no Danish sound"})
        self.assertEqual(seasonhelp.lacking(self.session(full, full, full, full), "a", self.WANT), {})
        self.assertEqual(seasonhelp.lacking(self.session(full, (["eng"], [])), "a", self.WANT), {})
        english = (["eng"], [])
        self.assertEqual(seasonhelp.lacking(self.session(english, english, full, english), "a", self.WANT), {})


class QuestionTests(_Window):
    def test_a_new_series_is_one_question(self):
        from discrip.gui.dialogs import StartSessionDialog
        d = StartSessionDialog(None, "Matador", 2)
        d.for_disc(5, "The episode lengths fit season 2, says TMDB.")
        self.assertEqual(d.values()[:3], ("Matador", 2, 5))
        self.app.processEvents()

    def test_nothing_is_asked_in_the_middle(self):
        from discrip.gui.bridge import Bridge, GuiUI
        import threading
        ui, later = GuiUI(Bridge(), threading.Event()), []
        ui.later = lambda lang, c: later.append(lang)
        ui.rip_started("x", 1, 1)
        self.assertIsNone(ui.ask_subtitle_language("dan", Path("x"), [1, 2]))
        self.assertEqual(later, ["dan"])


class SeriesAnswerTests(Base):
    def test_the_answer_starts_the_series(self):
        from tests.test_pipeline import SERIES_DISC
        self.use_disc(SERIES_DISC)
        ui = ScriptedUI(confirm=True)
        ui.ask_series = lambda show, season, first, why="": ("Matador", 3, 4)
        r = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(mode="series"), ui)
        self.assertIn("Matador S03E04", r.jobs[0].label)
        self.assertFalse([a for a in ui.asked if a[0] == "text"])


for _n in [n for n in dir(_Window) if n.startswith("test_")]:
    setattr(QuestionTests, _n, None)
del Base, _Window

if __name__ == "__main__":
    unittest.main()
