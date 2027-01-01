"""Checking which tracks actually ended up in an MKV (mkvmerge -J, or ffprobe as fallback)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from discrip import proc
from discrip.config import LanguagesConfig
from discrip.logsetup import log
from discrip.robot import UNTAGGED
from discrip.tools import Tool

# IETF/2-letter -> ISO 639-2 for the languages people are most likely to configure
_ISO1_TO_2 = {"da": "dan", "en": "eng", "de": "ger", "sv": "swe", "no": "nor", "nb": "nob", "fi": "fin",
              "fr": "fre", "es": "spa", "it": "ita", "nl": "dut", "ja": "jpn", "pl": "pol"}
# ISO 639-2/T -> /B, MakeMKV and HandBrake use the /B forms
_T_TO_B = {"deu": "ger", "fra": "fre", "nld": "dut", "ces": "cze", "zho": "chi", "ell": "gre", "fas": "per",
           "isl": "ice", "slk": "slo", "ron": "rum", "sqi": "alb", "hye": "arm", "eus": "baq", "kat": "geo",
           "mkd": "mac", "msa": "may", "mya": "bur", "bod": "tib", "cym": "wel"}


def norm_lang(code: str | None) -> str:
    c = (code or "").strip().lower().split("-")[0]
    c = _ISO1_TO_2.get(c, c)
    return _T_TO_B.get(c, c)


@dataclass
class Track:
    type: str       # video | audio | subtitle
    lang: str       # normalised ISO 639-2/B, "" if untagged
    codec: str = ""
    forced: bool = False    # marked as forced, or MakeMKV's forced part of the track before it


@dataclass
class Probe:
    tracks: list[Track]
    duration: float | None    # seconds
    warnings: list[str] = field(default_factory=list)


class VerifyError(Exception):
    """The rip/encode is wrong (wrong length, no video, no wanted audio): stop before going on."""


def probe(path: Path, mkvmerge: Tool | None, ffprobe: Tool | None) -> Probe | None:
    """None if no probing tool is available or probing failed."""
    if mkvmerge:
        res = proc.capture(mkvmerge.cmd("-J", path), timeout=120)
        if res.returncode in (0, 1):  # 1 = warnings
            try:
                data = json.loads(res.stdout)
                dur = (data.get("container", {}).get("properties", {}) or {}).get("duration")
                return Probe(parse_mkvmerge(data), dur / 1e9 if dur else None)
            except (ValueError, TypeError) as exc:
                log.debug("mkvmerge -J output unreadable: %s", exc)
    if ffprobe:
        res = proc.capture(ffprobe.cmd("-v", "error", "-show_streams", "-show_format", "-of", "json", path),
                           timeout=120)
        if res.returncode == 0:
            try:
                data = json.loads(res.stdout)
                dur = (data.get("format") or {}).get("duration")
                return Probe(parse_ffprobe(data), float(dur) if dur else None)
            except (ValueError, TypeError) as exc:
                log.debug("ffprobe output unreadable: %s", exc)
    return None


def probe_tracks(path: Path, mkvmerge: Tool | None, ffprobe: Tool | None) -> list[Track] | None:
    p = probe(path, mkvmerge, ffprobe)
    return p.tracks if p else None


def parse_mkvmerge(data: dict) -> list[Track]:
    out = []
    source = ""             # the disc's stream of the subtitle before: MakeMKV marks a forced part only by the same one
    for t in data.get("tracks", []):
        typ = {"subtitles": "subtitle"}.get(t.get("type", ""), t.get("type", ""))
        props = t.get("properties", {})
        lang = norm_lang(props.get("language") or props.get("language_ietf"))
        forced = bool(props.get("forced_track")) or "forced only" in (props.get("track_name") or "").lower()
        if typ == "subtitle":
            before, source = source, str(props.get("tag_source_id") or "")
            forced = forced or bool(source) and source == before
        out.append(Track(typ, "" if lang in UNTAGGED else lang, t.get("codec", ""), forced))
    return out


def parse_ffprobe(data: dict) -> list[Track]:
    out = []
    for s in data.get("streams", []):
        typ = s.get("codec_type", "")
        if typ == "attachment" or (typ == "video" and s.get("disposition", {}).get("attached_pic")):
            continue
        lang = norm_lang((s.get("tags") or {}).get("language"))
        forced = bool((s.get("disposition") or {}).get("forced")) \
            or "forced only" in ((s.get("tags") or {}).get("title") or "").lower()
        out.append(Track(typ, "" if lang in UNTAGGED else lang, s.get("codec_name", ""), forced))
    return out


def check_tracks(tracks: list[Track], langs: LanguagesConfig, stage: str,
                 any_subtitles: bool = False) -> tuple[list[str], list[str]]:
    """Return (errors, warnings). Errors: no video / no wanted audio. Warnings: unexpected extras.
    any_subtitles: every subtitle track was ripped on purpose (they are sorted out later)."""
    errors, warnings = [], []
    audio = [t for t in tracks if t.type == "audio"]
    subs = [t for t in tracks if t.type == "subtitle"]
    if not [t for t in tracks if t.type == "video"]:
        errors.append(f"{stage}: no video track")
    wanted_audio = [t for t in audio if t.lang in langs.audio]
    if not wanted_audio:
        found = ", ".join(t.lang or "untagged" for t in audio)
        msg = f"{stage}: no {'/'.join(langs.audio)} audio track" + (f" (found: {found})" if audio else " (no audio at all)")
        # Untagged audio might be the right language; that's a warning, no audio at all is an error.
        (warnings if audio and langs.keep_untagged and any(not t.lang for t in audio) else errors).append(msg)
    for kind, lst, wanted in (("audio", audio, langs.audio), ("subtitle", [] if any_subtitles else subs,
                                                              langs.subtitles)):
        extra = sorted({t.lang for t in lst if t.lang and t.lang not in wanted})
        if extra:
            warnings.append(f"{stage}: unexpected {kind} languages kept: {', '.join(extra)}")
        if not langs.keep_untagged and any(not t.lang for t in lst):
            warnings.append(f"{stage}: untagged {kind} tracks kept although keep_untagged = false")
    return errors, warnings


def summarize(tracks: list[Track]) -> str:
    parts = []
    for typ in ("video", "audio", "subtitle"):
        ts = [t for t in tracks if t.type == typ]
        if ts:
            parts.append(f"{len(ts)} {typ}" + (f" ({', '.join(t.lang or 'untagged' for t in ts)})" if typ != "video" else ""))
    return ", ".join(parts) or "no tracks"


def verify_file(path: Path, langs: LanguagesConfig, mkvmerge: Tool | None, ffprobe: Tool | None,
                stage: str, expected_duration: int | None = None, tolerance: float = 5.0) -> list[str] | None:
    """Probe + check + log. Raises VerifyError on real problems; returns the warnings,
    or None if the file couldn't be probed (no mkvmerge/ffprobe)."""
    p = verify_probe(path, langs, mkvmerge, ffprobe, stage, expected_duration, tolerance)
    return None if p is None else p.warnings


def verify_probe(path: Path, langs: LanguagesConfig, mkvmerge: Tool | None, ffprobe: Tool | None,
                 stage: str, expected_duration: int | None = None, tolerance: float = 5.0,
                 any_subtitles: bool = False) -> Probe | None:
    """Like verify_file, but returns the Probe (with .warnings set); None if it couldn't be probed."""
    p = probe(path, mkvmerge, ffprobe)
    if p is None:
        log.info("%s: track verification skipped (install mkvmerge or ffprobe to enable it)", stage)
        return None
    dur = f", {p.duration / 60:.1f} min" if p.duration else ""
    log.info("%s: %s%s", stage, summarize(p.tracks), dur)
    errors, warnings = check_tracks(p.tracks, langs, stage, any_subtitles)
    if expected_duration and p.duration and abs(p.duration - expected_duration) > tolerance:
        errors.append(f"{stage}: length is {p.duration:.0f} s but the title is {expected_duration} s")
    for w in warnings:
        log.warning("%s", w)
    if errors:
        raise VerifyError("; ".join(errors))
    p.warnings = warnings
    return p
