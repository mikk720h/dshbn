"""DVD (VobSub) and Blu-ray (PGS) subtitles read as text: the pictures are decoded here and read by Tesseract.

Subtitle Edit can do this too, but from the command line it may wait for a window nobody sees; this
needs only Tesseract (Subtitle Edit brings one, with Danish and English)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from discrip import proc
from discrip.logsetup import log


@dataclass
class Picture:
    start: float                 # seconds
    width: int
    height: int
    pixels: bytes                # one byte per pixel: 0 = text, 255 = background


# --- .idx ---------------------------------------------------------------------------------------

def parse_idx(text: str) -> tuple[list[tuple[int, int, int]], list[tuple[float, int]]]:
    """(palette [(r, g, b)] * 16, [(seconds, file position in .sub)]) of a VobSub .idx file."""
    palette: list[tuple[int, int, int]] = []
    entries: list[tuple[float, int]] = []
    for line in text.splitlines():
        if line.startswith("palette:"):
            for c in line.split(":", 1)[1].split(","):
                c = c.strip()
                if len(c) == 6:
                    palette.append((int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)))
        m = re.match(r"timestamp:\s*(\d+):(\d+):(\d+):(\d+),\s*filepos:\s*([0-9a-fA-F]+)", line)
        if m:
            h, mi, s, ms = (int(x) for x in m.groups()[:4])
            entries.append((h * 3600 + mi * 60 + s + ms / 1000, int(m.group(5), 16)))
    palette += [(0, 0, 0)] * (16 - len(palette))
    return palette, entries


# --- .sub (MPEG program stream) -------------------------------------------------------------------

def read_spu(sub: bytes, pos: int) -> bytes | None:
    """The whole subtitle packet (SPU) starting in the pack at `pos`, put together from as many
    packs as it spans."""
    data = bytearray()
    want = None
    n = len(sub)
    while pos + 4 <= n:
        if sub[pos:pos + 4] != b"\x00\x00\x01\xba":
            return None
        if sub[pos + 4] & 0xC0 == 0x40:                      # MPEG-2 pack header
            pos += 14 + (sub[pos + 13] & 7)
        else:                                                 # MPEG-1
            pos += 12
        while pos + 6 <= n and sub[pos:pos + 3] == b"\x00\x00\x01" and sub[pos + 3] != 0xBD:
            if sub[pos + 3] == 0xBA:
                break
            pos += 6 + int.from_bytes(sub[pos + 4:pos + 6], "big")    # padding or another stream
        if pos + 9 > n or sub[pos:pos + 4] != b"\x00\x00\x01\xbd":
            pos = sub.find(b"\x00\x00\x01\xba", pos + 1)
            if pos < 0:
                return None
            continue
        length = int.from_bytes(sub[pos + 4:pos + 6], "big")
        end = pos + 6 + length
        hdr = sub[pos + 8]
        payload = sub[pos + 9 + hdr + 1:end]                 # +1: the sub-stream id
        data += payload
        if want is None and len(data) >= 2:
            want = int.from_bytes(data[:2], "big")
        pos = end
        if want is not None and len(data) >= want:
            return bytes(data[:want])
    return None


# --- SPU -------------------------------------------------------------------------------------------

def _decode_field(data: bytes, offset: int, width: int, rows: int) -> list[bytes]:
    """`rows` lines of colour indexes (0..3), run-length decoded from `offset`."""
    out = []
    pos = offset * 2                       # in nibbles
    for _ in range(rows):
        line = bytearray()
        while len(line) < width:
            def nib():
                nonlocal pos
                b = data[pos // 2] if pos // 2 < len(data) else 0
                v = (b >> 4) if pos % 2 == 0 else (b & 15)
                pos += 1
                return v
            v = nib()
            if v < 0x4:
                v = (v << 4) | nib()
                if v < 0x10:
                    v = (v << 4) | nib()
                    if v < 0x40:
                        v = (v << 4) | nib()
            count, colour = v >> 2, v & 3
            if count == 0:
                count = width - len(line)
            line += bytes([colour]) * min(count, width - len(line))
        if pos % 2:
            pos += 1                       # each line starts on a byte
        out.append(bytes(line))
    return out


def decode_spu(spu: bytes, palette: list[tuple[int, int, int]]) -> tuple[int, int, bytes] | None:
    """(width, height, pixels: 0 = text, 255 = not) of one subtitle picture."""
    if len(spu) < 4:
        return None
    ctrl = int.from_bytes(spu[2:4], "big")
    colours, alphas, box, offsets = [0, 1, 2, 3], [0, 15, 15, 15], None, None
    seen = set()
    while ctrl not in seen and ctrl + 4 <= len(spu):
        seen.add(ctrl)
        nxt = int.from_bytes(spu[ctrl + 2:ctrl + 4], "big")
        i = ctrl + 4
        while i < len(spu):
            cmd = spu[i]
            i += 1
            if cmd == 0xFF:
                break
            if cmd in (0x00, 0x01, 0x02):
                continue
            if cmd == 0x03:
                b = spu[i:i + 2]
                colours = [b[1] & 15, b[1] >> 4, b[0] & 15, b[0] >> 4]
                i += 2
            elif cmd == 0x04:
                b = spu[i:i + 2]
                alphas = [b[1] & 15, b[1] >> 4, b[0] & 15, b[0] >> 4]
                i += 2
            elif cmd == 0x05:
                b = spu[i:i + 6]
                x1, x2 = (b[0] << 4) | (b[1] >> 4), ((b[1] & 15) << 8) | b[2]
                y1, y2 = (b[3] << 4) | (b[4] >> 4), ((b[4] & 15) << 8) | b[5]
                box = (x1, x2, y1, y2)
                i += 6
            elif cmd == 0x06:
                b = spu[i:i + 4]
                offsets = (int.from_bytes(b[0:2], "big"), int.from_bytes(b[2:4], "big"))
                i += 4
            else:
                break
        if nxt == ctrl:
            break
        ctrl = nxt
    if box is None or offsets is None:
        return None
    w, h = box[1] - box[0] + 1, box[3] - box[2] + 1
    if w <= 0 or h <= 0 or w > 2000 or h > 2000:
        return None
    top = _decode_field(spu, offsets[0], w, (h + 1) // 2)
    bottom = _decode_field(spu, offsets[1], w, h // 2)
    # the text is the brightest colour that shows; the outline and the background are not
    def lum(k):
        r, g, b = palette[colours[k]]
        return 0.299 * r + 0.587 * g + 0.114 * b
    shown = [k for k in range(4) if alphas[k] > 0]
    if not shown:
        return None
    text = max(shown, key=lum)
    table = bytes(0 if k == text else 255 for k in range(4)) + bytes([255]) * 252
    rows = []
    for y in range(h):
        rows.append((top[y // 2] if y % 2 == 0 else bottom[y // 2]).translate(table))
    # cut down to the text (the picture is often the whole screen) with a little margin
    used = [y for y, r in enumerate(rows) if 0 in r]
    if not used:
        return None
    y1, y2 = max(0, used[0] - 4), min(h, used[-1] + 5)
    x1 = max(0, min(r.find(0) for r in rows[y1:y2] if 0 in r) - 4)
    x2 = min(w, max(r.rfind(0) for r in rows[y1:y2] if 0 in r) + 5)
    return x2 - x1, y2 - y1, b"".join(r[x1:x2] for r in rows[y1:y2])


def pictures(idx: Path, sub: Path) -> list[Picture]:
    palette, entries = parse_idx(idx.read_text(encoding="utf-8", errors="replace"))
    data = sub.read_bytes()
    out = []
    for start, pos in entries:
        spu = read_spu(data, pos)
        pic = decode_spu(spu, palette) if spu else None
        if pic:
            out.append(Picture(start, *pic))
    return out


def spu_seconds(spu: bytes) -> float:
    """How long the picture stays on screen, as the disc says; 0 when it doesn't."""
    ctrl = int.from_bytes(spu[2:4], "big") if len(spu) >= 4 else 0
    seen = set()
    while ctrl and ctrl not in seen and ctrl + 5 <= len(spu):
        seen.add(ctrl)
        if spu[ctrl + 4] == 0x02:                            # "stop showing it"
            return int.from_bytes(spu[ctrl:ctrl + 2], "big") * 1024 / 90000
        ctrl = int.from_bytes(spu[ctrl + 2:ctrl + 4], "big")
    return 0.0


def event_pictures(e) -> list[Picture]:
    """The pictures of one Blu-ray subtitle (subcheck.SubEvent), from the top down: bright letters, not their dark edge."""
    from discrip.subcheck import decode_rle
    out = []
    light = {k: 0.299 * r + 0.587 * g + 0.114 * b for k, (r, g, b, a) in e.palette.items() if a >= 128}
    for rle, w, h, _x, _y in sorted(e.placed, key=lambda p: (p[4], p[3])):
        if not light or not 0 < w <= 4096 or not 0 < h <= 2160:
            continue
        least = max(light.values()) * 0.6
        table = bytes(0 if light.get(k, -1) >= least else 255 for k in range(256))
        pixels = bytes(decode_rle(rle, w, h)).translate(table)
        rows = [pixels[y * w:(y + 1) * w] for y in range(h)]
        used = [y for y, r in enumerate(rows) if 0 in r]
        if not used:
            continue
        rows = rows[used[0]:used[-1] + 1]
        out.append(Picture(e.start, w, len(rows), b"".join(rows)))
    return out


def sup_pictures(data: bytes) -> list[Picture]:
    """The pictures of a Blu-ray subtitle track (.sup)."""
    from discrip.subcheck import parse_sup
    return [p for e in parse_sup(data) for p in event_pictures(e)]


# --- reading them --------------------------------------------------------------------------------

def find_tesseract() -> Path | None:
    """Tesseract: on PATH, installed on its own, or the one Subtitle Edit downloaded."""
    found = shutil.which("tesseract")
    if found:
        return Path(found)
    for d in (Path(os.environ.get("APPDATA", "")) / "Subtitle Edit",
              Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Subtitle Edit",
              Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Tesseract-OCR"):
        for exe in sorted(d.glob("Tesseract*/tesseract.exe"), reverse=True) + [d / "tesseract.exe"]:
            if exe.is_file():
                return exe
    return None


def _languages(tess: Path) -> set[str]:
    data = tess.parent / "tessdata"
    return {p.stem for p in data.glob("*.traineddata")} if data.is_dir() else set()


def _page(pics: list[Picture], scale: int = 2, gap: int = 24) -> bytes:
    """The pictures stacked into one tall greyscale page (PGM), black text on white, enlarged."""
    width = max(p.width for p in pics) * scale + 40
    rows: list[bytes] = []
    blank = b"\xff" * width
    rows += [blank] * gap
    for p in pics:
        for y in range(p.height):
            line = p.pixels[y * p.width:(y + 1) * p.width]
            big = bytes(c for c in line for _ in range(scale))
            row = b"\xff" * 20 + big + b"\xff" * (width - 20 - len(big))
            rows += [row] * scale
        rows += [blank] * gap
    return f"P5 {width} {len(rows)} 255\n".encode() + b"".join(rows)


def read_text(pics: list[Picture], lang: str = "dan", tess: Path | None = None, per_page: int = 40,
              timeout: int = 300) -> str:
    """All the subtitles' words, in order. '' when Tesseract isn't there."""
    tess = tess or find_tesseract()
    if tess is None or not pics:
        return ""
    langs = _languages(tess)
    use = lang if lang in langs or not langs else ("eng" if "eng" in langs else next(iter(langs)))
    texts = []
    scale = 1 if sorted(p.height for p in pics)[len(pics) // 2] >= 38 else 2     # Blu-ray letters are big enough
    with tempfile.TemporaryDirectory(prefix="discrip-ocr-") as tmp:
        for n in range(0, len(pics), per_page):
            page = Path(tmp) / f"p{n}.pgm"
            page.write_bytes(_page(pics[n:n + per_page], scale))
            cmd = [str(tess), str(page), "stdout", "-l", use, "--psm", "6"]
            if (tess.parent / "tessdata").is_dir():
                cmd[1:1] = ["--tessdata-dir", str(tess.parent / "tessdata")]
            try:
                r = proc.capture(cmd, timeout=timeout)
            except subprocess.TimeoutExpired:
                log.warning("Tesseract took more than %d s on a page of subtitles: skipped", timeout)
                continue
            texts.append(r.stdout or "")
    return "\n".join(texts)


AT_ONCE = 4                    # Tesseracts reading at the same time (each on one core: it is quicker that way)
PER_RUN = 25                   # subtitles each of them reads before the next starts


_B_AS_H = re.compile(r"\b([Hh])(?=(?:efore|etween|ecause|ehind|etter|een|eing|elieve|eautiful|ecome|egin|oth|ig|rother|usiness)\b)")


def _tidy(text: str, lang: str = "eng") -> str:
    """One subtitle's words as Tesseract gave them, with the letters it often takes for others put right."""
    text = re.sub(r"\bl(?=\b(?!'[a-zæøå]{3}))", "I", text.replace("|", "I"))
    if lang == "eng":
        text = re.sub(r"(?m)^(\W*?\.{2,3} ?)50\b(?! (?:percent|dollars|cents|years|miles|bucks|of)\b)", r"\1so", text)
        text = _B_AS_H.sub(lambda m: "B" if m[1] == "H" else "b", text)
        text = re.sub(r"\b(It|it|That|that)(isn't|wasn't|was|is)\b", r"\1 \2", text)
        text = re.sub(r"(?m)^=(?=\s*\w)", "-", re.sub(r"’'|'’", "'", text))
        text = re.sub(r"\bWW(?=[a-z])", "W", re.sub(r"\blll(?=[a-z])", "Ill", text)).replace("Wiil", "Will")
        text = re.sub(r"\blam\b", "I am", re.sub(r"\bl(?=[fnts]\b)", "I", text))
    return "\n".join(" ".join(x.split()) for x in text.splitlines() if x.strip())


def read_lines(groups: list[list[Picture]], lang: str = "eng", tess: Path | None = None, progress=None) -> list[str]:
    """The words of each subtitle by itself ("" when nothing could be read), so that each keeps its own time.
    groups: the pictures of each subtitle. progress(how many are read)."""
    import threading
    from concurrent.futures.thread import ThreadPoolExecutor
    tess = tess or find_tesseract()
    out = [""] * len(groups)
    if tess is None or not groups:
        return out
    langs = _languages(tess)
    use = lang if lang in langs or not langs else "eng"
    heights = sorted(p.height for g in groups for p in g)
    scale = 1 if heights and heights[len(heights) // 2] >= 38 else 2
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    read, lock = [0], threading.Lock()
    with tempfile.TemporaryDirectory(prefix="discrip-ocr-") as tmp:
        def run(first: int) -> None:
            numbers = [n for n in range(first, min(first + PER_RUN, len(groups))) if groups[n]]
            if numbers:
                files = []
                for n in numbers:
                    files.append(Path(tmp) / f"s{n}.pgm")
                    files[-1].write_bytes(_page(groups[n], scale))
                listed = Path(tmp) / f"list{first}.txt"
                listed.write_text("\n".join(map(str, files)), encoding="utf-8")
                cmd = [str(tess), str(listed), "stdout", "-l", use, "--psm", "6"]
                if (tess.parent / "tessdata").is_dir():
                    cmd[1:1] = ["--tessdata-dir", str(tess.parent / "tessdata")]
                try:
                    pages = (proc.capture(cmd, timeout=300, env=env).stdout or "").split("\f")
                except subprocess.TimeoutExpired:
                    log.warning("Tesseract took more than 300 s on %d subtitles: skipped", len(files))
                    pages = []
                if len(pages) in (len(files), len(files) + 1):       # one page each, in order
                    for n, text in zip(numbers, pages):
                        out[n] = _tidy(text, lang)
            with lock:
                read[0] += min(PER_RUN, len(groups) - first)
                if progress:
                    progress(read[0])
        with ThreadPoolExecutor(AT_ONCE) as pool:
            list(pool.map(run, range(0, len(groups), PER_RUN)))
    return out


def track_lines(track: Path, lang: str = "eng", tess: Path | None = None, progress=None) -> list[tuple[float, float, str]]:
    """[(start, end, words)] of a picture subtitle track on disk (.sup, or .sub with its .idx), read with Tesseract."""
    times: list[tuple[float, float]] = []
    groups: list[list[Picture]] = []
    if track.suffix.lower() == ".sup":
        from discrip.subcheck import parse_sup
        for e in parse_sup(track.read_bytes()):
            times.append((e.start, e.end or 0.0))
            groups.append(event_pictures(e))
    else:
        palette, entries = parse_idx(track.with_suffix(".idx").read_text(encoding="utf-8", errors="replace"))
        data = track.read_bytes()
        for start, pos in entries:
            spu = read_spu(data, pos)
            pic = decode_spu(spu, palette) if spu else None
            if pic:
                stays = spu_seconds(spu)
                times.append((start, start + stays if stays else 0.0))
                groups.append([Picture(start, *pic)])
    every = [a for a, _ in times[1:]] + [float("inf")]
    count = (lambda n: progress(n, len(groups))) if progress else None
    return [(a, min(b if b > a else a + 4.0, max(after, a + 0.1)), words)
            for (a, b), after, words in zip(times, every, read_lines(groups, lang, tess, count)) if words]


def extract_sup(mkvmerge, src: Path, track: dict, work: Path) -> bytes:
    """A Blu-ray subtitle track of an .mkv, as mkvmerge lists it (b"" when it can't be taken out)."""
    from discrip import mkvsubs
    number = track.get("properties", {}).get("number")
    quick = mkvsubs.pgs_track(src, number) if number else None
    if quick:
        return quick
    from discrip.tracknames import mkvtoolnix_tool
    out = work / "track.sup"
    r = proc.capture(mkvtoolnix_tool(mkvmerge, "mkvextract").cmd(src, "tracks", f"{track['id']}:{out}"))
    return out.read_bytes() if r.returncode < 2 and out.exists() else b""


def extract(mkvmerge, src: Path, track_id: int, work: Path) -> tuple[Path, Path] | None:
    """(.idx, .sub) of a VobSub track of `src` (an .mkv or .mp4), written in `work`."""
    from discrip.tracknames import mkvtoolnix_tool
    mkv = src
    if src.suffix.lower() != ".mkv":                      # mkvextract reads Matroska only
        mkv = work / "subs.mkv"
        r = proc.capture(mkvmerge.cmd("-q", "-o", mkv, "-D", "-A", "--no-chapters", "-s", str(track_id), src))
        if r.returncode >= 2 or not mkv.exists():
            return None
        info = __import__("json").loads(proc.capture(mkvmerge.cmd("-J", mkv)).stdout or "{}")
        ids = [t["id"] for t in info.get("tracks") or [] if t.get("type") == "subtitles"]
        if not ids:
            return None
        track_id = ids[0]
    out = work / "track.sub"
    r = proc.capture(mkvtoolnix_tool(mkvmerge, "mkvextract").cmd(mkv, "tracks", f"{track_id}:{out}"))
    idx = out.with_suffix(".idx")
    if r.returncode >= 2 or not out.exists() or not idx.exists():
        return None
    return idx, out
