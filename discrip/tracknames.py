"""Name the audio tracks of a finished file after what is really in it ("English AAC 2.0").

HandBrake keeps the disc's track names ("Surround 5.1") even when the preset turns that track
into stereo AAC, so players show the wrong thing. After an encode the real language, format and
channel count are read with mkvmerge and the names set with mkvpropedit (only the names change:
nothing is re-encoded or remuxed). MKV files only; MP4 files are left as they are.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from discrip import proc
from discrip.logsetup import log
from discrip.tools import Tool

LANGUAGES = {
    "dan": "Danish", "eng": "English", "jpn": "Japanese", "swe": "Swedish", "nor": "Norwegian", "nob": "Norwegian",
    "ger": "German", "deu": "German", "fre": "French", "fra": "French", "spa": "Spanish", "ita": "Italian",
    "dut": "Dutch", "nld": "Dutch", "fin": "Finnish", "pol": "Polish", "por": "Portuguese", "rus": "Russian",
    "kor": "Korean", "chi": "Chinese", "zho": "Chinese", "ice": "Icelandic", "isl": "Icelandic", "tur": "Turkish",
    "hun": "Hungarian", "cze": "Czech", "ces": "Czech", "gre": "Greek", "ell": "Greek", "heb": "Hebrew",
    "ara": "Arabic", "hin": "Hindi", "tha": "Thai",
}

# mkvmerge's codec text -> what to show (checked in order: the first match wins)
FORMATS = [
    ("TRUEHD", "TrueHD"), ("DTS-HD MASTER", "DTS-HD MA"), ("DTS-HD HIGH", "DTS-HD HR"), ("DTS:X", "DTS:X"),
    ("DTS", "DTS"), ("E-AC-3", "Dolby Digital Plus"), ("EAC3", "Dolby Digital Plus"), ("AC-3", "Dolby Digital"),
    ("AC3", "Dolby Digital"), ("AAC", "AAC"), ("FLAC", "FLAC"), ("OPUS", "Opus"), ("VORBIS", "Vorbis"),
    ("MP3", "MP3"), ("MPEG-1 LAYER 3", "MP3"), ("PCM", "PCM"), ("LPCM", "PCM"),
]


def mkvtoolnix_tool(mkvmerge: Tool, name: str) -> Tool:
    """Another MKVToolNix program (mkvpropedit, mkvextract) from the same install as mkvmerge."""
    argv = list(mkvmerge.argv)
    head, tail = os.path.split(argv[-1])
    tail = tail.replace("mkvmerge", name)
    argv[-1] = os.path.join(head, tail) if head else tail
    return Tool(name, tuple(argv))


def channel_text(channels) -> str:
    try:
        n = int(channels)
    except (TypeError, ValueError):
        return ""
    return {1: "Mono", 2: "2.0", 3: "2.1", 6: "5.1", 7: "6.1", 8: "7.1"}.get(n, f"{n} ch")


def audio_name(language: str, codec: str, channels=None) -> str:
    """'eng', 'AAC', 2 -> 'English AAC 2.0'."""
    lang = LANGUAGES.get((language or "").lower(), "" if (language or "und").lower() in ("und", "") else language)
    upper = (codec or "").upper()
    fmt = next((show for key, show in FORMATS if key in upper), codec or "")
    return " ".join(x for x in (lang, fmt, channel_text(channels)) if x) or "Audio"


def name_audio_tracks(mkvmerge: Tool | None, path: Path) -> list[str] | None:
    """Set every audio track's name to its real language/format/channels. Returns the names, or
    None when nothing could be done (not an MKV, no MKVToolNix, unreadable). Never raises."""
    path = Path(path)
    if mkvmerge is None or path.suffix.lower() != ".mkv":
        return None
    try:
        r = proc.capture(mkvmerge.cmd("-J", path))
        info = json.loads(r.stdout)
    except (OSError, ValueError) as exc:
        log.warning("Couldn't read the tracks of %s to name them: %s", path.name, exc)
        return None
    audio = [t for t in info.get("tracks", []) if t.get("type") == "audio"]
    if not audio:
        return []
    names, args = [], []
    for n, t in enumerate(audio, 1):
        p = t.get("properties", {})
        name = audio_name(p.get("language", ""), t.get("codec", ""), p.get("audio_channels"))
        names.append(name)
        if p.get("track_name") != name:
            args += ["--edit", f"track:a{n}", "--set", f"name={name}"]
    if not args:
        return names
    try:
        r = proc.capture(mkvtoolnix_tool(mkvmerge, "mkvpropedit").cmd(path, *args))
    except OSError as exc:
        log.warning("Couldn't name the audio tracks of %s: %s", path.name, exc)
        return None
    if r.returncode >= 2:
        log.warning("mkvpropedit couldn't name the audio tracks of %s: %s", path.name,
                    (r.stdout or r.stderr or "").strip()[-200:])
        return None
    log.info("Audio tracks of %s: %s", path.name, "; ".join(names))
    return names
