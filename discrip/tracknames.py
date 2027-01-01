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

DANISH = {"Danish": "Dansk", "English": "Engelsk", "Japanese": "Japansk", "Swedish": "Svensk", "Norwegian": "Norsk",
          "German": "Tysk", "French": "Fransk", "Spanish": "Spansk", "Italian": "Italiensk", "Dutch": "Hollandsk",
          "Finnish": "Finsk", "Polish": "Polsk", "Portuguese": "Portugisisk", "Russian": "Russisk", "Korean": "Koreansk",
          "Chinese": "Kinesisk", "Icelandic": "Islandsk", "Turkish": "Tyrkisk", "Hungarian": "Ungarsk", "Czech": "Tjekkisk",
          "Greek": "Græsk", "Hebrew": "Hebraisk", "Arabic": "Arabisk", "Hindi": "Hindi", "Thai": "Thailandsk"}
COMMENTARY = "Commentary"
COMMENTARY_RE = re.compile(r"comment(ary|ator|aries)|kommentar", re.I)
SIGNS = "Signs"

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
                          r"master|high|resolution|plus|khz|kbps|kb/s|bit|lossless|"
                          r"\d\.\d|\d+\s*ch|audio|track|\s|[\d.:/()-])+$", re.I)


def disc_name_worth_keeping(old: str, new: str) -> bool:
    """The disc's own name tells something the new name doesn't ("Commentary with the director")."""
    old = (old or "").strip()
    words = old.lower()
    for word in sorted(set(LANGUAGES.values()) | set(DANISH.values()) | {
            "dubbed", "dub", "original", "synkroniseret", "tale", "kommentarspor", "ukendt sprog"}, key=len, reverse=True):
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


def _tracks(mkvmerge: Tool, path: Path) -> list[dict]:
    r = proc.capture(mkvmerge.cmd("-J", path))
    return json.loads(r.stdout).get("tracks", [])


def _edit(mkvmerge: Tool, path: Path, args: list[str]) -> bool:
    if not args:
        return True
    try:
        r = proc.capture(mkvtoolnix_tool(mkvmerge, "mkvpropedit").cmd(path, *args))
    except OSError as exc:
        log.info("The tracks of %s weren't changed: %s", path.name, exc)
        return False
    if r.returncode >= 2:
        log.info("The tracks of %s weren't changed: %s", path.name, (r.stdout or r.stderr or "").strip()[-200:])
    return r.returncode < 2


def danish_language(code: str) -> str:
    name = LANGUAGES.get((code or "").lower(), "")
    return DANISH.get(name, name)


def danish_audio_name(language: str, commentary: bool = False) -> str:
    """'eng' -> 'Engelsk tale', a commentary -> 'Engelsk kommentarspor'."""
    lang = danish_language(language)
    word = "kommentarspor" if commentary else "tale"
    return f"{lang} {word}" if lang else ("Kommentarspor" if commentary else "Tale (ukendt sprog)")


def danish_subtitle_name(language: str, signs: bool = False, forced: bool = False) -> str:
    """'dan' -> 'Danske undertekster'; one with only the signs says so."""
    lang = danish_language(language)
    name = (f"{lang}e undertekster" if lang not in ("", "Hindi") else f"{lang} undertekster".strip().capitalize())
    return name + (" (kun skilte)" if signs else " (tvungne)" if forced else "")


SDH_RE = re.compile(r"\bSDH\b|hard of hearing|hørehæmmede", re.I)


def name_hearing(mkvmerge: Tool, path: Path, tracks: dict[int, str]) -> None:
    """{subtitle number: language} for the hard of hearing, called so in the rip; HandBrake carries the name over."""
    from discrip.tracks import lang_name
    _edit(mkvmerge, Path(path), [x for n, lang in tracks.items() for x in
                                 ("--edit", f"track:s{n}", "--set", f"name={lang_name(lang)} SDH")])


def mark_commentary(mkvmerge: Tool | None, path: Path, kept: dict[str, list]) -> None:
    """The commentaries MakeMKV told of (`kept`: tracks.kept_streams of the title) are called "Commentary" in
    the rip, unless the disc named them; HandBrake carries the name over. Nothing is done when the rip's
    tracks aren't the scan's. Never raises."""
    path = Path(path)
    if mkvmerge is None or path.suffix.lower() != ".mkv" or not any(s.commentary for v in kept.values() for s in v):
        return
    try:
        found = _tracks(mkvmerge, path)
    except (OSError, ValueError) as exc:
        log.info("Couldn't look for the commentary in %s: %s", path.name, exc)
        return
    args = []
    for kind, letter, name in (("audio", "a", "audio"), ("subtitle", "s", "subtitles")):
        here, scan = [t for t in found if t.get("type") == name], kept.get(kind) or []
        if len(here) != len(scan):
            continue
        for n, (t, s) in enumerate(zip(here, scan), 1):
            old = (t.get("properties", {}).get("track_name") or "").strip()
            if s.commentary and not COMMENTARY_RE.search(old):
                worth = old if disc_name_worth_keeping(old, "") else ""
                args += ["--edit", f"track:{letter}{n}", "--set", f"name={f'{COMMENTARY}: {worth}' if worth else COMMENTARY}"]
    if args and _edit(mkvmerge, path, args):
        log.info("%s: commentary found, and named so", path.name)


SIGNS_SHARE = 0.3            # fewer lines than this share of the file's fullest subtitle: only signs, foreign lines
SIGNS_LEAST, FULL_LEAST = 4, 100          # lines: less is a logo; the fullest has to be a real subtitle


def signs_only(counts: dict[int, int] | None) -> list[int]:
    """The subtitle numbers with only the signs, by their lines: {number: lines} of the whole file."""
    most = max((counts or {}).values(), default=0)
    if most < FULL_LEAST:
        return []
    return [n for n, c in sorted(counts.items()) if SIGNS_LEAST <= c < SIGNS_SHARE * most]


def name_subtitles(mkvmerge: Tool | None, path: Path, counts: dict[int, int] | None = None,
                   danish: bool = False) -> list[int]:
    """The subtitles with only signs are marked as forced (the player shows them by itself) and called
    "Signs". `danish`: every subtitle gets a Danish name. Returns the numbers marked. Never raises."""
    path = Path(path)
    signs = signs_only(counts)
    if mkvmerge is None or path.suffix.lower() != ".mkv":
        return []
    try:
        subs = [t.get("properties", {}) for t in _tracks(mkvmerge, path) if t.get("type") == "subtitles"]
    except (OSError, ValueError) as exc:
        log.info("Couldn't read the subtitles of %s: %s", path.name, exc)
        return []
    names, marked = [], []
    for n, p in enumerate(subs, 1):
        old, few = (p.get("track_name") or "").strip(), n in signs and not COMMENTARY_RE.search(p.get("track_name") or "")
        if few and not p.get("forced_track"):
            marked.append(n)
        if danish:
            name = danish_subtitle_name(p.get("language", ""), few, bool(p.get("forced_track")))
            if COMMENTARY_RE.search(old):
                name += " (kommentarer)"
            elif SDH_RE.search(old):
                name += " (for hørehæmmede)"
        else:
            name = old or (SIGNS if few else "")
        if name and name != old:
            names += ["--edit", f"track:s{n}", "--set", f"name={name}"]
        if SDH_RE.search(old) and not p.get("flag_hearing_impaired"):
            names += ["--edit", f"track:s{n}", "--set", "flag-hearing-impaired=1"]
    _edit(mkvmerge, path, names)
    if marked and _edit(mkvmerge, path, [x for n in marked for x in ("--edit", f"track:s{n}", "--set", "flag-forced=1")]):
        log.info("%s: subtitle %s has only signs and a few lines: marked as forced", path.name,
                 ", ".join(map(str, marked)))
    return marked


def name_audio_tracks(mkvmerge: Tool | None, path: Path, original_language: str = "",
                      danish: bool = False) -> list[str] | None:
    """Set every audio track's name to its real language/format/channels (`danish`: "Dansk tale"). A
    commentary says so, and is marked as one for the player. Returns the names, or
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
    names, args, comments = [], [], []
    languages = {t.get("properties", {}).get("language", "und") for t in audio} - {"und", ""}
    for n, t in enumerate(audio, 1):
        p = t.get("properties", {})
        lang = p.get("language", "")
        disc_name = (p.get("track_name") or "").strip()
        if " — " in disc_name:                       # named before: keep the disc's part
            disc_name = disc_name.split(" — ", 1)[1].strip()
        comment = bool(p.get("flag_commentary") or COMMENTARY_RE.search(disc_name))
        name = audio_name(lang, t.get("codec", ""), p.get("audio_channels"))
        if danish:
            same = sum(1 for o in audio if o.get("properties", {}).get("language", "") == lang)
            detail = " ".join(name.split(" ")[1:]) if lang in LANGUAGES else name
            name = danish_audio_name(lang, comment) + (f" ({detail})" if same > 1 and not comment and detail else "")
        if comment:
            comments.append(n)
            if disc_name in ("", "Kommentarspor") or (danish and disc_name == COMMENTARY):
                disc_name = "" if danish else COMMENTARY
        if not (danish and comment) and original_language and len(languages) > 1 and lang not in ("", "und"):
            name += " (original)" if lang == original_language else " (synkroniseret)" if danish else " (dub)"
        if disc_name_worth_keeping(disc_name, name):
            name = f"{name} — {disc_name}"
        names.append(name)
        if p.get("track_name") != name:
            args += ["--edit", f"track:a{n}", "--set", f"name={name}"]
    if comments and any(not audio[n - 1].get("properties", {}).get("flag_commentary") for n in comments):
        _edit(mkvmerge, path, [x for n in comments for x in ("--edit", f"track:a{n}", "--set", "flag-commentary=1")])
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
