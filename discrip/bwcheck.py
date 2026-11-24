"""Is a film black and white? Then HandBrake encodes it in grayscale (--grayscale): no bits are spent
on colour that isn't there, and no faint colour noise creeps into the picture.

A few small still frames are taken from the raw rip with VLC and their colour is measured. Only when every frame is practically without colour is the film
black and white; a film with one coloured scene (The Wizard of Oz, Schindler's List) is not.
[handbrake] grayscale_for_bw = false turns it off.
"""

from __future__ import annotations

import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

from discrip import proc
from discrip.logsetup import log

POINTS = (0.2, 0.35, 0.5, 0.65, 0.8)    # where in the film the frames are taken
MAX_COLOUR = 6.0                         # average colourfulness (0-255) of a grey picture with noise
WIDTH = 96


def colourfulness(pixels: list[tuple[int, int, int]]) -> float:
    """Average of (max channel - min channel) over the pixels: 0 for grey, ~40+ for a normal colour film."""
    if not pixels:
        return 0.0
    return sum(max(p) - min(p) for p in pixels) / len(pixels)


def read_png(data: bytes) -> list[tuple[int, int, int]]:
    """The RGB pixels of an 8-bit RGB/RGBA PNG (what VLC's scene filter writes)."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, width, height, kind = 8, b"", 0, 0, 2
    while pos < len(data):
        length, tag = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            width, height, depth, kind = struct.unpack(">IIBB", body[:10])
            if depth != 8 or kind not in (2, 6):
                raise ValueError("only 8-bit RGB(A) PNGs")
        elif tag == b"IDAT":
            idat += body
        pos += 12 + length
    bpp = 3 if kind == 2 else 4
    raw = zlib.decompress(idat)
    stride = width * bpp
    rows, prev, i = [], bytearray(stride), 0
    for _ in range(height):
        ftype, line = raw[i], bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0
            b = prev[x]
            c = prev[x - bpp] if x >= bpp else 0
            if ftype == 1:
                line[x] = (line[x] + a) & 255
            elif ftype == 2:
                line[x] = (line[x] + b) & 255
            elif ftype == 3:
                line[x] = (line[x] + (a + b) // 2) & 255
            elif ftype == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(bytes(line))
        prev = line
    return [(r[x], r[x + 1], r[x + 2]) for r in rows for x in range(0, stride, bpp)]


def _vlc_frame(vlc: str, path: Path, at: float, folder: Path) -> list[tuple[int, int, int]]:
    prefix = f"f{int(at)}"
    cmd = [vlc, "-I", "dummy", "--dummy-quiet", "--no-one-instance", "--no-audio", "--vout=vdummy", "--avcodec-hw=none",
           "--video-filter=scene", "--scene-format=png", "--scene-ratio=1", f"--scene-width={WIDTH}",
           f"--scene-path={folder}", f"--scene-prefix={prefix}", "--scene-replace",
           f"--start-time={at:.1f}", f"--stop-time={at + 0.6:.1f}", str(Path(path).resolve()), "vlc://quit"]
    subprocess.run(cmd, capture_output=True, timeout=60, stdin=subprocess.DEVNULL, **proc.child_flags())
    shots = sorted(folder.glob(f"{prefix}*.png"))
    return read_png(shots[-1].read_bytes()) if shots else []


def is_black_and_white(path: Path, duration: float | None, vlc: str | None = None, grab=None) -> bool | None:
    """True / False, or None when it couldn't be measured (no VLC, unreadable). `grab(at) -> pixels`
    replaces VLC in tests."""
    if not duration or duration < 120:
        return None
    if grab is None and vlc is None:
        from discrip import vlcplay
        vlc = vlcplay.find_vlc()
        if not vlc:
            return None
    values = []
    with tempfile.TemporaryDirectory(prefix="discrip-bw-") as tmp:
        for point in POINTS:
            try:
                pixels = grab(duration * point) if grab else _vlc_frame(vlc, path, duration * point, Path(tmp))
            except (OSError, ValueError, subprocess.SubprocessError, zlib.error) as exc:
                log.debug("colour check at %.0f%%: %s", point * 100, exc)
                continue
            if pixels:
                values.append(colourfulness(pixels))
    if len(values) < 3:
        return None
    bw = max(values) <= MAX_COLOUR
    log.info("%s: colour %s -> %s", Path(path).name, ", ".join(f"{v:.1f}" for v in values),
             "black and white: encoded in grayscale" if bw else "colour")
    return bw
