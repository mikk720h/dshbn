"""Subtitles read straight out of an .mkv by its index."""

import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from discrip.mkvsubs import pgs_track


def el(i: int, *body: bytes) -> bytes:
    body = b"".join(body)
    return i.to_bytes((i.bit_length() + 7) // 8, "big") + (len(body) | 1 << 56).to_bytes(8, "big") + body


def mkv(indexed=True) -> bytes:
    segs = [b"\x16\x00\x03abc", b"\x80\x00\x00"]                       # two PGS segments in one block
    block = b"\x82" + struct.pack(">h", 250) + b"\x00" + zlib.compress(b"".join(segs))
    video = el(0xA3, b"\x81\x00\x00\x00" + bytes(99))
    when = el(0xE7, (4000).to_bytes(2, "big"))
    cluster = el(0x1F43B675, when, video, el(0xA0, el(0xA1, block), el(0x9B, b"\x64")))
    comp = el(0x6D80, el(0x6240, el(0x5034, el(0x4254, b"\x00"))))
    front = el(0x1549A966, el(0x2AD7B1, (1000000).to_bytes(3, "big"))) + el(
        0x1654AE6B, el(0xAE, el(0xD7, b"\x01")), el(0xAE, el(0xD7, b"\x02"), comp))

    def cues(at):
        spot = [el(0xF7, b"\x02"), el(0xF1, at.to_bytes(4, "big")),
                el(0xF0, (len(when) + len(video)).to_bytes(4, "big"))]
        return el(0x1C53BB6B, el(0xBB, el(0xB3, b"\x01"), el(0xB7, *spot[:3 if indexed else 2])))
    index = cues(len(front) + len(cues(0)))
    return el(0x1A45DFA3, b"") + el(0x18538067, front, index, cluster)


class MkvSubsTests(unittest.TestCase):
    def read(self, data, number=2):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x.mkv"
            f.write_bytes(data)
            return pgs_track(f, number)

    def test_only_the_subtitles_are_read_with_their_times(self):
        t = struct.pack(">II", 4250 * 90, 0)
        self.assertEqual(self.read(mkv()), b"PG" + t + b"\x16\x00\x03abc" + b"PG" + t + b"\x80\x00\x00")

    def test_anything_else_is_left_to_mkvextract(self):
        self.assertIsNone(self.read(mkv(), 3))
        self.assertIsNone(self.read(mkv(indexed=False)))
        self.assertIsNone(self.read(b"not a video"))
        whole = mkv()
        for n in range(0, len(whole) - 30, 7):                          # cut short anywhere: never an error
            self.read(whole[:n])


if __name__ == "__main__":
    unittest.main()
