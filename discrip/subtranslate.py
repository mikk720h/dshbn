"""Translate a finished file's subtitles, English to Danish or Danish to English, only when you ask.

File > Translate subtitles… (or right-click a finished file in the queue): pick the track, and the
translation is added to the same file as a new subtitle track, "Danish (computer translated)",
never switched on by itself. The original tracks stay as they are; nothing is re-encoded.

DVD and Blu-ray subtitles are pictures: Tesseract reads them as text first (Subtitle Edit brings it,
and does the reading only when there is no Tesseract). Text subtitles
(SRT) are translated as they are. Only the subtitle text goes to the translator ([translate]
engine): Google Translate (no key) or DeepL (a free key).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import textwrap
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from discrip import proc
from discrip.logsetup import log

PAIRS = {"eng": "dan", "dan": "eng"}
ISO1 = {"eng": "en", "dan": "da"}
NAMES = {"eng": "English", "dan": "Danish"}
BATCH_CHARS = 4000                    # per request (Google's web address takes about 5000)
LINE_WIDTH = 42                       # a translated line is re-wrapped to two lines of about this width
GOOGLE = "https://translate.googleapis.com/translate_a/single"
DEEPL_FREE, DEEPL_PRO = "https://api-free.deepl.com/v2/translate", "https://api.deepl.com/v2/translate"

ProgressFn = Callable[[float, str], None]


class TranslateError(Exception):
    pass


@dataclass
class Cue:
    start: str                        # "00:01:02,345"
    end: str
    text: str                         # lines joined with "\n", tags kept out


@dataclass
class Track:
    number: int                       # 1-based among the file's subtitle tracks
    track_id: int                     # mkvmerge's id
    lang: str
    codec: str
    name: str = ""

    @property
    def target(self) -> str:
        return PAIRS.get(self.lang, "")

    @property
    def is_text(self) -> bool:
        return any(x in self.codec.upper() for x in ("SRT", "SUBRIP", "TIMED TEXT", "TX3G"))


# --------------------------------------------------------------------------- SRT

_TIME = re.compile(r"(\d+:\d+:\d+[,.]\d+)\s*-->\s*(\d+:\d+:\d+[,.]\d+)")


def parse_srt(text: str) -> list[Cue]:
    cues = []
    for block in re.split(r"\r?\n\s*\r?\n", text.replace("﻿", "").strip()):
        lines = [x.rstrip() for x in block.splitlines() if x.strip()]
        for i, line in enumerate(lines):
            m = _TIME.search(line)
            if m:
                body = "\n".join(re.sub(r"<[^>]+>|\{[^}]*\}", "", x) for x in lines[i + 1:]).strip()
                if body:
                    cues.append(Cue(m.group(1).replace(".", ","), m.group(2).replace(".", ","), body))
                break
    return cues


def write_srt(cues: list[Cue]) -> str:
    return "\n".join(f"{n}\n{c.start} --> {c.end}\n{c.text}\n" for n, c in enumerate(cues, 1))


def wrap(text: str) -> str:
    """One translated line back into at most two lines (a dialogue dash starts a new line)."""
    parts = [p.strip() for p in re.split(r"\s+(?=-\s)", text) if p.strip()]
    if len(parts) == 2 and all(p.startswith("-") for p in parts):
        return "\n".join(parts)
    lines = textwrap.wrap(text, LINE_WIDTH) or [text]
    if len(lines) <= 2:
        return "\n".join(lines)
    half = len(text) // 2                      # longer than two lines: split near the middle
    cut = text.rfind(" ", 0, half + 1)
    cut = cut if cut > 0 else text.find(" ", half)
    return text if cut < 0 else f"{text[:cut].strip()}\n{text[cut:].strip()}"


# --------------------------------------------------------------------------- translators

def _fetch(url: str, data: bytes | None, headers: dict, timeout: float) -> bytes:
    from discrip.thediscdb import _urllib_fetch
    return _urllib_fetch(url, data, headers, timeout)


def _google(texts: list[str], src: str, dst: str, fetch) -> list[str]:
    """One request for several cues, one cue per line; Google keeps the line breaks."""
    body = urllib.parse.urlencode({"client": "gtx", "sl": ISO1[src], "tl": ISO1[dst], "dt": "t",
                                   "q": "\n".join(texts)}).encode()
    headers = {"User-Agent": "Mozilla/5.0", "Content-Type": "application/x-www-form-urlencoded;charset=utf-8"}
    data = json.loads(fetch(GOOGLE, body, headers, 30))
    joined = "".join(seg[0] for seg in (data[0] or []) if seg and seg[0])
    return [x.strip() for x in joined.split("\n")]


def _deepl(texts: list[str], src: str, dst: str, key: str, fetch) -> list[str]:
    url = DEEPL_FREE if key.strip().endswith(":fx") else DEEPL_PRO
    body = urllib.parse.urlencode([("source_lang", ISO1[src].upper()), ("target_lang", ISO1[dst].upper()),
                                   ("split_sentences", "nonewlines"), *(("text", t) for t in texts)]).encode()
    headers = {"Authorization": f"DeepL-Auth-Key {key.strip()}", "User-Agent": "DiscRip",
               "Content-Type": "application/x-www-form-urlencoded"}
    data = json.loads(fetch(url, body, headers, 60))
    return [t.get("text", "").strip() for t in data.get("translations", [])]


def translate_texts(texts: list[str], src: str, dst: str, engine: str = "google", key: str = "",
                    fetch=None, progress: ProgressFn | None = None) -> list[str]:
    """Every text translated, same count and order. A batch that comes back with another number of
    lines is done again one cue at a time, so a cue never gets its neighbour's words."""
    fetch = fetch or _fetch
    if src not in ISO1 or dst not in ISO1:
        raise TranslateError(f"only English <-> Danish: not {src} -> {dst}")

    def call(batch: list[str]) -> list[str]:
        return _deepl(batch, src, dst, key, fetch) if engine == "deepl" else _google(batch, src, dst, fetch)

    out: list[str] = []
    batch: list[str] = []

    def flush():
        if not batch:
            return
        try:
            got = call(batch)
        except Exception as exc:  # noqa: BLE001 - the network: said plainly
            raise TranslateError(f"the translator ({engine}) didn't answer: {exc}") from exc
        if len(got) != len(batch):
            log.debug("translator returned %d lines for %d cues: one at a time", len(got), len(batch))
            got = [(call([t]) or [""])[0] for t in batch]
        out.extend(got)
        batch.clear()
        if progress:
            progress(len(out) / len(texts), f"Translated {len(out)} of {len(texts)} lines")

    size = 0
    for t in texts:
        if batch and size + len(t) + 1 > BATCH_CHARS:
            flush()
            size = 0
        batch.append(t)
        size += len(t) + 1
    flush()
    return out


def translate_by_settings(cfg, cues: list[Cue], src: str, dst: str, fetch=None, progress: ProgressFn | None = None) -> list[Cue]:
    """The cues translated by the translator chosen in Settings; by Google when the one on this PC can't."""
    engine = cfg.translate.engine
    if engine == "local":
        from discrip import translator
        folder = translator.find(cfg)
        try:
            if folder is None:
                raise translator.Unable("the translator isn't on this PC (Set up this PC downloads it)")
            return translate_cues(cues, src, dst, progress=progress,
                                  local=lambda texts: translator.translate(folder, texts, src, dst, progress))
        except translator.Unable as exc:
            log.warning("Google translates these subtitles instead: %s", exc)
            engine = "google"
    return translate_cues(cues, src, dst, engine, cfg.translate.deepl_key, fetch, progress)


def translate_cues(cues: list[Cue], src: str, dst: str, engine: str = "google", key: str = "",
                   fetch=None, progress: ProgressFn | None = None, local=None) -> list[Cue]:
    """local(texts) -> translations: use that instead of Google or DeepL."""
    turns = [_turns(c.text) for c in cues]          # each speaker by themselves, one line each for the translator
    english = src == "eng" and dst == "dan" and local is None
    asked = [t for said in turns for t in said]
    got = local(asked) if local else translate_texts([_plainer(t) if english else t for t in asked], src, dst, engine, key,
                                                     fetch, progress)
    got = [(english and _short(t)) or g.replace("\u200b", "").strip() for t, g in zip(asked, got)]
    out, at = [], 0
    for c, said in zip(cues, turns):
        mine, at = got[at:at + len(said)], at + len(said)
        if not all(mine):
            text = c.text
        elif len(mine) > 1:
            text = "\n".join(f"- {t.lstrip('- ')}" for t in mine)
        else:
            text = wrap(mine[0])
        out.append(Cue(c.start, c.end, text))
    return out


# What Google gets wrong with a short line by itself ("Right." became "Højre.", the direction).
_SHORT = {"no": "Nej.", "right": "Ja.", "sure": "Ja da.", "there you go": "Sådan."}
_PLAINER = ((r"\b([Aa])re you kidding\b", r"\1re you joking"), (r"\bI can tell\b(?= (?:this|that|it|you|he|she|they|we)\b)", "I can see"))


def _short(text: str) -> str:
    if re.fullmatch(r"(?i)\W*no\b(\W+no\b)+\W*", text):               # "No! No! No!" became "Ingen! Ingen! Ingen!"
        return re.sub(r"(?i)\bno\b", lambda m: "Nej" if m[0][0] == "N" else "nej", text)
    return _SHORT.get(text.strip(" .!").lower(), "")


def _plainer(text: str) -> str:
    """English a translator takes word for word, said in another way."""
    for said, instead in _PLAINER:
        text = re.sub(said, instead, text)
    return text


def _turns(text: str) -> list[str]:
    """What each speaker says ("-Ah.\\n-What?" -> "Ah.", "What?"); the whole subtitle when it isn't two speaking."""
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    if len(lines) < 2 or not lines[0].startswith("-") or not any(x.startswith("-") for x in lines[1:]):
        return [" ".join(lines)]
    out: list[str] = []
    for x in lines:
        if x.startswith("-"):
            out.append(x.lstrip("- "))
        else:
            out[-1] += " " + x
    return [x for x in out if x] or [" ".join(lines)]


# --------------------------------------------------------------------------- the file

def tracks(mkvmerge, path: Path) -> list[Track]:
    from discrip.subcheck import subtitle_tracks
    out = []
    for n, t in enumerate(subtitle_tracks(mkvmerge, path), 1):
        props = t.get("properties", {})
        out.append(Track(n, t["id"], props.get("language", "und"), t.get("codec", ""), props.get("track_name", "")))
    return out


def translatable(mkvmerge, path: Path) -> list[Track]:
    """The file's English and Danish subtitle tracks (the ones that can be translated)."""
    return [t for t in tracks(mkvmerge, path) if t.target]


def _clock(t: float) -> str:
    ms = round(t * 1000)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def to_srt(mkvmerge, subtitleedit, path: Path, track: Track, work: Path, progress=None) -> Path:
    """The track as an SRT file in `work`: extracted, and read with Tesseract when it is pictures. Subtitle Edit only
    does it when there is no Tesseract: it can stop and wait for an answer in a window of its own."""
    from discrip import vobsub
    from discrip.sublang import _EXT
    from discrip.tracknames import mkvtoolnix_tool
    ext = ".srt" if track.is_text else _EXT.get(track.codec.upper().replace(" ", ""), ".sup")
    raw = work / f"track{track.track_id}{ext}"
    src, tid = path, track.track_id
    if path.suffix.lower() != ".mkv":                  # mkvextract reads Matroska only
        src, tid = work / f"subs{track.track_id}.mkv", 0
        proc.capture(mkvmerge.cmd("-q", "-o", src, "-D", "-A", "--no-chapters", "-s", str(track.track_id), path))
    r = proc.capture(mkvtoolnix_tool(mkvmerge, "mkvextract").cmd(src, "tracks", f"{tid}:{raw}"))
    if r.returncode >= 2 or not raw.exists():
        raise TranslateError(f"couldn't take subtitle {track.number} out of {path.name}")
    if ext == ".srt":
        return raw
    tess = vobsub.find_tesseract()
    if tess is not None:
        log.info("Reading subtitle %d of %s as text", track.number, path.name)
        got = vobsub.track_lines(raw, track.lang, tess, progress)
        if got:
            srt = work / f"read{track.track_id}.srt"
            srt.write_text(write_srt([Cue(_clock(a), _clock(b), words) for a, b, words in got]), encoding="utf-8")
            return srt
        raise TranslateError(f"no words could be read in subtitle {track.number}")
    if subtitleedit is None:
        raise TranslateError("this subtitle is pictures (as on every DVD and Blu-ray): reading it as text needs "
                             "Tesseract, which Subtitle Edit brings (Settings > Subtitle Edit)")
    out = work / "text"
    out.mkdir(exist_ok=True)
    log.info("Reading subtitle %d of %s as text with Subtitle Edit (a few minutes)", track.number, path.name)
    proc.capture(subtitleedit.cmd("/convert", raw, "srt", "/ocrengine:tesseract", f"/outputfolder:{out}",
                                  "/overwrite"), timeout=1800)
    srt = out / (raw.stem + ".srt")
    if not srt.exists():
        raise TranslateError(f"Subtitle Edit couldn't read subtitle {track.number} as text")
    return srt


def add_track(mkvmerge, path: Path, srt: Path, lang: str, name: str) -> Path:
    """`path` with `srt` added as one more subtitle track (not default), checked, then in its place."""
    tmp = path.with_name(f"{path.stem}.translate-tmp{path.suffix}")
    tmp.unlink(missing_ok=True)
    lines: list[str] = []
    rc = proc.stream(mkvmerge.cmd("-o", tmp, path, "--language", f"0:{lang}", "--track-name", f"0:{name}",
                                  "--default-track-flag", "0:no", "--sub-charset", "0:UTF-8", srt),
                     lines.append, split_cr=True, check=False)
    if rc not in (0, 1) or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise TranslateError(f"mkvmerge couldn't add the subtitle to {path.name} (exit code {rc}): "
                             + " / ".join([x for x in lines if x.strip()][-2:]))
    before = len(tracks(mkvmerge, path))
    if len(tracks(mkvmerge, tmp)) != before + 1:
        tmp.unlink(missing_ok=True)
        raise TranslateError(f"the new {path.name} doesn't have the added subtitle: left as it was")
    os.replace(tmp, path)
    side = Path(str(tmp) + ".tracks.json")                    # test stubs keep their track list beside the file
    if side.exists():
        os.replace(side, Path(str(path) + ".tracks.json"))
    return path


def translate_file(cfg, tools, path: Path, track_number: int, fetch=None,
                   progress: ProgressFn | None = None, keep_srt: bool = False) -> tuple[Path, int]:
    """Translate subtitle `track_number` (1-based) of `path` into the other language and add it to
    the file. Returns (the file, number of lines). A copy of the translation is kept beside the
    file as "Name.da.machine.srt" when keep_srt (off: Jellyfin would show it as one more track)."""
    path = Path(path)
    if path.suffix.lower() != ".mkv":
        raise TranslateError(f"{path.name}: subtitles can only be added to an .mkv file")
    mkvmerge = getattr(tools, "mkvmerge", None)
    if mkvmerge is None:
        raise TranslateError("translating subtitles needs MKVToolNix")
    track = next((t for t in tracks(mkvmerge, path) if t.number == track_number), None)
    if track is None or not track.target:
        raise TranslateError(f"subtitle {track_number} of {path.name} isn't English or Danish")
    src, dst = track.lang, track.target
    say = progress or (lambda f, s: None)
    with tempfile.TemporaryDirectory(prefix="discrip-translate-") as work:
        work = Path(work)
        say(0.0, f"Reading subtitle {track.number} ({NAMES[src]})…")
        srt = to_srt(mkvmerge, getattr(tools, "subtitleedit", None), path, track, work,
                     lambda n, of: say(0.1 * n / of, f"Reading subtitle {track.number}: {n} of {of}"))
        cues = parse_srt(srt.read_text(encoding="utf-8-sig", errors="replace"))
        if not cues:
            raise TranslateError(f"subtitle {track.number} has no text to translate")
        log.info("Translating %d lines of %s from %s to %s (%s)", len(cues), path.name, NAMES[src], NAMES[dst],
                 cfg.translate.engine)
        done = translate_by_settings(cfg, cues, src, dst, fetch, lambda f, s: say(0.1 + 0.8 * f, s))
        out = work / f"translated.{ISO1[dst]}.srt"
        out.write_text(write_srt(done), encoding="utf-8")
        say(0.92, "Adding the new subtitle track…")
        add_track(mkvmerge, path, out, dst, f"{NAMES[dst]} (computer translated)")
        if keep_srt:
            copy = path.with_name(f"{path.stem}.{ISO1[dst]}.machine.srt")
            copy.write_text(write_srt(done), encoding="utf-8")
    log.info("%s: added %s subtitles (computer translated from subtitle %d, %d lines)", path.name, NAMES[dst],
             track.number, len(done))
    say(1.0, "Done")
    return path, len(done)
