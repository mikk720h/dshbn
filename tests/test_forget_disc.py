"""Forget this disc: the next time it goes in it is planned afresh, numbered where it started."""

import json
import tempfile
import unittest
from pathlib import Path

from discrip import pipeline
from discrip.jobqueue import DONE, EncodeQueue, Job
from discrip.series import SessionStore
from tests.helpers import make_config


class ForgetDiscTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_config(Path(self.tmp.name))
        self.state = self.cfg.state_dir
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "known_discs.json").write_text(json.dumps({
            "HASH2": {"name": "Show", "episodes": [{"episode": 7}], "label": "SHOW_S3_D2"},
            "OTHER": {"name": "Film", "label": "FILM"}}), encoding="utf-8")
        self.store = SessionStore(self.state)
        s = self.store.start("Show", 3, 1)
        s.record_disc("HASH1", "SHOW_S3_D1", [1, 2, 3, 4, 5, 6])
        s.record_disc("HASH2", "SHOW_S3_D2", [7, 8, 9, 10, 11, 12])
        s.record_disc("HASH3", "SHOW_S3_D3", [13, 14, 15])
        self.store.save(s)
        self.q = EncodeQueue(self.state / "queue.json")
        self.job = self.q.add(Job(src="t1.mkv", dst="S3.E7.mp4", preset_file="", preset_name="", kind="episode",
                                  label="Show S03E07", disc_key="HASH2", title_key="|1210", status=DONE))
        self.other = self.q.add(Job(src="t2.mkv", dst="S3.E1.mp4", preset_file="", preset_name="", kind="episode",
                                    disc_key="HASH1", title_key="|1200", status=DONE))

    def tearDown(self):
        self.tmp.cleanup()

    def test_everything_remembered_of_the_disc_is_forgotten(self):
        done = pipeline.forget_disc(self.cfg, self.q, "HASH2")
        self.assertEqual(len(done), 3)
        known = json.loads((self.state / "known_discs.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(known), ["OTHER"])
        s = self.store.active()
        self.assertFalse(s.has_disc("HASH2"))
        self.assertTrue(s.has_disc("HASH1"))
        self.assertEqual(s.forgotten_first("HASH2"), 7)
        self.assertEqual(s.next_episode, 16)                     # the later discs keep their numbers
        self.assertEqual((self.job.disc_key, self.job.title_key), ("", ""))
        self.assertEqual(self.other.disc_key, "HASH1")
        saved = {j.id: j.disc_key for j in EncodeQueue(self.q.path).jobs}
        self.assertEqual((saved[self.job.id], saved[self.other.id]), ("", "HASH1"))

    def test_ripping_it_again_records_it_again(self):
        pipeline.forget_disc(self.cfg, self.q, "HASH2")
        s = self.store.active()
        s.record_disc("HASH2", "SHOW_S3_D2", [7, 8, 9, 10, 11, 12, 13])
        self.assertTrue(s.has_disc("HASH2"))
        self.assertIsNone(s.forgotten_first("HASH2"))

    def test_a_disc_nothing_is_known_of(self):
        self.assertEqual(pipeline.forget_disc(self.cfg, self.q, "NOPE"), [])


if __name__ == "__main__":
    unittest.main()
