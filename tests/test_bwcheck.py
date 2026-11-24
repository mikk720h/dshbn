"""Black-and-white films are encoded in grayscale."""

import json
import os
import struct
import tempfile
import unittest
import zlib
from dataclasses import replace
from pathlib import Path
from unittest import mock

from discrip import bwcheck, jobqueue
from discrip.jobqueue import Job, run_job
from tests.helpers import make_config
from tests.test_pipeline import PRESET, toolset


def png(rows, filters):
    """An 8-bit RGB PNG; rows: [[(r, g, b), ...]], one PNG filter type per row (written as given)."""
    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
    width, height = len(rows[0]), len(rows)
    raw, prev = b"", bytes(width * 3)
    for row, f in zip(rows, filters):
        line = bytes(c for px in row for c in px)
        if f == 1:      # Sub: each byte minus the byte one pixel to the left
            enc = bytes((line[x] - (line[x - 3] if x >= 3 else 0)) & 255 for x in range(len(line)))
        elif f == 2:    # Up: minus the byte above
            enc = bytes((line[x] - prev[x]) & 255 for x in range(len(line)))
        else:
            enc = line
        raw += bytes([f]) + enc
        prev = line
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class ColourTests(unittest.TestCase):
    def test_read_png_with_filters(self):
        rows = [[(10, 20, 30), (40, 50, 60)], [(70, 80, 90), (100, 110, 120)], [(1, 2, 3), (4, 5, 6)]]
        self.assertEqual(bwcheck.read_png(png(rows, [0, 1, 2])), [px for row in rows for px in row])

    def test_colourfulness(self):
        self.assertEqual(bwcheck.colourfulness([(80, 80, 80), (200, 201, 199)]), 1.0)
        self.assertGreater(bwcheck.colourfulness([(200, 40, 40), (30, 90, 200)]), 100)

    def test_decision(self):
        grey = [(v, v + 1, v) for v in range(0, 250, 5)]
        red = [(200, 30, 30)] * 50
        self.assertTrue(bwcheck.is_black_and_white(Path("x"), 6000, grab=lambda at: grey))
        # one coloured scene (The Wizard of Oz) and it's a colour film
        frames = iter([grey, grey, red, grey, grey])
        self.assertFalse(bwcheck.is_black_and_white(Path("x"), 6000, grab=lambda at: next(frames)))
        self.assertIsNone(bwcheck.is_black_and_white(Path("x"), 6000, grab=lambda at: []))   # nothing read
        self.assertIsNone(bwcheck.is_black_and_white(Path("x"), 60, grab=lambda at: grey))   # too short


class EncodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        cfg = make_config(self.dir, handbrake={"preset_file": str(PRESET), "preset_name": "My Preset"})
        self.cfg = replace(cfg, handbrake=replace(cfg.handbrake, grayscale_for_bw=True))
        self.tools = toolset()
        self.log = self.dir / "hb.log"
        env = mock.patch.dict(os.environ, {"FAKE_HB_LOG": str(self.log)})
        env.start()
        self.addCleanup(env.stop)
        jobqueue._bw_by_disc.clear()

    def encode(self, bw, kind="movie", disc="", name="x"):
        src = self.dir / "raw" / f"{name}.mkv"
        src.parent.mkdir(exist_ok=True)
        src.write_bytes(b"\0" * 2048)
        Path(str(src) + ".tracks.json").write_text(json.dumps({"duration": 6000, "tracks": [
            {"type": "video", "lang": "und"}, {"type": "audio", "lang": "dan"}]}))
        job = Job(str(src), str(self.dir / "out" / f"{name}.mkv"), str(PRESET), "My Preset", expected_duration=6000,
                  kind=kind, disc_key=disc)
        with mock.patch.object(bwcheck, "is_black_and_white", return_value=bw) as checked:
            run_job(job, self.cfg, self.tools)
        argv = json.loads(self.log.read_text().splitlines()[-1])
        return "--grayscale" in argv, checked.call_count

    def test_black_and_white_film_is_encoded_in_grayscale(self):
        self.assertEqual(self.encode(True), (True, 1))
        self.assertEqual(self.encode(False, name="y"), (False, 1))
        self.assertEqual(self.encode(None, name="z"), (False, 1))           # couldn't tell: colour

    def test_one_check_per_disc_for_episodes_and_none_for_extras(self):
        self.assertEqual(self.encode(True, "episode", "DISC1", "e1"), (True, 1))
        self.assertEqual(self.encode(True, "episode", "DISC1", "e2"), (True, 0))   # same disc: not looked again
        self.assertEqual(self.encode(True, "extra", "DISC1", "x1"), (False, 0))

    def test_turned_off(self):
        self.cfg = replace(self.cfg, handbrake=replace(self.cfg.handbrake, grayscale_for_bw=False))
        self.assertEqual(self.encode(True), (False, 0))


if __name__ == "__main__":
    unittest.main()
