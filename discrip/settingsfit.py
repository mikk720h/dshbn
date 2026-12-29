"""Two settings that work against each other, and the pair that goes together."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePath, PureWindowsPath


@dataclass
class Clash:
    text: str                     # what goes wrong, in plain words
    offer: str                    # the button: what it is changed to
    change: dict = field(default_factory=dict)       # {(section, key): the value that fits}


def _path(text: str) -> PurePath:
    return PureWindowsPath(text) if "\\" in text or text[1:2] == ":" else PurePath(text)


def _inside(inner: str, outer: str) -> bool:
    return bool(inner and outer) and (_path(inner) == _path(outer) or _path(outer) in _path(inner).parents)


def clashes(get) -> list[Clash]:
    """`get(section, key)` gives a setting's value as the window has it now (None: not there)."""
    out = []
    text = lambda s, k: str(get(s, k) or "").strip()  # noqa: E731
    rip = text("paths", "rip_dir")
    for key, what in (("output_dir", "films'"), ("series_dir", "series'")):
        library = text("paths", key)
        if _inside(rip, library):
            better = str(_path(library).parent / "DiscRip raw")
            out.append(Clash(f"The big raw rips go inside the {what} own folder, so your server shows them as films.",
                             f"Rip to {better}", {("paths", "rip_dir"): better}))
            break
    audio, first = get("languages", "audio") or [], text("languages", "preferred").lower()
    if audio and first and first not in audio:
        out.append(Clash(f"The language that comes first is {first}, but {first} sound isn't among the languages "
                         "that are kept.", f"Keep {first} too", {("languages", "audio"): [first, *audio]}))
    if text("handbrake", "output_ext").lower().lstrip(".") in ("mp4", "m4v"):
        lost = (["Blu-ray subtitles"] if get("languages", "subtitles") else []) + \
               (["Danish track names"] if get("behavior", "danish_track_names") else [])
        if lost:
            out.append(Clash(f"An .mp4 file can't hold {' or '.join(lost)}; an .mkv file can.", "Make .mkv files",
                             {("handbrake", "output_ext"): "mkv"}))
    low, high = get("series", "min_episode_seconds"), get("series", "max_episode_seconds")
    if isinstance(low, int) and isinstance(high, int) and high <= low:
        out.append(Clash("The longest an episode may be is shorter than the shortest, so no title is an episode.",
                         "15 to 90 minutes", {("series", "min_episode_seconds"): 900,
                                              ("series", "max_episode_seconds"): 5400}))
    if text("series", "episode_titles").startswith("imdb") and get("imdb", "enabled") is False:
        out.append(Clash("Episode names come from IMDb, but IMDb's names are switched off.", "Switch IMDb on",
                         {("imdb", "enabled"): True}))
    if get("email", "enabled") and not text("email", "address"):
        out.append(Clash("The e-mail when it's done is on, but there is no address to send it to.",
                         "Switch the e-mail off", {("email", "enabled"): False}))
    begin, end = text("behavior", "quiet_from"), text("behavior", "quiet_to")
    if bool(begin) != bool(end):
        out.append(Clash("Quiet hours need both a start and an end.", f"Quiet from {begin or '22:00'} to {end or '8:00'}",
                         {("behavior", "quiet_from"): begin or "22:00", ("behavior", "quiet_to"): end or "8:00"}))
    return out
