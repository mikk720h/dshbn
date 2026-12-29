"""A Blu-ray subtitle track taken out of an .mkv by the file's own index.

mkvextract reads the whole file, which for an episode on a network drive is 5 GB for 20 MB of subtitles. The
index (Cues) that mkvmerge and HandBrake write says where every subtitle lies, so only those are read."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

SEGMENT, SEEKHEAD, INFO, TRACKS, CUES, CLUSTER = 0x18538067, 0x114D9B74, 0x1549A966, 0x1654AE6B, 0x1C53BB6B, 0x1F43B675
MOST = 64 * 1024 * 1024                                  # no head, index or subtitle is larger


def _num(b: bytes, p: int, keep: bool = False) -> tuple[int | None, int]:
    """An EBML number at p: (its value, where it ends). keep: an element's id, which keeps its length bits.
    None: "size not known"."""
    n = 9 - b[p].bit_length()
    if n > 8 or p + n > len(b):
        raise ValueError("not an EBML number")
    v = int.from_bytes(b[p:p + n], "big")
    if keep:
        return v, p + n
    whole = (1 << 7 * n) - 1
    return (None if v & whole == whole else v & whole), p + n


def _parts(b: bytes) -> list[tuple[int, bytes]]:
    out, p = [], 0
    while p < len(b):
        i, p = _num(b, p, True)
        size, p = _num(b, p)
        size = len(b) - p if size is None else size
        out.append((i, b[p:p + size]))
        p += size
    return out


def _uint(b: bytes) -> int:
    return int.from_bytes(b, "big")


def pgs_track(path: Path, number: int) -> bytes | None:
    """The .sup of one PGS track (`number`: Matroska's track number). None when the index doesn't list it or
    the file isn't laid out as expected: take it out with mkvextract then."""
    try:
        with open(path, "rb", buffering=0) as f:
            return _read(f, number)
    except (OSError, ValueError, IndexError, KeyError, TypeError, struct.error, zlib.error):
        return None


def _read(f, number: int) -> bytes | None:
    def at(pos: int, n: int) -> bytes:
        if n > MOST:
            raise ValueError("too large")
        f.seek(pos)
        got = bytearray()
        while len(got) < n:
            more = f.read(n - len(got))
            if not more:
                break
            got += more
        return bytes(got)

    def head(pos: int) -> tuple[int, int | None, int]:
        b = at(pos, 16)
        i, p = _num(b, 0, True)
        size, p = _num(b, p)
        return i, size, pos + p
    _, size, p = head(0)
    kind, _, seg = head(p + size)
    if kind != SEGMENT:
        return None
    where: dict[int, tuple[int, int]] = {}
    pos = seg
    for _ in range(20):                                  # what lies before the first cluster
        kind, size, p = head(pos)
        if kind == CLUSTER or size is None:
            break
        where[kind] = (p, size)
        if kind == SEEKHEAD:
            for k, v in _parts(at(p, size)):
                if k == 0x4DBB:
                    d = dict(_parts(v))
                    k2, size2, p2 = head(seg + _uint(d[0x53AC]))
                    where.setdefault(k2, (p2, size2))
        pos = p + size
    scale = _uint(dict(_parts(at(*where[INFO]))).get(0x2AD7B1, b"\x0f\x42\x40"))
    packed = None                                        # (0: zlib, 3: bytes taken off the front)
    for k, v in _parts(at(*where[TRACKS])):
        d = dict(_parts(v)) if k == 0xAE else {}
        if d and _uint(d[0xD7]) == number and 0x6D80 in d:
            how = dict(_parts(dict(_parts(d[0x6D80]))[0x6240]))
            c = dict(_parts(how[0x5034]))
            packed = _uint(c.get(0x4254, b"")), c.get(0x4255, b"")
            if packed[0] not in (0, 3):
                return None
    spots = set()
    for k, v in _parts(at(*where[CUES])):
        for k2, v2 in _parts(v) if k == 0xBB else ():
            if k2 == 0xB7:
                d = dict(_parts(v2))
                if _uint(d[0xF7]) == number:
                    if 0xF0 not in d:                    # only the cluster is given
                        return None
                    spots.add((_uint(d[0xF1]), _uint(d[0xF0])))
    if not spots:
        return None
    out, clusters = bytearray(), {}
    for cluster, off in sorted(spots):
        if cluster not in clusters:
            _, _, body = head(seg + cluster)
            b, q, when = at(body, 64), 0, None
            while when is None:
                i, q = _num(b, q, True)
                size, q = _num(b, q)
                if i == 0xE7:
                    when = _uint(b[q:q + size])
                q += size
            clusters[cluster] = body, when
        body, when = clusters[cluster]
        b = at(body + off, 65536)
        kind, q = _num(b, 0, True)
        size, q = _num(b, q)
        block = b[q:q + size] if q + size <= len(b) else at(body + off + q, size)
        if kind == 0xA0:                                 # a block with its duration
            block = dict(_parts(block))[0xA1]
        elif kind != 0xA3:
            return None
        track, q = _num(block, 0)
        if track != number or block[q + 2] & 0x06:       # another track's, or several laced together
            return None
        since = struct.unpack(">h", block[q:q + 2])[0]
        data = block[q + 3:]
        if packed:
            data = zlib.decompress(data) if packed[0] == 0 else packed[1] + data
        pts, p = round((when + since) * scale * 90 / 1e6) & 0xFFFFFFFF, 0
        while p + 3 <= len(data):
            n = 3 + _uint(data[p + 1:p + 3])
            out += b"PG" + struct.pack(">II", pts, 0) + data[p:p + n]
            p += n
    return bytes(out)
