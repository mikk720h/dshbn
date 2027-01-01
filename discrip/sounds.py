"""A short sound when a disc is done (time to put in the next one) or a rip failed."""

from __future__ import annotations

import math
import os
import struct
import sys
from array import array
from pathlib import Path

from discrip.config import Config
from discrip.logsetup import log


WINDOWS_SOUND = "windows"        # done_sound = "windows": Windows' own sound instead of DiscRip's
LOUDEST = 0.4                    # done_volume = 100: the loudest moment at -8 dB, like loud music


def default_sound() -> Path:
    """The done sound that comes with DiscRip (bundled inside a PyInstaller build, too)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "discrip" / "media" / "done.wav"


def done_sound(cfg: Config) -> Path | None:
    """The .wav to play when a disc is done: your own, else DiscRip's. None = Windows' own sound."""
    own = cfg.behavior.done_sound.strip()
    if own.lower() == WINDOWS_SOUND:
        return None
    return next((p for p in (Path(own) if own else None, default_sound()) if p and p.is_file()), None)


def samples16(path: Path) -> tuple[int, int, array]:
    """(channels, samples a second, the samples in 16 bits) of a .wav, also the 24-bit and float ones sound
    programs save. ValueError when it can't be read."""
    data = path.read_bytes()
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("not a .wav file")
    fmt, sound, at = None, None, 12
    while at + 8 <= len(data) and sound is None:
        size = struct.unpack_from("<I", data, at + 4)[0]
        if data[at:at + 4] == b"fmt ":
            fmt = data[at + 8:at + 8 + size]
        elif data[at:at + 4] == b"data":
            sound = data[at + 8:at + 8 + size]
        at += 8 + size + size % 2
    if fmt is None or len(fmt) < 16 or not sound:
        raise ValueError("no sound in it")
    kind, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", fmt)
    if kind == 0xFFFE and len(fmt) >= 26:               # "extensible": the real kind comes later
        kind = struct.unpack_from("<H", fmt, 24)[0]
    width = bits // 8
    if not channels or not rate or (kind, width) not in ((1, 1), (1, 2), (1, 3), (1, 4), (3, 4)):
        raise ValueError(f"a kind of .wav DiscRip doesn't know ({kind}, {bits} bits)")
    sound = sound[:len(sound) // (width * channels) * (width * channels)]
    if kind == 3:
        floats = array("f", sound)
        if sys.byteorder == "big":
            floats.byteswap()
        return channels, rate, array("h", (int(max(-1.0, min(1.0, x)) * 32767) if x == x else 0 for x in floats))
    if width == 1:                                      # 8 bits are counted from 0 to 255
        return channels, rate, array("h", ((b - 128) << 8 for b in sound))
    if width > 2:                                       # only the two highest bytes of each sample
        high = bytearray(len(sound) // width * 2)
        high[0::2], high[1::2] = sound[width - 2::width], sound[width - 1::width]
        sound = bytes(high)
    out = array("h", sound)
    if sys.byteorder == "big":
        out.byteswap()
    return channels, rate, out


def loudness(samples: array, per_second: int) -> float:
    """How loud the loudest 0.4 s is, 0..1 (the ear goes by that, not by the highest single peak)."""
    step = max(per_second * 2 // 5, 1)
    best = 0.0
    for at in range(0, len(samples), step):
        part = samples[at:at + step:5]                  # every 5th is plenty
        best = max(best, sum(x * x for x in part) / max(len(part), step // 5))
    return math.sqrt(best) / 32768


def at_volume(samples: array, per_second: int, volume: int) -> array:
    """The sound made as loud as `volume` (1-100) says, however quiet or loud the file is: 100 is as loud as
    loud music, and half as much sounds half as loud. Peaks are rounded off, so it doesn't crackle."""
    now = loudness(samples, per_second)
    if not now:
        return samples
    gain = LOUDEST * (volume / 100) ** (10 / 6.02) / now     # 10 dB less is heard as half as loud
    knee = 0.6

    def one(x: int) -> int:
        y = abs(x) / 32768 * gain
        if y > knee:
            y = knee + (1 - knee) * math.tanh((y - knee) / (1 - knee))
        return int(math.copysign(min(y * 32768, 32767), x))
    table = [one(x) for x in range(-32768, 32768)]
    return array("h", (table[x + 32768] for x in samples))


def louder_file(wav: Path, volume: int, folder: Path) -> Path:
    """A copy of the sound at the volume you chose, in DiscRip's data folder. The sound's own file is never
    changed; it is played as it is when a copy can't be made."""
    import wave
    try:
        channels, rate, samples = samples16(wav)
        samples = at_volume(samples, rate * channels, volume)
        if sys.byteorder == "big":
            samples.byteswap()
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / "done-sound.wav"
        part = out.with_suffix(f".{os.getpid()}.tmp")
        with wave.open(str(part), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(samples.tobytes())
        part.replace(out)
        return out
    except (OSError, ValueError, wave.Error) as exc:
        log.warning("The volume of %s couldn't be changed (%s); it is played as it is", wav.name, exc)
        return wav


def play_done(cfg: Config) -> None:
    """Play the done sound now, at [behavior] done_volume (also Settings' Play button). May raise."""
    import winsound
    wav = done_sound(cfg)
    if wav is None:
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
    elif cfg.behavior.done_volume > 0:
        winsound.PlaySound(None, 0)                     # one that still plays stops: its file is written anew
        wav = louder_file(wav, cfg.behavior.done_volume, cfg.state_dir)
        winsound.PlaySound(str(wav), winsound.SND_FILENAME | winsound.SND_ASYNC)


def quiet_now(cfg: Config, now: str | None = None) -> bool:
    """Between [behavior] quiet_from and quiet_to ("22:00" and "8:00", also over midnight)."""
    import re
    import time

    def minutes(text: str) -> int | None:
        m = re.fullmatch(r"\s*(\d{1,2})(?:[:.](\d{2}))?\s*", text or "")
        return (int(m[1]) % 24) * 60 + int(m[2] or 0) if m else None
    start, end = minutes(cfg.behavior.quiet_from), minutes(cfg.behavior.quiet_to)
    if start is None or end is None or start == end:
        return False
    at = minutes(now or time.strftime("%H:%M"))
    return start <= at < end if start < end else at >= start or at < end


def disc_done(cfg: Config, ok: bool = True) -> None:
    """Windows: the done sound, or the system 'hand' sound when it failed. Elsewhere: the
    terminal bell. Never raises; silent when [behavior] sound_when_done = false."""
    if not cfg.behavior.sound_when_done or quiet_now(cfg):
        return
    try:
        if sys.platform == "win32":
            import winsound
            if ok:
                play_done(cfg)
            else:
                winsound.MessageBeep(winsound.MB_ICONHAND)
        else:
            sys.stdout.write("\a")
            sys.stdout.flush()
    except Exception as exc:  # noqa: BLE001 - a missing sound must never stop a rip
        log.debug("couldn't play the done sound: %s", exc)
