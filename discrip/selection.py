"""MakeMKV default-selection rule: building it, checking it, and predicting what it keeps."""

from __future__ import annotations

import re
from dataclasses import dataclass

from discrip.config import LanguagesConfig
from discrip.robot import Stream, Title

# Tokens accepted by MakeMKV's selection parser (makemkv.com docs + names found in
# makemkvcon 1.18.4). Any 3-letter ISO 639-2 code is also a token.
KNOWN_TOKENS = {
    "all", "favlang", "nolang", "single", "special", "forced",
    "video", "audio", "subtitle", "mvcvideo",
    "lossy", "lossless", "havelossless",
    "mono", "stereo", "multi", "havemulti",
    "core", "havecore", "truehd", "dtshdma",
}

# Messages makemkvcon prints when it can't parse the rule.
INVALID_RULE_PATTERNS = re.compile(r"invalid (sub)?token|string contains no tokens", re.IGNORECASE)


def _alts(codes: list[str], keep_untagged: bool) -> str:
    items = list(codes) + (["nolang"] if keep_untagged else [])
    return "|".join(items)


def build_selection(langs: LanguagesConfig, all_subtitles: bool = False) -> str:
    """Generate the rule from [languages].

    Same lists for audio and subtitles -> the compact form from the plan:
      -sel:all,+sel:video,+sel:((audio|subtitle)&(dan|eng|nolang)),-sel:mvcvideo,-sel:core
    Different lists -> one clause per track type.
    all_subtitles: every subtitle track, whatever its language (a DVD title that is cut into
    episodes: its tracks are sorted out after the rip, see playlist.subtitle_fixes).
    """
    parts = ["-sel:all", "+sel:video"]
    audio = _alts(langs.audio, langs.keep_untagged)
    subs = _alts(langs.subtitles, langs.keep_untagged) if langs.subtitles else ""
    if subs and all_subtitles:
        if audio:
            parts.append(f"+sel:(audio&({audio}))")
        parts.append("+sel:subtitle")
    elif subs and langs.audio == langs.subtitles:
        parts.append(f"+sel:((audio|subtitle)&({audio}))")
    else:
        if audio:
            parts.append(f"+sel:(audio&({audio}))")
        if subs:
            parts.append(f"+sel:(subtitle&({subs}))")
    if not getattr(langs, "keep_commentary", True):
        parts.append("-sel:(audio&special)")       # MakeMKV's "special": director's comments
    parts += ["-sel:mvcvideo", "-sel:core"]
    return ",".join(parts)


# --------------------------------------------------------------------------- local syntax check

_ITEM_RE = re.compile(r"^([+\-=])(sel|\d+):(.+)$")


def validate_selection(rule: str) -> list[str]:
    """Return a list of problems (empty = looks valid). Mirrors MakeMKV's grammar:
    comma-separated '<op><sel|weight>:<expr>' items, expr = tokens with | & ! and ( )."""
    problems: list[str] = []
    items = _split_top(rule)
    if not items or not rule.strip():
        return ["rule is empty"]
    for item in items:
        m = _ITEM_RE.match(item.strip())
        if not m:
            problems.append(f"'{item}': expected something like +sel:<expr> or -10:<expr>")
            continue
        expr = m.group(3)
        depth = 0
        for ch in expr:
            depth += ch == "("
            depth -= ch == ")"
            if depth < 0:
                break
        if depth != 0:
            problems.append(f"'{item}': unbalanced parentheses")
        for tok in re.split(r"[|&!()]+", expr):
            if tok and tok not in KNOWN_TOKENS and not re.fullmatch(r"[a-z]{3}", tok):
                problems.append(f"'{item}': unknown token '{tok}'")
        if re.search(r"[^a-z0-9|&!()]", expr):
            problems.append(f"'{item}': unexpected characters")
    return problems


def _split_top(rule: str) -> list[str]:
    out, cur, depth = [], [], 0
    for ch in rule:
        if ch == "," and depth == 0:
            out.append("".join(cur))
            cur = []
            continue
        depth += ch == "("
        depth -= ch == ")"
        cur.append(ch)
    if cur:
        out.append("".join(cur))
    return [s for s in out if s.strip()]


def check_makemkv_messages(lines_or_texts) -> list[str]:
    """Return makemkvcon messages that say the selection rule was rejected."""
    return [t for t in lines_or_texts if INVALID_RULE_PATTERNS.search(t)]


# --------------------------------------------------------------------------- prediction

@dataclass
class TrackDecision:
    stream: Stream
    keep: bool
    reason: str
    merged: bool = False      # kept, but inside the track before it (no track of its own in the file)


def _is_special(s: Stream) -> bool:
    """What MakeMKV's 'special' token matches: the director's-comments flags (not a name)."""
    from discrip.robot import FLAG_ALT_DIRECTORS_COMMENTS, FLAG_DIRECTORS_COMMENTS
    return bool(s.flags & (FLAG_DIRECTORS_COMMENTS | FLAG_ALT_DIRECTORS_COMMENTS))


def predict_tracks(title: Title, langs: LanguagesConfig) -> list[TrackDecision]:
    """What the generated rule will keep, computed in Python for logging + tests."""
    out = []
    for s in title.streams:
        if s.type == "video":
            if s.is_mvc:
                out.append(TrackDecision(s, False, "3D (MVC) video"))
            else:
                out.append(TrackDecision(s, True, "video"))
            continue
        if s.type not in ("audio", "subtitle"):
            out.append(TrackDecision(s, False, f"{s.type} track"))
            continue
        if s.is_core:
            out.append(TrackDecision(s, False, "duplicate core audio"))
            continue
        if s.type == "audio" and _is_special(s) and not getattr(langs, "keep_commentary", True):
            out.append(TrackDecision(s, False, "commentary (keep_commentary = false)"))
            continue
        wanted = langs.audio if s.type == "audio" else langs.subtitles
        if s.untagged:
            keep = langs.keep_untagged and bool(wanted)
            out.append(TrackDecision(s, keep, "untagged" if keep else "untagged (keep_untagged = false)"))
        elif s.lang in wanted:
            out.append(TrackDecision(s, True, "wanted language"))
        else:
            out.append(TrackDecision(s, False, "other language"))
    _mark_merged_forced(out)
    return out


def _mark_merged_forced(decisions: list[TrackDecision]) -> None:
    """MakeMKV writes a forced-only subtitle stream into the full subtitle track right before it
    (same language), not as a track of its own: a disc listing 'eng, eng forced, eng, eng forced'
    gives a file with 2 subtitle tracks. A forced stream without such a track stays separate."""
    prev = None
    for d in decisions:
        if d.stream.type != "subtitle" or not d.keep:
            continue
        if d.stream.forced and prev is not None and not prev.stream.forced                 and prev.stream.lang == d.stream.lang:
            d.merged = True
            d.reason = "forced part of the subtitle track before it"
        prev = d
