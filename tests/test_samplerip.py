import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip import pipeline, samplerip, subcheck, tracks
from discrip.config import LanguagesConfig
from discrip.robot import AP_STREAM_FLAGS, FLAG_FORCED_SUBTITLES
from tests.helpers import make_config, make_title
from tests.test_pipeline import PRESET, Base, ScriptedUI, toolset

PLACEHOLDER = b"This file was not properly finalized" + b"\n" * 10


def partial_file(d, info_at=1207):
    f = Path(d) / "sample.mkv"
    body = PLACEHOLDER + bytes(info_at - len(PLACEHOLDER)) + b"\x15\x49\xa9\x66" + b"REST-OF-THE-FILE"
    f.write_bytes(body)
    return f


def evangelion_title():
    # subtitles: eng, eng forced, eng, eng forced, eng, eng forced, eng, eng forced
    t = make_title(1, 1400, audio=("eng",), subs=("eng",) * 8)
    for st in t.streams[3::2]:
        st.attrs[AP_STREAM_FLAGS] = str(FLAG_FORCED_SUBTITLES)
    return t


class FixTests(unittest.TestCase):
    def test_header_written_over_the_placeholder(self):
        with tempfile.TemporaryDirectory() as d:
            f = partial_file(d)
            size = f.stat().st_size
            self.assertTrue(samplerip.fix_partial_mkv(f))
            data = f.read_bytes()
            self.assertTrue(data.startswith(b"\x1a\x45\xdf\xa3"))               # EBML header
            self.assertIn(b"matroska", data[:64])
            self.assertEqual(data.find(b"\x15\x49\xa9\x66"), 1207)              # Info where it was
            self.assertTrue(data.endswith(b"REST-OF-THE-FILE"))
            self.assertEqual(f.stat().st_size, size)
            self.assertFalse(samplerip.fix_partial_mkv(f))                      # already fine: untouched


class NumberTests(unittest.TestCase):
    def test_forced_tracks_are_left_out_and_numbers_follow_the_real_rip(self):
        cfg = make_config(Path("/tmp"))
        numbers = samplerip.final_numbers(evangelion_title(), cfg)
        self.assertEqual(numbers, [1, None, 2, None, 3, None, 4, None])
        reports = [subcheck.TrackReport(n, n + 2, "eng") for n in range(1, 9)]
        shown = samplerip.renumber(reports, numbers)
        self.assertEqual([(r.number, r.play_number) for r in shown], [(1, 1), (2, 3), (3, 5), (4, 7)])
        self.assertEqual(len(samplerip.renumber(reports[:5], numbers)), 5)     # doesn't fit: shown as is


class SeekableTests(unittest.TestCase):
    def test_without_mkvmerge_the_sample_stays_as_it_is(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "s.mkv"
            f.write_bytes(b"x")
            self.assertEqual(samplerip.make_seekable(None, f), f)

    def test_moments_skip_the_opening(self):
        events = [subcheck.SubEvent(float(t), float(t) + 2) for t in range(10, 240, 10)]
        r = subcheck.TrackReport(1, 3, "eng", events=events)
        moments = subcheck.sample_moments([r], 8, skip=samplerip.SKIP_OPENING)
        self.assertTrue(moments and min(moments) >= samplerip.SKIP_OPENING)
        early = subcheck.TrackReport(1, 3, "eng", events=events[:3])           # nothing after the opening
        self.assertTrue(subcheck.sample_moments([early], 8, skip=90))           # then use what there is


class PickTests(unittest.TestCase):
    def test_picked_subtitle_wins_and_is_remembered_as_asked(self):
        t = make_title(1, 1400, audio=("eng", "eng"), subs=("eng",) * 4)
        langs = LanguagesConfig(duplicate_audio="best", duplicate_subtitles="most")
        memory = {tracks.layout_key(t, langs): {"audio": None, "subtitles": [2]}}
        c = tracks.TrackChooser(langs, None, memory, subtitles=[4]).choose(t)
        self.assertEqual((c.subtitles, c.by_lines, c.decided), ([4], [], "ask"))
        c = tracks.TrackChooser(LanguagesConfig(), None, subtitles=[9]).choose(t)        # doesn't fit
        self.assertIsNone(c)                                                             # rules: keep all


class SampleRipTests(Base):
    def test_sample_rip_and_the_pick_for_the_real_rip(self):
        s = samplerip.rip_sample(self.cfg, self.tools, "disc:0", seconds=60)
        self.assertTrue(s.path.is_file())
        self.assertTrue(s.path.name.endswith("-sample.mkv"))                     # rewritten: seekable
        self.assertEqual([p.name for p in s.path.parent.glob("*.mkv")], [s.path.name])   # raw one gone
        self.assertEqual(s.title.source_file, "00800.mpls")                     # the longest title
        self.assertEqual(s.label, "THE_MATRIX")
        samplerip.remove_sample(self.cfg)
        self.assertFalse(samplerip.sample_folder(self.cfg).exists())
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue,
                                pipeline.RipOptions(year=1999, subtitle_pick=[1]), ScriptedUI())
        self.assertEqual(res.jobs[0].subtitle_tracks, [1])
