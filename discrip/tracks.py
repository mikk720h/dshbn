"""Several kept tracks in the same language (English + English commentary, two Danish subtitle
tracks, ...): keep them all, keep the first, keep the best one, or ask which.

The choice is made before ripping, from MakeMKV's scan, and stored as track numbers in the
ripped file (HandBrake's numbering: audio 1..n, subtitles 1..n in file order). After the rip the
numbers are checked against the real file; if they don't line up, all tracks are kept.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from discrip.config import LanguagesConfig
from discrip.logsetup import log
from discrip.robot import (AP_AUDIO_CHANNELS, AP_BITRATE, AP_CHANNEL_LAYOUT, AP_CODEC_ID, FLAG_DERIVED,
                           FLAG_SECONDARY_AUDIO, FLAG_VISUALLY_IMPAIRED, UNTAGGED, Stream, Title)
from discrip.selection import predict_tracks
from discrip.verify import Track, norm_lang

KINDS = ("audio", "subtitle")
_LANG_NAMES = {"dan": "Danish", "eng": "English", "swe": "Swedish", "nor": "Norwegian", "ger": "German",
               "fre": "French", "spa": "Spanish", "ita": "Italian", "jpn": "Japanese", "fin": "Finnish",
               "dut": "Dutch", "": "Untagged"}


def lang_name(code: str) -> str:
    """'jpn' -> 'Japanese' (the code itself when the name isn't known)."""
    return _LANG_NAMES.get(norm_lang(code) if code != "und" else "", code)


@dataclass
class TrackGroup:
    """Two or more kept tracks of one kind and language. `numbers` are 1-based within the kind."""
    kind: str                     # audio | subtitle
    lang: str                     # "" = untagged
    forced: bool
    numbers: list[int]
    streams: list[Stream]

    @property
    def label(self) -> str:
        name = _LANG_NAMES.get(self.lang, self.lang)
        what = "forced subtitles" if self.forced else ("audio" if self.kind == "audio" else "subtitles")
        return f"{name} {what}"


@dataclass
class TrackChoice:
    """None for a kind = keep every track of that kind (the preset/language rules decide)."""
    audio: list[int] | None = None
    subtitles: list[int] | None = None
    # languages of all kept tracks per kind, as predicted from the scan (to check the real file)
    expected: dict[str, list[str]] = field(default_factory=dict)
    # "best"/"most"/"dub": subtitle groups still to be decided by counting lines in the ripped file
    by_lines: list[list[int]] = field(default_factory=list)
    first_full: bool = False  # "best": the first track with every line, not the one with the most lines
    signature: str = ""       # the title's track layout (same layout on every disc of a box set)
    forced_extra: dict[int, int] = field(default_factory=dict)   # see fit_forced: {its number in the file: the full track it belongs to}
    decided: str = ""         # "lines" / "timing" / "ask" (worth remembering for the show), "memory", "" (rules)

    def get(self, kind: str) -> list[int] | None:
        return self.audio if kind == "audio" else self.subtitles

    def set(self, kind: str, value: list[int] | None) -> None:
        if kind == "audio":
            self.audio = value
        else:
            self.subtitles = value

    def summary(self) -> str:
        parts = [f"{k} {','.join(map(str, v))}" for k, v in (("audio", self.audio), ("subtitles", self.subtitles))
                 if v is not None]
        return "; ".join(parts) or "all tracks"


AskTracks = Callable[[Title, list[TrackGroup]], "dict[int, list[int]] | None"]


def _lang(s: Stream) -> str:
    return "" if s.untagged else norm_lang(s.lang)


def kept_streams(title: Title, langs: LanguagesConfig) -> dict[str, list[Stream]]:
    """Audio/subtitle tracks the ripped file will have, in file order (a forced subtitle stream
    MakeMKV writes into the track before it is not a track of its own)."""
    out: dict[str, list[Stream]] = {k: [] for k in KINDS}
    for d in predict_tracks(title, langs):
        if d.keep and not d.merged and d.stream.type in out:
            out[d.stream.type].append(d.stream)
    return out


def _align_forced(title: Title, langs: LanguagesConfig, tracks: list[Track]) -> list[tuple[Stream, bool]] | None:
    """The scan's subtitle streams as they are in the ripped file: [(stream, it is a forced one MakeMKV gave
    a track of its own)], or None when the file can't be read in just one way.

    Most discs list a forced stream after every full one, and MakeMKV leaves it out as a track. But when it does
    hold lines it can become a track of its own (Lost season 6: eng, eng, dan, dan for a scan that promises
    eng, eng, dan), which the scan can't tell."""
    scan = [(d.stream, d.merged) for d in predict_tracks(title, langs) if d.keep and d.stream.type == "subtitle"]
    subs = [t for t in tracks if t.type == "subtitle"]
    marked = any(t.forced for t in subs)          # the file says itself which ones are forced

    def ways(i: int, j: int) -> list[list[tuple[Stream, bool]]]:
        if i == len(scan):
            return [[]] if j == len(subs) else []
        stream, merged = scan[i]
        found = ways(i + 1, j) if merged else []
        if len(found) < 2 and j < len(subs) and subs[j].lang == _lang(stream) \
                and (not marked or subs[j].forced == merged or stream.forced and not merged):
            found = found + [[(stream, merged), *rest] for rest in ways(i + 1, j + 1)]
        return found[:2]
    if len(subs) > len(scan):
        return None
    found = ways(0, 0)
    return found[0] if len(found) == 1 else None


def streams_in_file(title: Title, langs: LanguagesConfig, tracks: list[Track] | None) -> dict[str, list[Stream]]:
    """kept_streams, with the forced subtitles that turned out to be tracks of their own in the ripped file."""
    kept = kept_streams(title, langs)
    found = _align_forced(title, langs, tracks) if tracks else None
    if found:
        kept["subtitle"] = [s for s, _ in found]
    return kept


def fit_forced(choice: TrackChoice | None, title: Title, langs: LanguagesConfig,
               tracks: list[Track] | None) -> TrackChoice | None:
    """Forced subtitles that turned out to be tracks of their own in the ripped file (see _align_forced): the
    choice gets the file's numbers, and they are dropped (keep_forced_subtitles = false) or stay with the
    full track they belong to. Anything else that differs is left to check_against_file."""
    found = _align_forced(title, langs, tracks) if tracks else None
    if not found or not any(extra for _, extra in found):
        return choice
    number: dict[int, int] = {}                  # the scan's number -> the file's
    extras: dict[int, int] = {}
    for n, (_, extra) in enumerate(found, 1):
        if extra:
            extras[n] = max(number.values())     # right after the full track of its language
        else:
            number[len(number) + 1] = n
    if choice is None:
        if langs.keep_forced_subtitles:
            return None
        choice = TrackChoice(signature=layout_key(title, langs),
                             expected={"audio": [_lang(s) for s in kept_streams(title, langs)["audio"]]})
    keep = [number[n] for n in (choice.subtitles if choice.subtitles is not None else number)]
    if langs.keep_forced_subtitles:
        keep = sorted(keep + [n for n, full in extras.items() if full in keep])
    choice.by_lines = [[number[n] for n in g] for g in choice.by_lines]
    choice.subtitles = keep if len(keep) < len(found) else None
    choice.expected["subtitle"] = [_lang(s) for s, _ in found]
    choice.forced_extra = extras
    log.info("The ripped file has %d forced subtitle track(s) of its own (%s) the scan didn't tell of: %s",
             len(extras), ", ".join(map(str, extras)),
             "kept with the full one" if langs.keep_forced_subtitles else "dropped (keep_forced_subtitles = false)")
    return choice


def remembered(choice: TrackChoice) -> dict:
    """What a show's memory keeps of a choice: in the scan's numbers, as the next disc is chosen from its scan."""
    subs = choice.subtitles
    if subs is not None and choice.forced_extra:
        subs = [n - sum(1 for e in choice.forced_extra if e < n) for n in subs if n not in choice.forced_extra]
    return {"audio": choice.audio, "subtitles": subs}


def file_layout(choice: TrackChoice | None, title: Title, langs: LanguagesConfig) -> str:
    """layout_key of a ripped file: another one when it has forced tracks of its own, as its numbers differ
    from those of the disc's other files."""
    extra = choice.forced_extra if choice else {}
    return layout_key(title, langs) + ("+" + ",".join(map(str, extra)) if extra else "")


def duplicate_groups(title: Title, langs: LanguagesConfig, kinds=KINDS) -> list[TrackGroup]:
    kept = kept_streams(title, langs)
    groups: list[TrackGroup] = []
    for kind in kinds:
        by_key: dict[tuple[str, bool], TrackGroup] = {}
        for n, s in enumerate(kept[kind], 1):
            forced = kind == "subtitle" and s.forced
            g = by_key.setdefault((_lang(s), forced), TrackGroup(kind, _lang(s), forced, [], []))
            g.numbers.append(n)
            g.streams.append(s)
        groups += [g for g in by_key.values() if len(g.numbers) > 1]
    return groups


# --------------------------------------------------------------------------- "best" track per language

def _audio_format_rank(s: Stream) -> int:
    """4 lossless, 3 high-bitrate lossy, 2 DTS, 1 Dolby Digital, 0 anything else."""
    text = f"{s.codec} {s.attrs.get(AP_CODEC_ID, '')}".upper()
    if any(k in text for k in ("TRUEHD", "DTS-HD MA", "DTSHD MA", "MLP", "LPCM", "A_PCM", "FLAC")):
        return 4
    if any(k in text for k in ("DTS-HD", "DTSHD", "DD+", "E-AC3", "EAC3", "E-AC-3")):
        return 3
    if "DTS" in text:
        return 2
    if any(k in text for k in ("AC3", "AC-3", "DD", "DOLBY")):
        return 1
    return 0


def _channels(s: Stream) -> int:
    n = s.attrs.get(AP_AUDIO_CHANNELS, "")
    if n.isdigit():
        return int(n)
    layout = s.attrs.get(AP_CHANNEL_LAYOUT, "").strip()       # "7.1", "5.1(side)", "stereo", "mono"
    m = re.match(r"(\d+)\.(\d+)", layout)
    if m:
        return int(m.group(1)) + int(m.group(2))
    return {"mono": 1, "stereo": 2}.get(layout.lower(), 0)


def _bitrate(s: Stream) -> float:
    """Bits per second from MakeMKV's text, e.g. "448 Kb/s" or "1.5 Mb/s"."""
    m = re.match(r"\s*([\d.,]+)\s*([kmg]?)", s.attrs.get(AP_BITRATE, ""), re.I)
    if not m:
        return 0.0
    try:
        value = float(m.group(1).replace(",", "."))
    except ValueError:
        return 0.0
    return value * {"": 1, "k": 1e3, "m": 1e6, "g": 1e9}[m.group(2).lower()]


def _is_extra(s: Stream) -> bool:
    """Commentary, audio description, secondary or derived track: not the main one."""
    return s.commentary or bool(s.flags & (FLAG_VISUALLY_IMPAIRED | FLAG_SECONDARY_AUDIO | FLAG_DERIVED))


def best_track(group: TrackGroup) -> int:
    """The number of the best track in a same-language group. Audio: main track, then lossless >
    high-bitrate > DTS > Dolby Digital, then channels, then bitrate. Subtitles: the first track that is
    not a commentary (whether it translates everything only shows in the ripped file: see
    apply_line_counts). Ties go to the track that comes first."""
    def key(item):
        pos, s = item
        if group.kind == "audio":
            return (not _is_extra(s), not s.is_core, _audio_format_rank(s), _channels(s), _bitrate(s), -pos)
        return (not _is_extra(s), -pos)
    pos, _ = max(enumerate(group.streams), key=key)
    return group.numbers[pos]


def is_anime(title: Title, original: str = "") -> bool:
    """Made in Japanese (`original`: TMDB's language, "jpn"); when TMDB can't tell, the disc has Japanese
    audio. Those discs often have an English subtitle with only the signs next to the full one."""
    if original:
        return norm_lang(original) == "jpn"
    return any(s.type == "audio" and not s.untagged and norm_lang(s.lang) == "jpn" for s in title.streams)


def _to_count(group: TrackGroup) -> list[int]:
    """The subtitle tracks of a group that are worth counting: a commentary only when there is nothing else."""
    return [n for n, s in zip(group.numbers, group.streams) if not _is_extra(s)] or list(group.numbers)


def _mode(langs: LanguagesConfig, kind: str) -> str:
    return langs.duplicate_audio if kind == "audio" else langs.duplicate_subtitles


def _signature(title: Title, langs: LanguagesConfig) -> tuple:
    kept = kept_streams(title, langs)
    return tuple((k, s.describe()) for k in KINDS for s in kept[k])


def layout_key(title: Title, langs: LanguagesConfig) -> str:
    """A short key for a title's kept-track layout: equal on every disc of a box set."""
    return hashlib.sha1(repr(_signature(title, langs)).encode()).hexdigest()[:16]


class TrackChooser:
    """Chooses per title; remembers answers per track layout so a series disc asks once.

    `memory` (a series session's track_choices) carries decisions made by counting lines or by
    asking over to later discs of the same show: same layout -> same tracks, nothing asked."""

    def __init__(self, langs: LanguagesConfig, ask: AskTracks | None, memory: dict | None = None,
                 subtitles: list[int] | None = None):
        self.langs, self.ask, self.memory = langs, ask, memory
        self.subtitles = list(subtitles or [])          # picked by hand for this rip (disc check)
        self._answers: dict[tuple, dict[int, list[int]]] = {}
        self._anime = False                             # the title being chosen for (see choose)

    def _from_memory(self, title: Title, key: str) -> TrackChoice | None:
        m = self.memory[key]
        kept = kept_streams(title, self.langs)
        choice = TrackChoice(audio=m.get("audio"), subtitles=m.get("subtitles"),
                             expected={k: [_lang(s) for s in kept[k]] for k in KINDS}, signature=key,
                             decided="memory")
        log.info("Title %d: same tracks as on an earlier disc of this show: keeping %s", title.id, choice.summary())
        return choice if (choice.audio is not None or choice.subtitles is not None) else None

    def _forced_to_drop(self, title: Title) -> set[int]:
        """Forced subtitle numbers to drop: only with keep_forced_subtitles = false, and only where the
        same language also has a full subtitle track."""
        if self.langs.keep_forced_subtitles:
            return set()
        subs = kept_streams(title, self.langs)["subtitle"]
        full = {_lang(s) for s in subs if not s.forced}
        return {n for n, s in enumerate(subs, 1) if s.forced and _lang(s) in full}

    def _counted(self, kind: str) -> bool:
        """Subtitles decided after the rip, from the line counts: always for "most" and "dub", for
        "best" only on anime (counting reads the whole rip, and other discs don't need it)."""
        mode = _mode(self.langs, kind)
        return kind == "subtitle" and (mode in ("most", "dub") or (mode == "best" and self._anime))

    def choose(self, title: Title, original: str = "") -> TrackChoice | None:
        """`original`: the language the film or show was made in ("jpn"), "" when it isn't known."""
        self._anime = is_anime(title, original)
        if self.subtitles:
            return self._with_picked_subtitles(title)
        return self._choose(title)

    def _with_picked_subtitles(self, title: Title) -> TrackChoice | None:
        """Subtitles picked by hand (disc check) override the rules; audio follows the rules."""
        kept = kept_streams(title, self.langs)
        if max(self.subtitles) > len(kept["subtitle"]):
            log.info("Title %d has %d subtitle track(s): the picked %s don't fit, using the rules", title.id,
                     len(kept["subtitle"]), ", ".join(map(str, self.subtitles)))
            return self._choose(title)
        saved, self.memory = self.memory, None           # a hand pick wins over the show's memory
        try:
            choice = self._choose(title)
        finally:
            self.memory = saved
        if choice is None:
            choice = TrackChoice(expected={k: [_lang(s) for s in kept[k]] for k in KINDS},
                                 signature=layout_key(title, self.langs))
        choice.subtitles, choice.by_lines, choice.decided = list(self.subtitles), [], "ask"
        log.info("Title %d: keeping subtitle %s (picked in the disc check)", title.id, ", ".join(map(str, self.subtitles)))
        return choice

    def _choose(self, title: Title) -> TrackChoice | None:
        key = layout_key(title, self.langs)
        if self.memory is not None and key in self.memory:
            return self._from_memory(title, key)
        kinds = [k for k in KINDS if _mode(self.langs, k) != "all"]
        forced_drop = self._forced_to_drop(title)
        groups = duplicate_groups(title, self.langs, kinds) if kinds else []
        # forced groups that are dropped entirely need no choice (and no question)
        groups = [g for g in groups if not (g.kind == "subtitle" and set(g.numbers) <= forced_drop)]
        if not groups and not forced_drop:
            return None
        def first_pick(g):
            mode = _mode(self.langs, g.kind)
            if self._counted(g.kind):
                return _to_count(g)           # decided after the rip, from the line counts
            return [best_track(g)] if mode == "best" else g.numbers[:1]
        picks = {i: first_pick(g) for i, g in enumerate(groups)}      # "best"/"first"/"most" ("ask": default)
        to_ask = [i for i, g in enumerate(groups) if _mode(self.langs, g.kind) == "ask"]
        asked = False
        if to_ask:
            sig = _signature(title, self.langs)
            answer = self._answers.get(sig)
            if answer is None and self.ask:
                asked = [groups[i] for i in to_ask]
                reply = self.ask(title, asked)
                if reply is not None:
                    answer = {to_ask[j]: [n for n in nums if n in asked[j].numbers] or asked[j].numbers[:1]
                              for j, nums in reply.items() if 0 <= j < len(asked)}
                    self._answers[sig] = answer
            if answer is None:
                log.info("Nobody to ask which duplicate tracks to keep: keeping the first of each.")
            else:
                picks.update(answer)
                asked = True
        kept = kept_streams(title, self.langs)
        choice = TrackChoice(expected={k: [_lang(s) for s in kept[k]] for k in KINDS},
                             by_lines=[_to_count(g) for g in groups if self._counted(g.kind) and len(_to_count(g)) > 1],
                             first_full=_mode(self.langs, "subtitle") == "best",
                             signature=key, decided="ask" if asked else "")
        for kind in KINDS:
            drop = {n for i, g in enumerate(groups) if g.kind == kind for n in g.numbers if n not in picks[i]}
            if kind == "subtitle":
                drop |= forced_drop
            if drop:
                choice.set(kind, [n for n in range(1, len(kept[kind]) + 1) if n not in drop])
        for i, g in enumerate(groups):
            dropped = [s.describe() for n, s in zip(g.numbers, g.streams) if n not in picks[i]]
            if dropped:
                log.info("Title %d, %s: keeping track %s, dropping %s", title.id, g.label,
                         ", ".join(map(str, picks[i])), "; ".join(dropped))
        if forced_drop:
            subs = kept["subtitle"]
            log.info("Title %d: dropping forced subtitles (keep_forced_subtitles = false): %s", title.id,
                     "; ".join(subs[n - 1].describe() for n in sorted(forced_drop)))
        if choice.by_lines:
            log.info("Title %d: which subtitle to keep is decided after the rip, by counting their lines (%s)", title.id,
                     "; ".join(f"tracks {', '.join(map(str, g))}" for g in choice.by_lines))
        return choice if (choice.audio is not None or choice.subtitles is not None or choice.by_lines) else None


TINY_SUBTITLE_LINES = 3
FULL_SUBTITLE_SHARE = 0.5     # fewer lines than this share of the fullest track: only signs or a few lines


def apply_line_counts(choice: TrackChoice | None, counts: dict[int, int] | None,
                      timing: dict[int, float] | None = None) -> TrackChoice | None:
    """"most": keep, per group, the subtitle track with the most lines (ties: the first). "best" (anime): the
    first track that translates everything. Anime discs often put a track first that only has the signs,
    or the few lines spoken in English in the Japanese audio. "dub": `timing` (dubmatch scores) picks the
    track that follows the audio when one clearly does; otherwise the line count decides. Whatever the
    timing says, a track with only a few lines never wins over a full one. Without counts (no
    MKVToolNix), the first of each group is kept."""
    from discrip import dubmatch
    if choice is None or not choice.by_lines:
        return choice
    total = len(choice.expected.get("subtitle", []))
    keep = list(choice.subtitles) if choice.subtitles is not None else list(range(1, total + 1))
    if counts:                    # a track with only a disclaimer or a logo: not worth keeping
        tiny = {n for n, c in counts.items() if c <= TINY_SUBTITLE_LINES}
        if tiny and any(n not in tiny for n in keep):
            log.info("Subtitle(s) %s have only %s line(s) (a disclaimer or logo): dropped",
                     ", ".join(map(str, sorted(tiny))), "/".join(str(counts[n]) for n in sorted(tiny)))
            keep = [n for n in keep if n not in tiny]
            choice.by_lines = [[n for n in g if n not in tiny] or g for g in choice.by_lines]
    if counts:
        choice.decided = "lines"
    for group in choice.by_lines:
        full = group
        if counts:
            enough = FULL_SUBTITLE_SHARE * max(counts.get(n, 0) for n in group)
            full = [n for n in group if counts.get(n, 0) >= enough]
        timed = dubmatch.winner(full, timing)
        if timed is not None:
            winner = timed
            choice.decided = "timing"
            log.info("Subtitles %s: %d follows the timing of the audio in its language (scores %s): keeping it",
                     ", ".join(map(str, full)), winner, "/".join(f"{timing[n]:.2f}" for n in full))
        elif counts:
            winner = full[0] if choice.first_full else max(group, key=lambda n: (counts.get(n, 0), -n))
            log.info("Subtitles %s have %s lines: keeping %d", ", ".join(map(str, group)),
                     "/".join(str(counts.get(n, 0)) for n in group), winner)
        else:
            winner = group[0]
            log.info("Could not count subtitle lines: keeping the first of %s", ", ".join(map(str, group)))
        keep = [n for n in keep if n == winner or n not in group]
    keep = [n for n in keep if choice.forced_extra.get(n, n) in keep]      # a forced one goes with its full track
    choice.subtitles = keep if len(keep) < total else None
    choice.by_lines = []
    return choice if (choice.audio is not None or choice.subtitles is not None) else None


def drop_empty_subtitles(choice: TrackChoice | None, counts: dict[int, int] | None) -> TrackChoice | None:
    """Drop subtitle tracks with (next to) nothing in them, as long as a fuller one is kept.
    `counts`: {subtitle number: pictures/lines} for every subtitle track of the file. A DVD may
    label its tracks wrong: One Piece's "English" track holds one picture, its "Japanese" one the
    English subtitles."""
    if not counts:
        return choice
    keep = list(choice.subtitles) if choice is not None and choice.subtitles is not None else sorted(counts)
    empty = [n for n in keep if counts.get(n, TINY_SUBTITLE_LINES + 1) <= TINY_SUBTITLE_LINES]
    if not empty or len(empty) == len(keep):
        return choice
    log.info("Subtitle(s) %s hold only %s picture(s) (empty or a logo): dropped; keeping %s",
             ", ".join(map(str, empty)), "/".join(str(counts[n]) for n in empty),
             ", ".join(f"{n} ({counts.get(n, '?')})" for n in keep if n not in empty))
    choice = choice or TrackChoice()
    choice.subtitles = [n for n in keep if n not in empty]
    return choice


def choose_in_file(info: dict, langs: LanguagesConfig, text_subtitles: bool = False) -> TrackChoice | None:
    """The same rules for a file you added, from what is in it (`info`: mkvmerge -J): your languages, no
    commentary or forced subtitles when Settings says so, and one track per language with "best" or "first".
    "ask", "most" and "dub" keep them all. None: nothing to drop.
    Of two equal subtitles "best" takes the pictures, as on a disc (the text with text_subtitles, for MP4)."""
    from discrip.tracknames import COMMENTARY_RE, SDH_RE
    choice = TrackChoice()
    for kind, name, wanted in (("audio", "audio", langs.audio), ("subtitle", "subtitles", langs.subtitles)):
        rows = []                                # (number, language, commentary, forced, how good)
        for n, t in enumerate([t for t in info.get("tracks") or [] if t.get("type") == name], 1):
            p = t.get("properties") or {}
            label, codec = p.get("track_name") or "", t.get("codec") or ""
            lang = norm_lang(p.get("language") or p.get("language_ietf"))
            lang = "" if lang in UNTAGGED else lang
            if not (lang in wanted if lang else langs.keep_untagged and wanted):
                continue
            commentary = bool(p.get("flag_commentary") or COMMENTARY_RE.search(label))
            forced = kind == "subtitle" and bool(p.get("forced_track") or "forced only" in label.lower())
            if kind == "audio":
                special = bool(p.get("flag_visual_impaired"))
                good = (_audio_format_rank(Stream(0, {AP_CODEC_ID: codec})), p.get("audio_channels") or 0)
            else:
                special = bool(p.get("flag_hearing_impaired") or SDH_RE.search(label))
                picture = any(k in codec.upper() for k in ("PGS", "VOBSUB"))
                good = (picture != text_subtitles,)
            rows.append((n, lang, commentary, forced, (not commentary, not special, *good, -n)))
        keep = list(rows)
        if not langs.keep_commentary:
            plain = {r[1] for r in rows if not r[2]}
            keep = [r for r in keep if not r[2] or (r[1] not in plain if kind == "subtitle" else not plain)]
        if kind == "subtitle" and not langs.keep_forced_subtitles:
            full = {r[1] for r in keep if not r[3]}
            keep = [r for r in keep if not r[3] or r[1] not in full]
        mode = _mode(langs, kind)
        if mode in ("best", "first"):
            one: dict[tuple, tuple] = {}
            for r in keep:
                old = one.setdefault((r[1], r[3]), r)
                if mode == "best" and r[4] > old[4]:
                    one[(r[1], r[3])] = r
            keep = sorted(one.values())
        if len(keep) < len(rows):
            choice.set(kind, [r[0] for r in keep])
    return choice if (choice.audio is not None or choice.subtitles is not None) else None


def _only_tail_missing(actual: list[str], expected: list[str], choice: TrackChoice, kind: str) -> bool:
    """True when the file has the scan's first tracks in the same order, only some at the end are
    missing, and every chosen track (1-based numbers) is among those still there."""
    if not actual or len(actual) >= len(expected) or expected[:len(actual)] != actual:
        return False
    chosen = list(choice.get(kind) or [])
    if kind == "subtitle":
        chosen += [n for group in choice.by_lines for n in group]
    return all(1 <= n <= len(actual) for n in chosen)


def check_against_file(choice: TrackChoice | None, tracks: list[Track] | None) -> TrackChoice | None:
    """Make sure the predicted numbering matches the ripped file; keep everything where it doesn't."""
    if choice is None or tracks is None:
        return choice
    for kind in KINDS:
        if choice.get(kind) is None and not (kind == "subtitle" and choice.by_lines):
            continue
        actual = [t.lang for t in tracks if t.type == kind]
        expected = choice.expected.get(kind) or []
        if actual != expected and _only_tail_missing(actual, expected, choice, kind):
            # a piece cut from a longer title can lose a track that has no data in it (One Piece:
            # the commentary only runs during episode 1); the chosen tracks are all still there
            log.info("The ripped file has %d of the scan's %d %s tracks (the last missing); the chosen "
                     "tracks are all there", len(actual), len(expected), kind)
            continue
        if actual != expected:
            log.warning("The ripped file's %s tracks (%s) don't match the scan (%s): keeping all %s tracks "
                        "instead of choosing.", kind, ",".join(a or "und" for a in actual),
                        ",".join(a or "und" for a in choice.expected.get(kind, [])), kind)
            choice.set(kind, None)
            choice.decided = ""               # don't carry a choice that didn't fit over to other discs
            if kind == "subtitle":
                choice.by_lines = []          # numbers don't fit the file: nothing to count either
    return choice if (choice.audio is not None or choice.subtitles is not None or choice.by_lines) else None
