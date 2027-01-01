"""Blu-ray subtitle tracks taken out of an .mkv by the file's own index.

mkvextract reads the whole file, which for an episode on a network drive is 5 GB for 20 MB of subtitles. The
index (Cues) that mkvmerge and HandBrake write says where every subtitle lies, so only those are read.
MakeMKV's index only lists the picture: a rip is read from one moment to another instead (pgs_part)."""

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
    got = pgs_tracks(path, [number])
    return got.get(number) or None if got else None


def pgs_tracks(path: Path, numbers: list[int], until: float | None = None) -> dict[int, bytes] | None:
    """{track number: its .sup} of several PGS tracks, read in one go (`until`: only what is shown before that
    second). A track the index doesn't list while it lists another one is empty. None: as for pgs_track."""
    return _quietly(path, lambda f: _by_index(_Mkv(f, numbers), until))


def pgs_part(path: Path, numbers: list[int], start: float, end: float) -> dict[int, bytes] | None:
    """{track number: its .sup} of PGS tracks between two moments. For a rip, whose index lists only the picture:
    just that stretch of the file is read. None when the file isn't laid out as expected."""
    return _quietly(path, lambda f: _by_time(_Mkv(f, numbers), start, end))


def times(path: Path, numbers: list[int]) -> dict[int, list[float]] | None:
    """{track number: when each of its subtitles is shown (s)} from the index alone, whatever kind they are. None when
    the index doesn't list every one of these tracks (a rip, or an empty track): the file has to be read then."""
    def read(f):
        out: dict[int, set] = {n: set() for n in numbers}
        m = _Mkv(f, [])
        for when, track, _, off in m.cues:
            if track in out and off is not None:
                out[track].add(when)
        return {n: [m.seconds(t) for t in sorted(ts)] for n, ts in out.items()} if all(out.values()) else None
    return _quietly(path, read)


def _quietly(path: Path, read):
    try:
        with open(path, "rb", buffering=0) as f:
            return read(f)
    except (OSError, ValueError, IndexError, KeyError, TypeError, struct.error, zlib.error):
        return None


class _Mkv:
    """What an .mkv's head says: where its index is, its clock, and how the wanted tracks are packed."""

    def __init__(self, f, numbers: list[int]):
        self.f, self.numbers = f, list(numbers)
        _, size, p = self.head(0)
        kind, size, self.seg = self.head(p + size)
        if kind != SEGMENT:
            raise ValueError("not an .mkv")
        self.end = None if size is None else self.seg + size
        where: dict[int, tuple[int, int]] = {}
        pos = self.seg
        for _ in range(20):                              # what lies before the first cluster
            kind, size, p = self.head(pos)
            if kind == CLUSTER or size is None:
                break
            where[kind] = (p, size)
            if kind == SEEKHEAD:
                for k, v in _parts(self.at(p, size)):
                    if k == 0x4DBB:
                        d = dict(_parts(v))
                        k2, size2, p2 = self.head(self.seg + _uint(d[0x53AC]))
                        where.setdefault(k2, (p2, size2))
            pos = p + size
        self.scale = _uint(dict(_parts(self.at(*where[INFO]))).get(0x2AD7B1, b"\x0f\x42\x40"))
        self.packed = {}                                 # track -> (0: zlib, 3: bytes taken off the front)
        for k, v in _parts(self.at(*where[TRACKS])):
            d = dict(_parts(v)) if k == 0xAE else {}
            if d and _uint(d[0xD7]) in self.numbers and 0x6D80 in d:
                how = dict(_parts(dict(_parts(d[0x6D80]))[0x6240]))
                c = dict(_parts(how[0x5034]))
                packed = _uint(c.get(0x4254, b"")), c.get(0x4255, b"")
                if packed[0] not in (0, 3):
                    raise ValueError("packed in an unknown way")
                self.packed[_uint(d[0xD7])] = packed
        self.cues = []                                   # (time, track, cluster, place in the cluster or None)
        for k, v in _parts(self.at(*where[CUES])):
            every = _parts(v) if k == 0xBB else []
            when = next((_uint(b) for i, b in every if i == 0xB3), 0)
            for k2, v2 in every:
                if k2 == 0xB7:
                    d = dict(_parts(v2))
                    self.cues.append((when, _uint(d[0xF7]), _uint(d[0xF1]), _uint(d[0xF0]) if 0xF0 in d else None))

    def at(self, pos: int, n: int) -> bytes:
        if n > MOST:
            raise ValueError("too large")
        self.f.seek(pos)
        got = bytearray()
        while len(got) < n:
            more = self.f.read(n - len(got))
            if not more:
                break
            got += more
        return bytes(got)

    def head(self, pos: int) -> tuple[int, int | None, int]:
        b = self.at(pos, 16)
        i, p = _num(b, 0, True)
        size, p = _num(b, p)
        return i, size, pos + p

    def seconds(self, ticks: int) -> float:
        return ticks * self.scale / 1e9

    def sup(self, track: int, data: bytes, ticks: int) -> bytes:
        """A block's subtitle as it stands in a .sup file."""
        if track in self.packed:
            how, front = self.packed[track]
            data = zlib.decompress(data) if how == 0 else front + data
        out, pts, p = bytearray(), round(ticks * self.scale * 90 / 1e6) & 0xFFFFFFFF, 0
        while p + 3 <= len(data):
            n = 3 + _uint(data[p + 1:p + 3])
            out += b"PG" + struct.pack(">II", pts, 0) + data[p:p + n]
            p += n
        return bytes(out)


def _block(kind: int, body: bytes) -> tuple[int, int, bytes] | None:
    """(track, time in its cluster, data) of a block. None: several laced together."""
    if kind == 0xA0:                                     # a block with its duration
        body = dict(_parts(body))[0xA1]
    track, q = _num(body, 0)
    if body[q + 2] & 0x06:
        return None
    return track, struct.unpack(">h", body[q:q + 2])[0], body[q + 3:]


def _by_index(m: _Mkv, until: float | None) -> dict[int, bytes] | None:
    mine = [c for c in m.cues if c[1] in m.numbers]
    if not mine or any(off is None for *_, off in mine):  # not listed, or only its cluster is given
        return None
    spots = {(cluster, off, track) for when, track, cluster, off in mine if until is None or m.seconds(when) < until}
    out, clusters = {n: bytearray() for n in m.numbers}, {}
    for cluster, off, number in sorted(spots):           # in the order they lie in the file
        if cluster not in clusters:
            _, _, body = m.head(m.seg + cluster)
            b, q, when = m.at(body, 64), 0, None
            while when is None:
                i, q = _num(b, q, True)
                size, q = _num(b, q)
                if i == 0xE7:
                    when = _uint(b[q:q + size])
                q += size
            clusters[cluster] = body, when
        body, when = clusters[cluster]
        b = m.at(body + off, 65536)
        kind, q = _num(b, 0, True)
        size, q = _num(b, q)
        if kind not in (0xA0, 0xA3):
            return None
        got = _block(kind, b[q:q + size] if q + size <= len(b) else m.at(body + off + q, size))
        if got is None or got[0] != number:              # another track's, or several laced together
            return None
        out[number] += m.sup(number, got[2], when + got[1])
    return {n: bytes(b) for n, b in out.items()}


def _by_time(m: _Mkv, start: float, end: float) -> dict[int, bytes] | None:
    before = [cluster for when, _, cluster, _ in m.cues if m.seconds(when) <= start]
    if not before:
        return None
    out, pos, first = {n: bytearray() for n in m.numbers}, m.seg + max(before), True
    while m.end is None or pos < m.end:
        try:
            kind, size, p = m.head(pos)
        except (ValueError, IndexError):                 # the end of the file
            break
        if size is None or (first and kind != CLUSTER):
            return None
        first = False
        if kind == CLUSTER:
            when, body = None, m.at(p, size)
            q = 0
            while q < len(body):
                i, q = _num(body, q, True)
                n, q = _num(body, q)
                if n is None or q + n > len(body):
                    return None
                if i == 0xE7:
                    when = _uint(body[q:q + n])
                    if m.seconds(when) >= end:
                        return {k: bytes(b) for k, b in out.items()}
                elif i in (0xA0, 0xA3):
                    # its track without unpacking it: nearly every block is picture or sound
                    if i == 0xA3 and _num(body[q:q + 8], 0)[0] not in out:
                        q += n
                        continue
                    got = _block(i, body[q:q + n])
                    if got and got[0] in out:
                        if start <= m.seconds(when + got[1]) < end:
                            out[got[0]] += m.sup(got[0], got[2], when + got[1])
                    elif got is None and i == 0xA3:
                        return None
                q += n
        pos = p + size
    return {k: bytes(b) for k, b in out.items()}
