"""Subtitles for the hard of hearing ("[door slams]", "JOHN:") told apart from the ordinary ones of the same
language: a few minutes from the middle of the rip are read (Tesseract), the ordinary one comes first in the finished
file and the other is named. Only when a language has two or more subtitles."""

from __future__ import annotations

import re
import tempfile
import time
from pathlib import Path

from discrip import diskturn, mkvsubs, subcheck, tracknames, vobsub, warnline
from discrip.logsetup import log
from discrip.verify import norm_lang

SAMPLE = 12 * 60             # seconds read, from a third into the film
LINES = 40                   # at most this many lines of a track
LEAST = 3                    # so many sound descriptions make it one for the hard of hearing
SHARE = 0.08                 # ... and this share of its lines
_SOUND = re.compile(r"[\[(][^\W\d][^\])\n]{2,}[\])]|^\s*-?\s*[A-ZÆØÅ][A-ZÆØÅ .'\d]{2,}:", re.M)
_COMMENTARY = re.compile(r"comment|kommentar", re.I)


def sound_lines(texts: list[str]) -> int:
    """How many of the lines describe a sound or say who speaks."""
    return sum(1 for t in texts if _SOUND.search(t or ""))


def for_hard_of_hearing(texts: list[str]) -> bool:
    n = sound_lines(texts)
    return n >= LEAST and n >= SHARE * len(texts)


def _texts(track: Path, lang: str, tess: Path | None) -> list[str]:
    """The words of up to LINES of the track's lines, spread over it."""
    if track.suffix == ".srt":
        lines = [w for _, _, w in warnline._srt_cues(track.read_text(encoding="utf-8-sig", errors="replace"))]
        return lines[::max(1, -(-len(lines) // LINES))]
    if tess is None:
        return []
    if track.suffix == ".sup":
        events = subcheck.parse_sup(track.read_bytes())
        pics = [warnline._black_on_white(e) for e in events[::max(1, -(-len(events) // LINES))]]
    else:
        idx = track.with_suffix(".idx")
        every = vobsub.pictures(idx, track) if idx.exists() else []
        pics = every[::max(1, -(-len(every) // LINES))]
    pics = [p for p in pics if p]
    # one page for all of them; the gap between pictures comes out as an empty line, or as the next line
    text = vobsub.read_text(pics, "dan" if lang in ("dan", "nor", "swe") else "eng", tess, timeout=120)
    return [x for x in text.splitlines() if x.strip()]


_by_disc: dict[tuple, set[int]] = {}       # one look per disc: its episodes have their subtitles in the same order


def _layout(subs: list) -> tuple:
    """What tells one disc title's subtitles from another's: their languages, kinds, names and marks, in order."""
    return tuple((t.get("codec"), *(p.get(k) for k in ("language", "track_name", "forced_track", "flag_commentary",
                                                       "flag_hearing_impaired")))
                 for t in subs for p in (t.get("properties") or {},))


def look(mkvmerge, src: Path, numbers: list[int] | None, wanted: list[str] = (), disc: str = "") -> tuple[list[int], list[int]] | None:
    """(the subtitle numbers in their new order, the ones for the hard of hearing) of a rip, or None when nothing is to
    be changed. `numbers`: the ones that are kept (None: those in `wanted` languages). disc: the disc it is from; what
    was found in one of its episodes goes for the others with the same subtitles. Never raises."""
    src = Path(src)
    if mkvmerge is None or src.suffix.lower() != ".mkv" or not src.is_file():
        return None
    try:
        info = warnline._info(mkvmerge, src)
        subs = [t for t in info.get("tracks") or [] if t.get("type") == "subtitles"]
        lang = [norm_lang((t.get("properties") or {}).get("language")) for t in subs]
        keep = list(numbers) if numbers is not None else \
            [n for n, code in enumerate(lang, 1) if not wanted or code in wanted or code == "und"]
        keep = [n for n in keep if n <= len(subs)]
        groups: dict[str, list[int]] = {}
        for n in keep:
            p = subs[n - 1].get("properties") or {}
            if not p.get("forced_track") and not p.get("flag_commentary") and not _COMMENTARY.search(p.get("track_name") or ""):
                groups.setdefault(lang[n - 1], []).append(n)
        groups = {code: ns for code, ns in groups.items() if len(ns) > 1 and code != "und"}
        if not groups:
            return None
        marked = {n for ns in groups.values() for n in ns if subs[n - 1]["properties"].get("flag_hearing_impaired")
                  or re.search(tracknames.SDH_RE.pattern, subs[n - 1]["properties"].get("track_name") or "", re.I)}
        unknown = [n for ns in groups.values() if not marked & set(ns) for n in ns]
        if unknown:
            seconds = ((info.get("container") or {}).get("properties") or {}).get("duration", 0) / 1e9
            key = (disc, _layout(subs), tuple(unknown))
            if not disc or key not in _by_disc:
                began = time.monotonic()
                with diskturn.first():
                    _by_disc[key] = _read(mkvmerge, src, subs, lang, unknown, seconds)
                log.info("Looked for subtitles for the hard of hearing in %s (%d s)", src.name, time.monotonic() - began)
            marked |= _by_disc[key]
    except Exception as exc:  # noqa: BLE001 - the order on the disc is fine too
        log.info("The subtitles of %s weren't told apart: %s", src.name, exc)
        return None
    order = list(keep)
    found = []
    for code, ns in groups.items():
        those = [n for n in ns if n in marked]
        if not those or len(those) == len(ns):
            continue
        found += those
        places = [i for i, n in enumerate(order) if n in ns]
        for i, n in zip(places, [n for n in ns if n not in marked] + those):
            order[i] = n
    if not found:
        return None
    log.info("%s: subtitle %s is for the hard of hearing; the ordinary one comes first", src.name,
             ", ".join(map(str, found)))
    tracknames.name_hearing(mkvmerge, src, {n: lang[n - 1] for n in found
                                            if not (subs[n - 1]["properties"].get("track_name") or "").strip()})
    return order, found


def _read(mkvmerge, src: Path, subs: list, lang: list[str], numbers: list[int], seconds: float) -> set[int]:
    tess = vobsub.find_tesseract()
    start = int(seconds / 3) if seconds > 3 * SAMPLE else 0

    def clock(s):
        return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"
    ids = {n: subs[n - 1]["id"] for n in numbers}
    with tempfile.TemporaryDirectory(prefix="discrip-hearing-") as tmp:
        work = Path(tmp)
        if tess and all("PGS" in (subs[n - 1].get("codec") or "").upper() for n in numbers):     # only that stretch
            track = {n: subs[n - 1]["properties"].get("number") for n in numbers}
            every = [x for x in track.values() if x]
            got = (mkvsubs.pgs_tracks(src, every, start + SAMPLE) or mkvsubs.pgs_part(src, every, start, start + SAMPLE)
                   if len(every) == len(numbers) else None)
            if got:
                for n in numbers:
                    (work / f"s{n}.sup").write_bytes(got[track[n]])
                return {n for n in numbers if for_hard_of_hearing(_texts(work / f"s{n}.sup", lang[n - 1], tess))}
        warnline.proc.capture(mkvmerge.cmd("-o", work / "clip.mkv", "-D", "-A", "--no-chapters", "-s",
                                           ",".join(str(i) for i in ids.values()), "--split",
                                           f"parts:{clock(start)}-{clock(start + SAMPLE)}", src))
        clips = sorted(work.glob("clip*.mkv"))
        if not clips:
            return set()
        inside = [t for t in warnline._info(mkvmerge, clips[0]).get("tracks") or [] if t.get("type") == "subtitles"]
        order = sorted(numbers)
        if len(inside) != len(order):
            return set()
        files = {}
        for n, t in zip(order, inside):
            ext = warnline.EXTS.get((t.get("codec") or "").upper().replace(" ", ""))
            if ext:
                files[n] = (t["id"], work / f"s{n}{ext}")
        if not files or not warnline._extract(mkvmerge, clips[0], {i: p for i, p in files.values()}):
            return set()
        return {n for n, (_, p) in files.items() if p.exists() and for_hard_of_hearing(_texts(p, lang[n - 1], tess))}
