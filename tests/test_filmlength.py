"""The film's length against TMDB's runtime, and films split over two discs."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import filmlength
from discrip.jobqueue import DONE, EncodeQueue, Job
from discrip.titlepick import Candidate
from tests.helpers import make_config, make_disc, make_title, stub_tool


def pick_of(titles, source="score"):
    return SimpleNamespace(titles=[titles[0]], source=source, flagged="",
                           candidates=[Candidate(t) for t in titles])


class LengthCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.cfg = make_config(self.dir, tmdb={"api_key": "a" * 32})
        self.queue = EncodeQueue(self.dir / "queue.json")

    def check(self, titles, label="FILM", runtime=222 * 60, source="score", display="Gone with the Wind (1939)"):
        sc = SimpleNamespace(info=make_disc(titles, label), label=label, db=None)
        pick = pick_of(titles, source)
        with mock.patch.object(filmlength, "runtime", return_value=(runtime, "TMDB")):
            return filmlength.check(self.cfg, sc, pick, "Gone with the Wind", 1939, self.queue, display), pick

    def test_right_length_is_ok(self):
        res, pick = self.check([make_title(0, 220 * 60)])
        self.assertEqual((res.verdict, pick.flagged), ("ok", ""))

    def test_pal_speed_up_is_still_ok(self):
        res, _ = self.check([make_title(0, int(222 * 60 * 0.96))])
        self.assertEqual(res.verdict, "ok")

    def test_too_short_switches_to_the_title_with_the_films_length(self):
        res, pick = self.check([make_title(0, 150 * 60), make_title(1, 221 * 60)])
        self.assertEqual((res.verdict, pick.titles[0].id), ("switched", 1))

    def test_too_short_from_thediscdb_is_only_flagged(self):
        res, pick = self.check([make_title(0, 150 * 60), make_title(1, 221 * 60)], source="thediscdb")
        self.assertEqual((res.verdict, pick.titles[0].id), ("short", 0))
        self.assertIn("150 min but Gone with the Wind runs 222 min", pick.flagged)

    def test_half_the_film_is_part_1_and_the_next_disc_part_2(self):
        res, _ = self.check([make_title(0, 118 * 60)], label="GONE_WITH_THE_WIND_D1")
        self.assertEqual(res.verdict, "part1")
        whole = self.dir / "M" / "Gone with the Wind (1939)" / "Gone with the Wind (1939).mkv"
        self.assertEqual(filmlength.part_path(whole, 1).name, "Gone with the Wind (1939) - part1.mkv")
        self.queue.add(Job(src="a", dst=str(filmlength.part_path(whole, 1)), preset_file="p", preset_name="n",
                           expected_duration=118 * 60, part=1, parts=2, whole=str(whole)))
        res2, _ = self.check([make_title(0, 104 * 60)], label="GONE_WITH_THE_WIND_D2")
        self.assertEqual(res2.verdict, "part2")
        self.assertEqual(res2.first.part, 1)
        # another film is never taken for part 2
        res3, _ = self.check([make_title(0, 104 * 60)], label="BEN_HUR_D2", display="Ben-Hur (1959)")
        self.assertNotEqual(res3.verdict, "part2")

    def test_unknown_runtime_does_nothing(self):
        res, pick = self.check([make_title(0, 30 * 60)], runtime=0)
        self.assertEqual((res.verdict, pick.flagged), ("unknown", ""))

    def test_label_disc(self):
        self.assertEqual(filmlength.label_disc("GONE_WITH_THE_WIND_D1"), 1)
        self.assertEqual(filmlength.label_disc("BEN HUR DISC 2"), 2)
        self.assertIsNone(filmlength.label_disc("ALIEN"))


class JoinTests(unittest.TestCase):
    def test_parts_are_joined_when_both_are_encoded(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            cfg = make_config(d)
            queue = EncodeQueue(d / "queue.json")
            whole = d / "M" / "Film (1939)" / "Film (1939).mkv"
            whole.parent.mkdir(parents=True)
            jobs = []
            for n, minutes in ((1, 118), (2, 104)):
                part = filmlength.part_path(whole, n)
                part.write_bytes(b"\x1a\x45\xdf\xa3" + bytes(256))
                part.with_name(part.name + ".tracks.json").write_text(json.dumps(
                    {"duration": minutes * 60, "tracks": [{"type": "video", "lang": "und"}]}))
                jobs.append(queue.add(Job(src="r", dst=str(part), preset_file="p", preset_name="n",
                                          expected_duration=minutes * 60, part=n, parts=2, whole=str(whole))))
            tools = SimpleNamespace(mkvmerge=stub_tool("mkvmerge", "fake_mkvmerge.py"), ffprobe=None)
            queue.update(jobs[0], status=DONE)
            self.assertIsNone(filmlength.join_when_complete(queue, cfg, tools, jobs[0]))   # part 2 not done yet
            queue.update(jobs[1], status=DONE)
            self.assertEqual(filmlength.join_when_complete(queue, cfg, tools, jobs[1]), whole)
            self.assertTrue(whole.is_file())
            self.assertFalse(filmlength.part_path(whole, 1).exists() or filmlength.part_path(whole, 2).exists())
            self.assertEqual([(Path(j.dst), j.expected_duration) for j in queue.jobs], [(whole, 222 * 60)])


if __name__ == "__main__":
    unittest.main()
