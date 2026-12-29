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


def picture_sup(width: int, height: int, pixels: bytes, palette: dict[int, int], start: float = 1.0) -> bytes:
    """One line whose picture is `pixels` (a palette index each); palette: index -> brightness (16-235)."""
    rle = bytearray()
    for y in range(height):
        row, x = pixels[y * width:(y + 1) * width], 0
        while x < width:
            c, n = row[x], 1
            while x + n < width and row[x + n] == c and n < 63:
                n += 1
            rle += bytes([0, n]) if c == 0 else bytes([0, 0x80 | n, c])
            x += n
        rle += b"\x00\x00"

    def seg(kind, body, at):
        return b"PG" + int(at * 90000).to_bytes(4, "big") + bytes(4) + bytes([kind]) + len(body).to_bytes(2, "big") + body
    size = (1920).to_bytes(2, "big") + (1080).to_bytes(2, "big")
    pcs = size + b"\x10\x00\x00\x80\x00\x00\x01" + b"\x00\x00\x00\x00" + (100).to_bytes(2, "big") + (900).to_bytes(2, "big")
    pds = b"\x00\x00" + b"".join(bytes([k, y, 128, 128, 255]) for k, y in palette.items())
    whole = width.to_bytes(2, "big") + height.to_bytes(2, "big") + bytes(rle)
    ods = b"\x00\x00\x00\xc0" + len(whole).to_bytes(3, "big") + whole
    return (seg(0x16, pcs, start) + seg(0x14, pds, start) + seg(0x15, ods, start) + seg(0x80, b"", start)
            + seg(0x16, size + b"\x10\x00\x01\x00\x00\x00\x00", start + 2) + seg(0x80, b"", start + 2))
