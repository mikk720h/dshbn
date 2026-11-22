"""Name the audio tracks of a finished file after what is really in it ("English AAC 2.0").

HandBrake keeps the disc's track names ("Surround 5.1") even when the preset turns that track
into stereo AAC, so players show the wrong thing. After an encode the real language, format and
channel count are read with mkvmerge and the names set with mkvpropedit (only the names change:
nothing is re-encoded or remuxed). MKV files only; MP4 files are left as they are.
"""

from __future__ import annotations

import json
import os
import re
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


GENERIC_NAME = re.compile(r"^(surround|stereo|mono|dolby|digital|dts|truehd|atmos|aac|ac-?3|lpcm|pcm|hd|ma|"
                          r"\d\.\d|\d+\s*ch|audio|track|\s|[\d.:/()-])+$", re.I)


def disc_name_worth_keeping(old: str, new: str) -> bool:
    """The disc's own name tells something the new name doesn't ("Commentary with the director")."""
    old = (old or "").strip()
    words = old.lower()
    for word in sorted(set(LANGUAGES.values()) | {"dubbed", "dub", "original"}, key=len, reverse=True):
        words = words.replace(word.lower(), " ")          # a plain language name tells nothing new
    return bool(old) and old != new and " — " not in old and not GENERIC_NAME.match(words) \
        and old.lower() not in new.lower()


def set_file_title(mkvmerge: Tool | None, path: Path, title: str) -> bool:
    """The file's own title (players show it), e.g. with the original-language title. MKV only."""
    path = Path(path)
    if mkvmerge is None or path.suffix.lower() != ".mkv" or not title:
        return False
    try:
        r = proc.capture(mkvtoolnix_tool(mkvmerge, "mkvpropedit").cmd(path, "--edit", "info", "--set", f"title={title}"))
    except OSError as exc:
        log.warning("Couldn't set the title of %s: %s", path.name, exc)
        return False
    return r.returncode < 2


def name_audio_tracks(mkvmerge: Tool | None, path: Path, original_language: str = "") -> list[str] | None:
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
    languages = {t.get("properties", {}).get("language", "und") for t in audio} - {"und", ""}
    for n, t in enumerate(audio, 1):
        p = t.get("properties", {})
        name = audio_name(p.get("language", ""), t.get("codec", ""), p.get("audio_channels"))
        lang = p.get("language", "")
        if original_language and len(languages) > 1 and lang not in ("", "und"):
            name += " (original)" if lang == original_language else " (dub)"
        disc_name = (p.get("track_name") or "").strip()
        if " — " in disc_name:                       # named before: keep the disc's part
            disc_name = disc_name.split(" — ", 1)[1].strip()
        if disc_name_worth_keeping(disc_name, name):
            name = f"{name} — {disc_name}"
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
