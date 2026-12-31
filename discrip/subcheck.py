"""Check what is in a file's subtitle tracks: how many lines each has, and sample pictures.

Anime discs often carry several English subtitle tracks: a full translation of the Japanese
audio, "dubtitles" that follow the English dub, closed captions (dialogue + sound descriptions),
and signs & songs only. They look alike from the outside, so this tool extracts the subtitle
tracks (Blu-ray PGS pictures), counts the lines and writes one HTML page with the same moments of
every track side by side, so you can see which track is which.

Usage: discrip subs <file.mkv>   (writes the page and prints where it is)
"""

from __future__ import annotations

import base64
import html
import struct
import tempfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from discrip import proc
from discrip.logsetup import log
from discrip.tools import Tool

PGS_CLOCK = 90000


class SubCheckError(Exception):
    pass


# --------------------------------------------------------------------------- PGS (.sup) reading

@dataclass
class SubEvent:
    """One subtitle shown on screen: when, for how long, and (on request) its picture."""
    start: float
    end: float | None = None
    placed: list = field(default_factory=list, repr=False)    # [(rle, w, h, x, y)]
    palette: dict = field(default_factory=dict, repr=False)
    width: int = 0
    height: int = 0
    rgba: bytes = b""
    spots: list = field(default_factory=list, repr=False)     # where in the .sup it is put on screen (and faded)

    @property
    def duration(self) -> float:
        return (self.end - self.start) if self.end is not None else 0.0

    def render(self) -> "SubEvent":
        """Decode the picture (only done for the few samples: it is slow in pure Python)."""
        if not self.rgba and self.placed:
            self.width, self.height, self.rgba = _render(self.placed, self.palette)
        return self


@dataclass
class TrackReport:
    number: int               # 1-based among the file's subtitle tracks (as DiscRip/HandBrake count)
    track_id: int             # mkvmerge's track id
    language: str
    name: str = ""
    forced: bool = False
    events: list[SubEvent] = field(default_factory=list)
    play_number: int | None = None   # its number in the file being looked at, when `number` is
                                     # the real rip's number (a disc sample); None = the same
    read: bool = False        # its lines were read (a PGS track); a DVD (VobSub) track isn't read here

    @property
    def lines(self) -> int:
        return len(self.events)

    @property
    def on_screen(self) -> float:
        return sum(e.duration for e in self.events)

    @property
    def guess(self) -> str:
        """A first guess from the numbers alone (the pictures settle it)."""
        if self.lines == 0:
            return "empty"
        if self.forced:
            return "forced"
        return ""


def _ycrcb_to_rgba(y: int, cr: int, cb: int, a: int) -> tuple[int, int, int, int]:
    y -= 16
    r = 1.164 * y + 1.793 * (cr - 128)
    g = 1.164 * y - 0.213 * (cb - 128) - 0.533 * (cr - 128)
    b = 1.164 * y + 2.112 * (cb - 128)
    clamp = lambda v: max(0, min(255, int(round(v))))   # noqa: E731
    return clamp(r), clamp(g), clamp(b), a


def decode_rle(data: bytes, width: int, height: int) -> list[int]:
    """PGS run-length data -> palette index per pixel (width*height)."""
    out: list[int] = []
    row: list[int] = []
    i, n = 0, len(data)
    while i < n and len(out) < width * height:
        b = data[i]
        i += 1
        if b:
            row.append(b)
            continue
        if i >= n:
            break
        f = data[i]
        i += 1
        if f == 0:                              # end of line
            out.extend((row + [0] * width)[:width])
            row = []
            continue
        kind = f >> 6
        if kind == 0:
            row.extend([0] * (f & 0x3F))
        elif kind == 1:
            row.extend([0] * (((f & 0x3F) << 8) | data[i]))
            i += 1
        elif kind == 2:
            row.extend([data[i]] * (f & 0x3F))
            i += 1
        else:
            count = ((f & 0x3F) << 8) | data[i]
            row.extend([data[i + 1]] * count)
            i += 2
    if row:
        out.extend((row + [0] * width)[:width])
    out.extend([0] * (width * height - len(out)))
    return out[:width * height]


def parse_sup(data: bytes) -> list[SubEvent]:
    """Subtitle events of a PGS stream. A composition with objects starts an event; the next
    composition (usually an empty one) ends it. Palette-only updates (fades) are not new lines.
    Pictures are decoded later, with SubEvent.render()."""
    events: list[SubEvent] = []
    palettes: dict[int, dict[int, tuple[int, int, int, int]]] = {}
    objects: dict[int, dict] = {}
    pending: dict | None = None              # composition waiting for its END segment
    pos = 0
    while pos + 13 <= len(data):
        if data[pos:pos + 2] != b"PG":
            nxt = data.find(b"PG", pos + 1)   # resync
            if nxt < 0:
                break
            pos = nxt
            continue
        pts = struct.unpack(">I", data[pos + 2:pos + 6])[0] / PGS_CLOCK
        kind, at_segment = data[pos + 10], pos
        size = struct.unpack(">H", data[pos + 11:pos + 13])[0]
        seg = data[pos + 13:pos + 13 + size]
        pos += 13 + size
        if kind == 0x16 and len(seg) >= 11:          # PCS: presentation composition
            count = seg[10]
            comps, at = [], 11
            for _ in range(count):
                if at + 8 > len(seg):
                    break
                obj_id, _win, flags, x, y = struct.unpack(">HBBHH", seg[at:at + 8])
                comps.append((obj_id, x, y))
                at += 16 if flags & 0x40 else 8   # 0x40: cropping rectangle follows
            if seg[8] & 0x80 and comps:             # palette update only (a fade): same line
                pending = None
                if events:
                    events[-1].spots.append(at_segment)
                continue
            if events and events[-1].end is None:
                events[-1].end = pts             # whatever was shown ends here
            pending = {"pts": pts, "palette": seg[9], "comps": comps, "state": seg[7],
                       "at": at_segment}
            if seg[7] & 0x80:                    # epoch start: forget old objects
                objects.clear()
        elif kind == 0x14 and len(seg) >= 2:         # PDS: palette
            pal = palettes.setdefault(seg[0], {})
            for k in range(2, len(seg) - 4, 5):
                pal[seg[k]] = _ycrcb_to_rgba(seg[k + 1], seg[k + 2], seg[k + 3], seg[k + 4])
        elif kind == 0x15 and len(seg) >= 4:         # ODS: object (may span several segments)
            obj_id, seq = struct.unpack(">H", seg[0:2])[0], seg[3]
            if seq & 0x80 and len(seg) >= 11:        # first part: has width/height
                w, h = struct.unpack(">HH", seg[7:11])
                objects[obj_id] = {"w": w, "h": h, "rle": bytearray(seg[11:])}
            elif obj_id in objects:
                objects[obj_id]["rle"] += seg[4:]
        elif kind == 0x80 and pending is not None:   # END: the composition is complete
            placed = [(bytes(objects[o]["rle"]), objects[o]["w"], objects[o]["h"], x, y)
                      for o, x, y in pending["comps"] if o in objects]
            if placed:
                events.append(SubEvent(pending["pts"], placed=placed,
                                       palette=dict(palettes.get(pending["palette"], {})),
                                       spots=[pending["at"]]))
            pending = None
    return events


def _render(placed: list, pal: dict) -> tuple[int, int, bytes]:
    left = min(x for _, _, _, x, _ in placed)
    top = min(y for _, _, _, _, y in placed)
    right = max(x + w for _, w, _, x, _ in placed)
    bottom = max(y + h for _, _, h, _, y in placed)
    width, height = right - left, bottom - top
    canvas = bytearray(width * height * 4)
    for rle, w, h, x, y in placed:
        pixels = decode_rle(rle, w, h)
        for row in range(h):
            base = ((y - top + row) * width + (x - left)) * 4
            for col in range(w):
                r, g, b, a = pal.get(pixels[row * w + col], (0, 0, 0, 0))
                if a:
                    canvas[base + col * 4:base + col * 4 + 4] = bytes((r, g, b, a))
    return width, height, bytes(canvas)


# --------------------------------------------------------------------------- PNG (no extra libraries)

def png_bytes(width: int, height: int, rgba: bytes, background=(40, 40, 40)) -> bytes:
    """RGBA -> PNG, drawn over a dark background so white subtitles are readable."""
    rows = bytearray()
    br, bg, bb = background
    for y in range(height):
        rows.append(0)
        for x in range(width):
            r, g, b, a = rgba[(y * width + x) * 4:(y * width + x) * 4 + 4]
            rows += bytes(((r * a + br * (255 - a)) // 255, (g * a + bg * (255 - a)) // 255,
                           (b * a + bb * (255 - a)) // 255))

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))


# --------------------------------------------------------------------------- the check

def mkvextract_tool(mkvmerge: Tool) -> Tool:
    from discrip.playlist import mkvextract_tool as find
    return find(mkvmerge)


def subtitle_tracks(mkvmerge: Tool, path: Path) -> list[dict]:
    import json
    r = proc.capture(mkvmerge.cmd("-J", path))
    try:
        info = json.loads(r.stdout)
    except ValueError:
        raise SubCheckError(f"mkvmerge can't read {path.name}") from None
    return [t for t in info.get("tracks", []) if t.get("type") == "subtitles"]


def audio_tracks(mkvmerge: Tool | None, path: Path) -> list[tuple[int, str, str]]:
    """[(number 1-based, language, name)] of a file's audio tracks (for "Audio in VLC")."""
    import json
    if mkvmerge is None:
        return []
    try:
        info = json.loads(proc.capture(mkvmerge.cmd("-J", path)).stdout)
    except (OSError, ValueError):
        return []
    tracks = [t for t in info.get("tracks", []) if t.get("type") == "audio"]
    return [(n, t.get("properties", {}).get("language", "und"), t.get("properties", {}).get("track_name", ""))
            for n, t in enumerate(tracks, 1)]


def quick_sups(path: Path, tracks: list[dict], until: float | None = None) -> dict[int, bytes]:
    """{place in `tracks`: its .sup} for the PGS tracks of an .mkv (as mkvmerge lists them), read by the file's index
    in seconds instead of minutes. {} when that can't be done: take them out with mkvextract."""
    from discrip import mkvsubs
    numbers = [(t.get("properties") or {}).get("number") for t in tracks]
    if not numbers or None in numbers or Path(path).suffix.lower() != ".mkv":
        return {}
    got = mkvsubs.pgs_tracks(path, numbers, until)
    return {n: got[number] for n, number in enumerate(numbers)} if got else {}


def check_file(mkvmerge: Tool | None, path: Path) -> list[TrackReport]:
    """Extract every PGS subtitle track of `path` and read it."""
    if mkvmerge is None:
        raise SubCheckError("checking subtitles needs MKVToolNix (mkvmerge + mkvextract)")
    subs = subtitle_tracks(mkvmerge, path)
    if not subs:
        return []
    reports = []
    with tempfile.TemporaryDirectory(prefix="discrip-subs-") as tmp:
        specs, files = [], {}
        for n, t in enumerate(subs, 1):
            if "PGS" not in t.get("codec", "").upper():
                continue
            out = Path(tmp) / f"track{n}.sup"
            specs.append(f"{t['id']}:{out}")
            files[n] = out
        quick = quick_sups(path, [subs[n - 1] for n in files])
        for n, sup in quick.items():
            files[list(files)[n]].write_bytes(sup)
        if specs and not quick:
            log.info("Reading %d subtitle track(s) from %s", len(specs), path.name)
            r = proc.capture(mkvextract_tool(mkvmerge).cmd(path, "tracks", *specs))
            if r.returncode >= 2:
                raise SubCheckError(f"mkvextract couldn't read {path.name}: {(r.stdout or r.stderr).strip()[-200:]}")
        for n, t in enumerate(subs, 1):
            p = t.get("properties", {})
            rep = TrackReport(n, t["id"], p.get("language", "und"), p.get("track_name", ""), bool(p.get("forced_track")))
            rep.read = n in files                  # a PGS track: no file out of it = no lines at all
            if n in files and files[n].exists():
                rep.events = parse_sup(files[n].read_bytes())
            reports.append(rep)
    return reports


def line_counts(mkvmerge: Tool | None, path: Path) -> dict[int, int] | None:
    """{subtitle number (1-based, file order): lines} for the PGS tracks of a file; None if they
    can't be read. Reads the whole file once (a few minutes for a full Blu-ray rip). A DVD (VobSub)
    track isn't in it: it isn't read here, so it would look empty (vobsub_counts counts those)."""
    try:
        return {r.number: r.lines for r in check_file(mkvmerge, path) if r.read}
    except (SubCheckError, OSError) as exc:
        log.warning("Could not count subtitle lines in %s: %s", path.name, exc)
        return None


def vobsub_counts(mkvmerge: Tool | None, path: Path) -> dict[int, int] | None:
    """{subtitle number (1-based, file order): pictures} for the DVD (VobSub) subtitle tracks of a
    file; None if they can't be read. Reads the file once, shared with playlist.subtitle_lines
    (about a minute for a DVD rip)."""
    from discrip.playlist import count_subtitles
    if mkvmerge is None:
        return None
    try:
        log.info("Counting the DVD subtitles of %s", path.name)
        subs = count_subtitles(mkvmerge, path)
    except (OSError, ValueError, KeyError) as exc:
        log.warning("Could not count the DVD subtitles in %s: %s", path.name, exc)
        return None
    if subs is None:
        log.warning("Could not count the DVD subtitles in %s", path.name)
        return None
    return {n: s.lines for n, s in enumerate(subs, 1) if "VOBSUB" in s.codec.upper().replace(" ", "")}


def set_subtitle_languages(mkvmerge: Tool | None, path: Path, languages: dict[int, str]) -> None:
    """Re-tag subtitle tracks of an .mkv in place: {subtitle number (1-based, file order): language},
    e.g. {2: "eng"} when the track tagged Japanese holds English. Only the tag changes."""
    if not languages:
        return
    if mkvmerge is None:
        raise SubCheckError("changing a subtitle's language needs MKVToolNix (mkvpropedit)")
    if Path(path).suffix.lower() != ".mkv":
        raise SubCheckError(f"{Path(path).name}: a subtitle's language can only be changed in an .mkv file "
                            f"(not {Path(path).suffix}); fix it in the waiting rip before it is encoded")
    from discrip.tracknames import mkvtoolnix_tool
    args = []
    for n, lang in sorted(languages.items()):
        args += ["--edit", f"track:s{n}", "--set", f"language={lang}"]
    r = proc.capture(mkvtoolnix_tool(mkvmerge, "mkvpropedit").cmd(path, *args))
    if r.returncode >= 2:
        raise SubCheckError(f"mkvpropedit couldn't change {Path(path).name}: {(r.stdout or r.stderr).strip()[-200:]}")
    log.info("%s: %s", Path(path).name, ", ".join(f"subtitle {n} is now tagged {lang}"
                                                  for n, lang in sorted(languages.items())))


def keep_subtitles(mkvmerge: Tool | None, path: Path, keep: list[int]) -> Path:
    """Rewrite a finished .mkv with only the subtitle tracks `keep` (1-based, file order); video,
    audio and chapters stay, nothing is re-encoded. The new file is checked before it replaces
    the old one."""
    import os
    if mkvmerge is None:
        raise SubCheckError("removing subtitle tracks needs MKVToolNix (mkvmerge)")
    path = Path(path)
    subs = subtitle_tracks(mkvmerge, path)
    ids = [subs[n - 1]["id"] for n in keep if 1 <= n <= len(subs)]
    if len(ids) != len(keep):
        raise SubCheckError(f"{path.name} has {len(subs)} subtitle track(s); can't keep {keep}")
    tmp = path.with_name(f"{path.stem}.subs-tmp{path.suffix}")
    tmp.unlink(missing_ok=True)
    spec = ",".join(str(i) for i in ids) if ids else None
    args = ["-o", tmp] + (["--subtitle-tracks", spec] if spec else ["--no-subtitles"]) + [path]
    log.info("Keeping subtitle track(s) %s of %s", ", ".join(map(str, keep)) or "none", path.name)
    lines: list[str] = []
    rc = proc.stream(mkvmerge.cmd(*args), lines.append, split_cr=True, check=False)
    if rc not in (0, 1) or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise SubCheckError(f"mkvmerge couldn't rewrite {path.name} (exit code {rc}): "
                            + " / ".join([x for x in lines if x.strip()][-2:]))
    left = subtitle_tracks(mkvmerge, tmp)
    if len(left) != len(keep):
        tmp.unlink(missing_ok=True)
        raise SubCheckError(f"the rewritten {path.name} has {len(left)} subtitle track(s), expected {len(keep)}")
    os.replace(tmp, path)
    for side in (Path(str(tmp) + ".tracks.json"),):          # test stubs keep their track list beside the file
        if side.exists():
            os.replace(side, Path(str(path) + ".tracks.json"))
    return path


def sample_moments(reports: list[TrackReport], count: int = 8, skip: float = 0.0) -> list[float]:
    """Moments spread over the file where the busiest track shows a line (after `skip` seconds,
    e.g. past the opening song, when there are lines after it)."""
    busiest = max(reports, key=lambda r: r.lines, default=None)
    if not busiest or not busiest.events:
        return []
    ev = [e for e in busiest.events if e.start >= skip] or busiest.events
    step = max(1, len(ev) // (count + 1))
    return [ev[i].start + 0.05 for i in range(step, len(ev), step)][:count]


def shown_at(report: TrackReport, t: float) -> SubEvent | None:
    for e in report.events:
        if e.start <= t and (e.end is None or t < e.end):
            return e
    return None


def _clock(t: float) -> str:
    s = int(t)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def write_page(path: Path, reports: list[TrackReport], out_dir: Path) -> Path:
    """One HTML page: a table of counts, then the same moments of every track side by side."""
    out_dir.mkdir(parents=True, exist_ok=True)
    moments = sample_moments(reports)

    def img(e: SubEvent | None) -> str:
        if e is None or not e.render().rgba:
            return '<span class="none">(nothing shown)</span>'
        data = base64.b64encode(png_bytes(e.width, e.height, e.rgba)).decode()
        return f'<img src="data:image/png;base64,{data}" alt="subtitle at {_clock(e.start)}">'

    head = "".join(f"<th>Subtitle {r.number}<br><small>{html.escape(r.language)}"
                   f"{' · ' + html.escape(r.name) if r.name else ''}{' · forced' if r.forced else ''}</small></th>"
                   for r in reports)
    counts = "".join(f"<td><b>{r.lines}</b> lines<br><small>{r.on_screen / 60:.1f} min on screen</small></td>"
                     for r in reports)
    rows = "".join(f"<tr><th>{_clock(t)}</th>" + "".join(f"<td>{img(shown_at(r, t))}</td>" for r in reports)
                   + "</tr>" for t in moments)
    page = f"""<!doctype html><html><head><meta charset="utf-8"><title>Subtitle check</title>
<style>body{{font-family:system-ui,sans-serif;background:#1e1e1e;color:#eee;margin:16px}}
table{{border-collapse:collapse}}td,th{{border:1px solid #444;padding:6px;vertical-align:top}}
img{{max-width:420px;height:auto;display:block}}.none{{color:#888}}small{{color:#aaa}}</style></head><body>
<h2>Subtitle tracks in {html.escape(path.name)}</h2>
<p>The numbers are the subtitle track numbers DiscRip uses. A full translation has hundreds of lines,
signs &amp; songs only a few dozen. Compare the rows: the track that matches what is <i>said</i> in the
English dub is the English dialogue one.</p>
<table><tr><th></th>{head}</tr><tr><th>Lines</th>{counts}</tr>{rows}</table></body></html>"""
    page_path = out_dir / "subtitles.html"
    page_path.write_text(page, encoding="utf-8")
    return page_path
