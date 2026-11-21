"""Several kept tracks in the same language (English + English commentary, two Danish subtitle
tracks, ...): keep them all, keep the first, or ask which.

The choice is made before ripping, from MakeMKV's scan, and stored as track numbers in the
ripped file (HandBrake's numbering: audio 1..n, subtitles 1..n in file order). After the rip the
numbers are checked against the real file; if they don't line up, all tracks are kept.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from discrip.config import LanguagesConfig
from discrip.logsetup import log
from discrip.robot import Stream, Title
from discrip.selection import predict_tracks
from discrip.verify import Track, norm_lang

KINDS = ("audio", "subtitle")
_LANG_NAMES = {"dan": "Danish", "eng": "English", "swe": "Swedish", "nor": "Norwegian", "ger": "German",
               "fre": "French", "spa": "Spanish", "ita": "Italian", "jpn": "Japanese", "fin": "Finnish",
               "dut": "Dutch", "": "Untagged"}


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
    """Audio/subtitle streams that survive the MakeMKV rule, in file order."""
    out: dict[str, list[Stream]] = {k: [] for k in KINDS}
    for d in predict_tracks(title, langs):
        if d.keep and d.stream.type in out:
            out[d.stream.type].append(d.stream)
    return out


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


def _mode(langs: LanguagesConfig, kind: str) -> str:
    return langs.duplicate_audio if kind == "audio" else langs.duplicate_subtitles


def _signature(title: Title, langs: LanguagesConfig) -> tuple:
    kept = kept_streams(title, langs)
    return tuple((k, s.describe()) for k in KINDS for s in kept[k])


class TrackChooser:
    """Chooses per title; remembers answers per track layout so a series disc asks once."""

    def __init__(self, langs: LanguagesConfig, ask: AskTracks | None):
        self.langs, self.ask = langs, ask
        self._answers: dict[tuple, dict[int, list[int]]] = {}

    def choose(self, title: Title) -> TrackChoice | None:
        kinds = [k for k in KINDS if _mode(self.langs, k) != "all"]
        if not kinds:
            return None
        groups = duplicate_groups(title, self.langs, kinds)
        if not groups:
            return None
        picks = {i: g.numbers[:1] for i, g in enumerate(groups)}      # "first"
        to_ask = [i for i, g in enumerate(groups) if _mode(self.langs, g.kind) == "ask"]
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
        kept = kept_streams(title, self.langs)
        choice = TrackChoice(expected={k: [_lang(s) for s in kept[k]] for k in KINDS})
        for kind in KINDS:
            drop = {n for i, g in enumerate(groups) if g.kind == kind for n in g.numbers if n not in picks[i]}
            if drop:
                choice.set(kind, [n for n in range(1, len(kept[kind]) + 1) if n not in drop])
        for i, g in enumerate(groups):
            dropped = [s.describe() for n, s in zip(g.numbers, g.streams) if n not in picks[i]]
            if dropped:
                log.info("Title %d, %s: keeping track %s, dropping %s", title.id, g.label,
                         ", ".join(map(str, picks[i])), "; ".join(dropped))
        return choice if (choice.audio is not None or choice.subtitles is not None) else None


def check_against_file(choice: TrackChoice | None, tracks: list[Track] | None) -> TrackChoice | None:
    """Make sure the predicted numbering matches the ripped file; keep everything where it doesn't."""
    if choice is None or tracks is None:
        return choice
    for kind in KINDS:
        if choice.get(kind) is None:
            continue
        actual = [t.lang for t in tracks if t.type == kind]
        if actual != choice.expected.get(kind):
            log.warning("The ripped file's %s tracks (%s) don't match the scan (%s): keeping all %s tracks "
                        "instead of choosing.", kind, ",".join(a or "und" for a in actual),
                        ",".join(a or "und" for a in choice.expected.get(kind, [])), kind)
            choice.set(kind, None)
    return choice if (choice.audio is not None or choice.subtitles is not None) else None
