"""Take a disc's warning line out of the subtitles: "This film contains violence and strong language".

Some discs show that line at the start of a subtitle track, over the film's first pictures. After an
encode, the first lines of every subtitle track are read (Blu-ray and DVD subtitles are pictures:
Tesseract reads them, the one Subtitle Edit brings). A track that begins with such a line gets it
removed; the rest of the track, the picture and the sound are copied as they are, nothing is
re-encoded. A track that can't be read, or that holds nothing but the warning, is left alone.

[languages] drop_warning_line = false turns it off.
"""

from __future__ import annotations

import json
import os
import re
import struct
import tempfile
from pathlib import Path

from discrip import proc, subcheck, vobsub
from discrip.logsetup import log
from discrip.tools import Tool

OPENING = 180            # seconds: a warning later than this is somebody talking
FIRST_LINES = 3          # ... and it is one of the track's first lines
EXTS = {"HDMVPGS": ".sup", "PGS": ".sup", "VOBSUB": ".sub", "SUBRIP": ".srt", "SUBRIP/SRT": ".srt"}


def _plain(text: str) -> str:
    """Letters only, with those OCR mixes up (l, 1, | and i; 0 and o) written the same."""
    return re.sub(r"[^a-zæøåäö]", "", text.lower().translate(str.maketrans("l1|0", "iiio")))


# "This film contains" in English, Danish, Norwegian and Swedish ...
_OPENER = re.compile(r"((this|the following)(film|movie|motion picture|programme|program|presentation|feature|disc|dvd|"
                     r"series|episode)(contains|includes|may contain|may include)"
                     r"|(denne|følgende)(film|serie|udsendelse|episode)(kan)?(indeholde)"
                     r"|(filmen|dette program|dette afsnit)(kan)?(indeholde)"
                     r"|(denne filmen|filmen|denne serien|dette programmet)(kan)?(inneholde)"
                     r"|(denna film|filmen|detta program|denna serie|detta avsnitt)(kan)?(innehålle|innehålla))"
                     .replace(" ", "").replace("l", "i"))
# ... and what such a line warns about
_ABOUT = re.compile(r"(violen|language|sex|nud|drug|tobacco|smok|flash|strob|seizure|epilep|photosens|disturb|graphic|"
                    r"gore|blood|mature|adult|explicit|offensive|scenes|depict|images|content|themes|suicid|abuse|"
                    r"discrimin|stereotyp|outdated|vold|våld|sprog|språk|nøgen|naken|narko|tobak|rygning|røyk|rökning|"
                    r"blink|anfald|anfall|scener|billeder|bilder|indhold|innhold|innehåll|seksu|blod|stødende|støtende|"
                    r"stötande|krænkende|selvmord|självmord)".replace("l", "i"))


def is_warning(text: str) -> bool:
    """'THIS FILM CONTAINS SCENES OF VIOLENCE' (also misread a little); not 'This film contains my father'."""
    s = _plain(text)
    m = _OPENER.search(s)
    return bool(m) and m.start() <= 25 and bool(_ABOUT.search(s, m.end()))


def warning_lines(texts: list[str]) -> set[int]:
    """Which of a track's first lines are the warning (it may go on over two lines)."""
    for i, text in enumerate(texts):
        if is_warning(text):
            return {i}
        if _OPENER.search(_plain(text)) and i + 1 < len(texts) and is_warning(text + " " + texts[i + 1]):
            return {i, i + 1}
    return set()


# --------------------------------------------------------------------------- the three kinds of track

def _srt_cues(text: str) -> list[tuple[int, int, str]]:
    """(first line, line after the last, words) of each subtitle in an .srt file's lines."""
    lines, out, start = text.splitlines(), [], None
    for n, line in enumerate([*lines, ""]):
        if line.strip():
            start = n if start is None else start
        elif start is not None:
            words = [re.sub(r"<[^>]+>|\{[^}]*\}", "", x) for x in lines[start:n]
                     if "-->" not in x and not x.strip().isdigit()]
            if any("-->" in x for x in lines[start:n]):
                out.append((start, n, " ".join(words)))
            start = None
    return out


def _black_on_white(event: subcheck.SubEvent) -> vobsub.Picture | None:
    """A Blu-ray subtitle's picture as Tesseract likes it: its bright, solid parts black, the rest white."""
    event.render()
    px = event.rgba
    if not px:
        return None
    out = bytes(0 if px[i + 3] > 128 and 299 * px[i] + 587 * px[i + 1] + 114 * px[i + 2] > 128000 else 255
                for i in range(0, len(px), 4))
    return vobsub.Picture(event.start, event.width, event.height, out)


def first_lines(track: Path, lang: str, tess: Path | None) -> list[str]:
    """The words of the track's first lines, in order ("" for one that can't be read)."""
    if track.suffix == ".srt":
        return [words for _, _, words in _srt_cues(track.read_text(encoding="utf-8-sig", errors="replace"))[:FIRST_LINES]]
    if tess is None:
        return []
    if track.suffix == ".sup":
        pics = [_black_on_white(e) for e in subcheck.parse_sup(track.read_bytes())[:FIRST_LINES]]
    else:
        palette, entries = vobsub.parse_idx(track.with_suffix(".idx").read_text(encoding="utf-8", errors="replace"))
        data, pics = track.read_bytes(), []
        for start, pos in entries[:FIRST_LINES]:
            spu = vobsub.read_spu(data, pos)
            pic = vobsub.decode_spu(spu, palette) if spu else None
            pics.append(vobsub.Picture(start, *pic) if pic else None)
    read = "dan" if lang in ("dan", "nor", "nob", "swe") else "eng"
    return [vobsub.read_text([p], read, tess, timeout=60) if p else "" for p in pics]


def without_lines(track: Path, drop: set[int]) -> Path | None:
    """The track's file with those lines (0 = the first) taken out, changed in place. Returns the file to
    put in the film; None when nothing would be left of the track."""
    if track.suffix == ".srt":
        text = track.read_text(encoding="utf-8-sig", errors="replace")
        lines, cues = text.splitlines(), _srt_cues(text)
        keep = ["\n".join(lines[a:b]) for n, (a, b, _) in enumerate(cues) if n not in drop]
        track.write_text("\n\n".join(keep) + "\n", encoding="utf-8")
        return track if keep else None
    if track.suffix == ".sup":
        data = bytearray(track.read_bytes())
        events = subcheck.parse_sup(bytes(data))
        spots = sorted((at for n in drop if n < len(events) for at in events[n].spots), reverse=True)
        for at in spots:                  # shown with nothing in it: later lines may still use its pictures
            size = struct.unpack(">H", data[at + 11:at + 13])[0]
            data[at + 11:at + 13 + size] = struct.pack(">H", 11) + data[at + 13:at + 23] + b"\0"
        track.write_bytes(bytes(data))
        return track if len(events) > len(drop) else None
    idx, n, kept = track.with_suffix(".idx"), -1, []
    for line in idx.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("timestamp:"):
            n += 1
            if n in drop:
                continue
        kept.append(line)
    idx.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return idx if n + 1 > len(drop) else None


# --------------------------------------------------------------------------- the file

def _extract(mkvmerge: Tool, src: Path, specs: dict[int, Path]) -> bool:
    r = proc.capture(subcheck.mkvextract_tool(mkvmerge).cmd(src, "tracks", *[f"{t}:{p}" for t, p in specs.items()]))
    return r.returncode < 2


def _info(mkvmerge: Tool, path: Path) -> dict:
    return json.loads(proc.capture(mkvmerge.cmd("-J", path)).stdout or "{}")


def _find(mkvmerge: Tool, path: Path, subs: list[tuple[int, str, str]], tess: Path | None, work: Path,
          tracks: list[dict] = ()) -> dict[int, set[int]]:
    """{track id: its warning lines}. Only the file's first minutes are read; of Blu-ray subtitles (`tracks`: as
    mkvmerge lists them) nothing but those first lines."""
    if all(ext == ".sup" for _, _, ext in subs):
        listed = {t["id"]: t for t in tracks}
        quick = subcheck.quick_sups(path, [listed[tid] for tid, _, _ in subs if tid in listed], OPENING)
        if len(quick) == len(subs):
            files = {}
            for n, (tid, _, _) in enumerate(subs):
                files[tid] = work / f"first{tid}.sup"
                files[tid].write_bytes(quick[n])
            return _warned(subs, files, tess)
    clip = work / "opening.mkv"
    proc.capture(mkvmerge.cmd("-o", clip, "-D", "-A", "--no-chapters", "--split",
                              f"parts:00:00:00-00:{OPENING // 60:02d}:{OPENING % 60:02d}", path))
    clips = sorted(work.glob("opening*.mkv"))
    if not clips:                                             # no subtitles that early
        return {}
    every = [t["id"] for t in _info(mkvmerge, clips[0]).get("tracks") or [] if t.get("type") == "subtitles"]
    order = {tid: n for n, (tid, _, _) in enumerate(subs)}
    files = {tid: work / f"first{tid}{ext}" for tid, _, ext in subs if ext and order[tid] < len(every)}
    if len(every) != len(subs) or not files or not _extract(mkvmerge, clips[0], {every[order[t]]: p for t, p in files.items()}):
        return {}
    return _warned(subs, files, tess)


def _warned(subs: list[tuple[int, str, str]], files: dict[int, Path], tess: Path | None) -> dict[int, set[int]]:
    found = {}
    for tid, lang, _ in subs:
        if tid in files and files[tid].exists():
            lines = warning_lines(first_lines(files[tid], lang, tess))
            if lines:
                found[tid] = lines
    return found


_FLAGS = (("default_track", "--default-track-flag"), ("forced_track", "--forced-display-flag"),
          ("enabled_track", "--track-enabled-flag"), ("flag_hearing_impaired", "--hearing-impaired-flag"),
          ("flag_commentary", "--commentary-flag"), ("flag_original", "--original-flag"))


def drop_warnings(mkvmerge: Tool | None, path: Path) -> int:
    """Take the warning line out of every subtitle track of an .mkv that starts with one. Returns how many
    tracks were changed. Never raises: when something doesn't work out the file stays as it was."""
    path = Path(path)
    if mkvmerge is None or path.suffix.lower() != ".mkv":
        return 0
    tmp = path.with_name(f"{path.stem}.warning-tmp{path.suffix}")
    try:
        with tempfile.TemporaryDirectory(prefix="discrip-warning-") as work:
            return _drop(mkvmerge, path, tmp, Path(work))
    except Exception as exc:  # noqa: BLE001 - the film is fine with its warning line
        log.warning("Couldn't look for a warning line in the subtitles of %s: %s", path.name, exc)
        return 0
    finally:
        tmp.unlink(missing_ok=True)


def _drop(mkvmerge: Tool, path: Path, tmp: Path, work: Path) -> int:
    info = _info(mkvmerge, path)
    tracks = info.get("tracks") or []
    props = {t["id"]: t.get("properties") or {} for t in tracks}
    tess = vobsub.find_tesseract()
    subs = []
    for t in tracks:
        if t.get("type") == "subtitles":
            ext = EXTS.get((t.get("codec") or "").upper().replace(" ", ""), "")
            subs.append((t["id"], props[t["id"]].get("language") or "und", ext if ext == ".srt" or tess else ""))
    if not any(ext for _, _, ext in subs):
        return 0
    found = _find(mkvmerge, path, subs, tess, work, tracks)
    if not found:
        return 0
    ext_of = {tid: ext for tid, _, ext in subs}
    files = {tid: work / f"whole{tid}{ext_of[tid]}" for tid in found}
    if not _extract(mkvmerge, path, files):
        raise OSError("mkvextract couldn't take the subtitles out")
    new = {tid: out for tid, f in files.items() if (out := without_lines(f, found[tid])) is not None}
    if not new:                                                # a track of nothing but the warning stays
        return 0
    args = ["-o", tmp, "--subtitle-tracks", "!" + ",".join(map(str, new)), path]
    places = {}
    for n, (tid, f) in enumerate(new.items(), 1):
        p = props[tid]
        places[tid] = f"{n}:0"
        args += ["--language", f"0:{p.get('language_ietf') or p.get('language') or 'und'}"]
        args += ["--track-name", f"0:{p.get('track_name') or ''}"]
        for name, option in _FLAGS:
            if name in p:
                args += [option, f"0:{'yes' if p[name] else 'no'}"]
        args += (["--sub-charset", "0:UTF-8"] if f.suffix == ".srt" else []) + [f]
    args += ["--track-order", ",".join(places.get(t["id"], f"0:{t['id']}") for t in tracks)]
    r = proc.capture(mkvmerge.cmd(*args))
    made = _info(mkvmerge, tmp) if r.returncode < 2 and tmp.is_file() else {}
    kinds = [(t.get("type"), t.get("codec")) for t in made.get("tracks") or []]
    length = [((i.get("container") or {}).get("properties") or {}).get("duration") or 0 for i in (info, made)]
    # subtitles alone don't make a film's length, and a last one with no end makes it nonsense
    sane = any(t.get("type") != "subtitles" for t in tracks) and max(length) < 24 * 3600e9
    small = path.stat().st_size * 0.97 - sum(f.stat().st_size for f in files.values()) - 65536
    if kinds != [(t.get("type"), t.get("codec")) for t in tracks] or tmp.stat().st_size < small \
            or (sane and abs(length[0] - length[1]) > 2e9):
        raise OSError("the new file didn't come out right, so the old one is kept: "
                      + (r.stdout or r.stderr or "").strip()[-200:])
    os.replace(tmp, path)
    log.info("%s: took the warning line (\"This film contains…\") out of %d subtitle track%s", path.name, len(new),
             "" if len(new) == 1 else "s")
    return len(new)
