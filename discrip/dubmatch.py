"""Which of two same-language subtitle tracks goes with that language's audio?

A disc with a Danish dub often has two Danish subtitles: one written for the dub (it follows what
the Danish voices say, when they say it) and one translated from the original. The one made for the
dub shows its lines while the dub's voices speak. So: decode ten minutes of the dub's audio (with
VLC) into a loudness curve, and score each subtitle by how much louder the audio is while its lines
are on screen than while they are not. The track with the clearly higher score follows the dub.
"""

from __future__ import annotations

import math
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Callable

from discrip import subcheck, vlcplay
from discrip.logsetup import log

STEP = 0.25               # seconds per loudness step
SAMPLE_START = 300.0      # skip the opening song
SAMPLE_SECONDS = 600.0
MARGIN = 0.05             # a score this much higher is a clear winner; else count lines instead
RATE = 8000


def loudness(samples: list[int], rate: int = RATE, step: float = STEP) -> list[float]:
    """Log loudness per step of mono 16-bit samples."""
    n = max(1, int(rate * step))
    out = []
    for i in range(0, len(samples) - n + 1, n):
        chunk = samples[i:i + n]
        rms = math.sqrt(sum(x * x for x in chunk) / n)
        out.append(math.log10(rms + 1.0))
    return out


def score(events: list, curve: list[float], start: float, step: float = STEP) -> float:
    """How much louder the audio is while this track's lines are on screen (z-score units)."""
    if not curve:
        return 0.0
    on = [False] * len(curve)
    for e in events:
        if e.end is None:
            continue
        a, b = int((e.start - start) / step), int(math.ceil((e.end - start) / step))
        for i in range(max(a, 0), min(b, len(curve))):
            on[i] = True
    inside = [v for v, o in zip(curve, on) if o]
    outside = [v for v, o in zip(curve, on) if not o]
    if len(inside) < 8 or len(outside) < 8:
        return 0.0
    mean = sum(curve) / len(curve)
    sd = math.sqrt(sum((v - mean) ** 2 for v in curve) / len(curve)) or 1.0
    return (sum(inside) / len(inside) - sum(outside) / len(outside)) / sd


def vlc_decode(vlc: str, path: Path, audio: int, start: float, seconds: float) -> list[int]:
    """Mono 8 kHz samples of audio track `audio` (1-based), via VLC; [] if that fails."""
    with tempfile.TemporaryDirectory(prefix="discrip-dub-") as tmp:
        out = Path(tmp) / "a.wav"
        dst = str(out).replace("\\", "/")
        cmd = [vlc, "-I", "dummy", "--dummy-quiet", "--no-one-instance", "--no-video", "--no-sub-autodetect-file",
               f"--audio-track={audio - 1}", f"--start-time={start:.1f}", f"--stop-time={start + seconds:.1f}",
               f"--sout=#transcode{{vcodec=none,scodec=none,acodec=s16l,channels=1,samplerate={RATE}}}"
               f":std{{access=file,mux=wav,dst='{dst}'}}", str(path), "vlc://quit"]
        try:
            subprocess.run(cmd, capture_output=True, timeout=seconds + 120,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            with wave.open(str(out), "rb") as w:
                frames = w.readframes(w.getnframes())
        except (OSError, subprocess.SubprocessError, wave.Error, EOFError) as exc:
            log.warning("Could not read the audio for the subtitle timing check: %s", exc)
            return []
    import array
    a = array.array("h")
    a.frombytes(frames[: len(frames) // 2 * 2])
    return a.tolist()


def timing_scores(mkvmerge, path: Path, reports: list, vlc: str | None = None,
                  decode: Callable[..., list[int]] | None = None) -> dict[int, float]:
    """{subtitle number: score} for the subtitles of every language that has 2+ full subtitle tracks
    *and* an audio track in that language. {} when there is nothing to compare or no VLC."""
    audio = {}
    for n, lang, _ in subcheck.audio_tracks(mkvmerge, path):
        audio.setdefault(lang, n)
    full = [r for r in reports if not r.forced and r.lines]
    langs = {r.language for r in full if r.language in audio and sum(x.language == r.language for x in full) >= 2}
    if not langs:
        return {}
    if decode is None:
        vlc = vlc or vlcplay.find_vlc()
        if not vlc:
            log.info("VLC is not installed: same-language subtitles are chosen by line count instead")
            return {}
        decode = lambda a, s, l: vlc_decode(vlc, path, a, s, l)  # noqa: E731
    last = max((e.end or e.start for r in full for e in r.events), default=0.0)
    start = SAMPLE_START if last > SAMPLE_START + SAMPLE_SECONDS / 2 else 0.0
    scores = {}
    for lang in sorted(langs):
        log.info("Listening to %s audio track %d to see which %s subtitle follows it", lang, audio[lang], lang)
        curve = loudness(decode(audio[lang], start, SAMPLE_SECONDS))
        if not curve:
            continue
        for r in full:
            if r.language == lang:
                scores[r.number] = score(r.events, curve, start)
    return scores


def winner(group: list[int], scores: dict[int, float] | None) -> int | None:
    """The track of `group` that clearly follows the audio, or None (then count lines)."""
    if not scores or any(n not in scores for n in group) or len(group) < 2:
        return None
    ranked = sorted(group, key=lambda n: scores[n], reverse=True)
    return ranked[0] if scores[ranked[0]] - scores[ranked[1]] >= MARGIN else None
