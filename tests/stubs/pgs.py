"""Tiny PGS (.sup) writer for tests: n subtitle events, each a small solid box, plus a fade."""

import struct


def _segment(kind: int, pts: float, body: bytes) -> bytes:
    t = int(pts * 90000)
    return b"PG" + struct.pack(">IIBH", t, t, kind, len(body)) + body


def _rle_box(width: int, height: int, color: int) -> bytes:
    out = bytearray()
    for _ in range(height):
        out += bytes((0, 0xC0 | (width >> 8), width & 0xFF, color))   # 11LLLLLL LLLLLLLL color
        out += b"\x00\x00"                                               # end of line
    return bytes(out)


def make_sup(events: int, *, start: float = 10.0, every: float = 4.0, show: float = 2.0,
             fades: int = 0, width: int = 40, height: int = 6) -> bytes:
    """`events` lines; the first `fades` of them also get a palette-only update (not a new line)."""
    data = bytearray()
    palette = bytes((0, 0)) + bytes((1, 235, 128, 128, 255))               # id 1 = white, opaque
    for i in range(events):
        t = start + i * every
        pcs = struct.pack(">HHBHBBBB", 1920, 1080, 0x10, i, 0x80, 0, 0, 1) + struct.pack(">HBBHH", 0, 0, 0, 100, 900)
        rle = _rle_box(width, height, 1)
        ods = struct.pack(">HBB", 0, 0, 0xC0) + struct.pack(">I", len(rle) + 4)[1:] + struct.pack(">HH", width, height) + rle
        data += _segment(0x16, t, pcs) + _segment(0x14, t, palette) + _segment(0x15, t, ods) + _segment(0x80, t, b"")
        if i < fades:                                                    # palette update: same line
            fade = struct.pack(">HHBHBBBB", 1920, 1080, 0x10, i, 0x00, 0x80, 0, 1) + struct.pack(">HBBHH", 0, 0, 0, 100, 900)
            data += _segment(0x16, t + 0.5, fade) + _segment(0x14, t + 0.5, palette) + _segment(0x80, t + 0.5, b"")
        clear = struct.pack(">HHBHBBBB", 1920, 1080, 0x10, i, 0x00, 0, 0, 0)
        data += _segment(0x16, t + show, clear) + _segment(0x80, t + show, b"")
    return bytes(data)
