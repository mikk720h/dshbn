"""A DVD's own title lengths, read from its IFO files (they are never encrypted).

MakeMKV sometimes keeps only the first cell of a DVD programme: How I Met Your Mother season 4
disc 2 has an episode made of two cells (5:29 + 15:13), and MakeMKV lists it as a 5:29 title.
Taken as an extra, that episode went missing and every episode after it got the number before
its own. `mark_cut_short` finds such titles: their length is the first cell(s) of a programme
that plays for longer, and it notes the programme's full length on the title.
"""
from __future__ import annotations

import logging
import re
import struct
from pathlib import Path

from discrip.robot import DiscInfo, Title

log = logging.getLogger(__name__)

FULL_LENGTH = 10_001          # Title.attrs key: the programme's full length in seconds (not MakeMKV's)
SOURCE = 10_002               # Title.attrs key: "1/5", title set 1, programme chain 5 (DVD)
ADDED_MSG = 3028              # MakeMKV: "Title #1/4 was added (1 cell(s), 0:05:29)"
ADDED_RE = re.compile(r"Title #(\d+)(?:/(\d+))? was added \((\d+) cell")
SLACK = 2                     # seconds: MakeMKV's length vs the cells' length
MIN_MISSING = 60              # seconds the programme must play for beyond MakeMKV's title


def _bcd(x: int) -> int:
    return (x >> 4) * 10 + (x & 15)


def _seconds(b: bytes, o: int) -> int:
    return _bcd(b[o]) * 3600 + _bcd(b[o + 1]) * 60 + _bcd(b[o + 2])


def programmes(ifo: bytes) -> list[list[int]]:
    """Each programme chain of a VTS_xx_0.IFO as its cells' lengths in seconds, in play order."""
    u32 = lambda o: struct.unpack_from(">I", ifo, o)[0]   # noqa: E731
    u16 = lambda o: struct.unpack_from(">H", ifo, o)[0]   # noqa: E731
    out = []
    try:
        pgcit = u32(0xCC) * 2048
        for i in range(u16(pgcit)):
            p = pgcit + u32(pgcit + 8 + i * 8 + 4)
            cells, table = ifo[p + 3], u16(p + 0xE8)
            out.append([_seconds(ifo, p + table + c * 24 + 4) for c in range(cells)] if table else [])
    except (struct.error, IndexError):
        return out
    return out


def title_sources(info: DiscInfo) -> dict[int, tuple[int, int]]:
    """{title id: (title set, programme chain)} from MakeMKV's "Title #1/4 was added" messages,
    which come in title order: "#1" is set 1 chain 1, "#1/4" is set 1 chain 5."""
    added = [m for m in info.messages if m.code == ADDED_MSG]
    ids = sorted(t.id for t in info.titles)
    out = {}
    for tid, m in zip(ids, added):
        mm = ADDED_RE.search(m.text)
        if mm:
            out[tid] = (int(mm.group(1)), int(mm.group(2) or 0) + 1)
    return out


def full_length(title: Title) -> int:
    """The title's real length: the programme's when MakeMKV cut it short, else MakeMKV's."""
    return int(getattr(title, "attrs", {}).get(FULL_LENGTH) or 0) or title.duration


def cut_short(title: Title) -> bool:
    full = int(getattr(title, "attrs", {}).get(FULL_LENGTH) or 0)
    return bool(full) and full > title.duration


def mark_cut_short(info: DiscInfo, root: Path | None) -> list[Title]:
    """Note the full length on every title MakeMKV keeps only the first cell(s) of (a DVD's
    VIDEO_TS in `root`). Never raises; returns the titles it marked."""
    sources = title_sources(info)
    for tid, (vts, pgc) in sources.items():          # where each title is on the disc, for the review
        info.title(tid).attrs[SOURCE] = f"{vts}/{pgc}"
    video_ts = Path(root) / "VIDEO_TS" if root else None
    if not video_ts or not video_ts.is_dir():
        return []
    cache: dict[int, list[list[int]]] = {}
    marked = []
    for tid, (vts, pgc) in sources.items():
        if vts not in cache:
            try:
                cache[vts] = programmes((video_ts / f"VTS_{vts:02d}_0.IFO").read_bytes())
            except OSError:
                cache[vts] = []
        chains = cache[vts]
        if not 0 < pgc <= len(chains) or len(chains[pgc - 1]) < 2:
            continue
        cells, t = chains[pgc - 1], info.title(tid)
        whole = sum(cells)
        start = [sum(cells[:k]) for k in range(1, len(cells))]
        if whole - t.duration >= MIN_MISSING and any(abs(s - t.duration) <= SLACK for s in start):
            t.attrs[FULL_LENGTH] = str(whole)
            marked.append(t)
            log.warning("Title %d: MakeMKV reads only %s of it, but the disc plays it for %s (programme %d of "
                        "title set %d has %d cells): the rest of it can't be ripped with MakeMKV",
                        tid, _clock(t.duration), _clock(whole), pgc, vts, len(cells))
    return marked


def _clock(s: int) -> str:
    return f"{s // 60}:{s % 60:02d}" if s < 3600 else f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def flag(title: Title) -> str:
    """The job flag for a title MakeMKV cut short; "" for any other."""
    if not cut_short(title):
        return ""
    return (f"only the first {_clock(title.duration)} of this {_clock(full_length(title))} episode: MakeMKV reads "
            f"only the first part of it on the disc; the rest is missing (rip it another way, e.g. from a "
            f"decrypted backup of the disc with HandBrake)")


def title_set(title: Title) -> int | None:
    """The DVD title set a title comes from (dvdifo.mark_cut_short notes it), None when unknown."""
    src = str(getattr(title, "attrs", {}).get(SOURCE) or "")
    return int(src.split("/")[0]) if src[:1].isdigit() else None


def _to_bcd(n: int) -> int:
    return (n // 10) * 16 + n % 10


def join_cells(ifo: bytes, pgc: int) -> bytes | None:
    """A VTS_xx_0.IFO (or .BUP) with programme chain `pgc` (1-based) made one cell, so MakeMKV,
    which reads only a chain's first cell on some discs, reads the whole episode. Only when the
    cells follow each other on the disc in one VOB; None when they don't (or the IFO is odd)."""
    b = bytearray(ifo)
    u32 = lambda o: struct.unpack_from(">I", b, o)[0]     # noqa: E731
    u16 = lambda o: struct.unpack_from(">H", b, o)[0]     # noqa: E731
    try:
        pgcit = u32(0xCC) * 2048
        if not 0 < pgc <= u16(pgcit):
            return None
        p = pgcit + u32(pgcit + 8 + (pgc - 1) * 8 + 4)
        n, cpt, pos = b[p + 3], u16(p + 0xE8), u16(p + 0xEA)
        if n < 2 or not cpt or not pos:
            return None
        cells = [p + cpt + c * 24 for c in range(n)]
        places = [(u16(p + pos + c * 4), b[p + pos + c * 4 + 3]) for c in range(n)]
        if len({v for v, _ in places}) != 1:
            return None                                     # in different VOBs
        if any(u32(cells[c] + 8) != u32(cells[c - 1] + 20) + 1 for c in range(1, n)):
            return None                                     # not one after the other on the disc
        total = sum(_seconds(b, c + 4) for c in cells)
        first, last = cells[0], cells[-1]
        b[first + 16:first + 24] = b[last + 16:last + 24]   # cell 1 ends where the last cell ends
        h, m, s = total // 3600, total // 60 % 60, total % 60
        b[first + 4:first + 7] = bytes([_to_bcd(h), _to_bcd(m), _to_bcd(s)])
        b[p + 2] = 1
        b[p + 3] = 1                                        # one programme of one cell
        vob, cell = places[0]
        cadt = u32(0xE0) * 2048
        for j in range((u32(cadt + 4) + 1 - 8) // 12):    # the cell's address: its end too
            o = cadt + 8 + j * 12
            if u16(o) == vob and b[o + 2] == cell:
                struct.pack_into(">I", b, o + 8, u32(first + 20))
    except (struct.error, IndexError):
        return None
    return bytes(b)


def mend_copy(video_ts: Path, vts: int, pgc: int) -> bool:
    """join_cells on a copy of the disc (its VIDEO_TS folder): the IFO and its backup, the BUP."""
    files = [video_ts / f"VTS_{vts:02d}_0.{ext}" for ext in ("IFO", "BUP")]
    mended = []
    for f in files:
        try:
            new = join_cells(f.read_bytes(), pgc)
        except OSError:
            new = None
        if new is None:
            return False
        mended.append(new)
    for f, new in zip(files, mended):
        f.write_bytes(new)
    return True


def mend_image(image: Path, ifo: bytes, pgc: int) -> bool:
    """join_cells inside a disc image: every copy of this IFO in it (the IFO and its BUP, found by
    their bytes, as the disc has them, on a 2048-byte sector) is replaced by the mended one."""
    new = join_cells(ifo, pgc)
    if new is None or not ifo:
        return False
    head, found, chunk = ifo[:2048], [], 64 * 1024 * 1024
    try:
        with open(image, "rb") as f:
            at = 0
            while True:
                f.seek(at)
                block = f.read(chunk + len(head))
                if len(block) < len(head):
                    break
                i = block.find(head)
                while 0 <= i < chunk:
                    if (at + i) % 2048 == 0:
                        found.append(at + i)
                    i = block.find(head, i + 1)
                at += chunk
            hits = []
            for o in found:
                f.seek(o)
                if f.read(len(ifo)) == ifo:
                    hits.append(o)
        if not hits:
            return False
        with open(image, "r+b") as f:
            for o in hits:
                f.seek(o)
                f.write(new)
    except OSError:
        return False
    log.info("Mended %d copy(ies) of the disc's index in %s", len(hits), image.name)
    return True
