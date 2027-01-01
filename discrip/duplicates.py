"""Films and episodes that are in Jellyfin twice, told in DiscRip's notes with what can be deleted. You delete it
yourself: DiscRip can't. A note goes away when Jellyfin has the film or episode once, and one you ticked stays away."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from discrip.logsetup import log

TOLD = "duplicates_told.json"            # what has been in the notes, so a note you ticked doesn't come back
SAME_LENGTH = 0.06                       # a film from a PAL DVD is 4% shorter; more than this is another cut
_JUNK = re.compile(r"\b(dvd|dvdrip|blu-?ray|bdrip|bd|remux|\d{3,4}p|[xh]\.?26[45]|hevc|avc|standard cut|copy)\b|\(\d+\)")
_TAGS = re.compile(r"\[[^\]]*(?:id)?[-=][^\]]*\]|\{[^}]*\}")
_PART = re.compile(r"[-._ ](?:part|pt|cd|disc|disk)[-._ ]?(\d+)$", re.I)


def _split(path: str) -> tuple[str, str]:
    folder, _, name = path.replace("\\", "/").rpartition("/")
    return folder, name.rpartition(".")[0] or name


def edition(path: str, names: list[str]) -> str:
    """Which version of the film a file is, from its name: "director's cut", "part1", "" for the plain one."""
    stem = _split(path)[1].casefold()
    year = re.search(r"\((?:19|20)\d\d\)", stem)
    if year:
        stem = stem[year.end():]
    else:
        stem = next((stem[len(n):] for n in sorted((n.casefold() for n in names if n), key=len, reverse=True)
                     if stem.startswith(n)), stem)
    stem = re.sub(r"^\W*\d+\. ", "", _TAGS.sub(" ", stem))             # "1. Standard Cut": its place in the list
    return " ".join(re.findall(r"[^\W_]+", _JUNK.sub(" ", stem)))


def of_film(names: list[str], files: list[dict]) -> dict:
    """{"drop": [paths], "same": [[paths]]} for a film's files [{"path", "kind", "seconds"}]: `drop` are from DVD while
    the same version is there from Blu-ray, `same` are equally good and one is enough. {} when nothing is there twice."""
    groups: dict[str, list[dict]] = {}
    for f in {f["path"]: f for f in files if f["path"]}.values():
        groups.setdefault(edition(f["path"], names), []).append(f)
    drop, same = [], []
    for group in groups.values():
        best = [f for f in group if f["kind"] == "Blu-ray"] or group
        first = best[0]

        def alike(f, first=first):
            a, b = f.get("seconds"), first.get("seconds")
            return not a or not b or abs(a - b) <= SAME_LENGTH * max(a, b)
        drop += [f["path"] for f in group if f not in best and alike(f)]
        twins = [f["path"] for f in best if alike(f)]
        if len(twins) > 1:
            same.append(sorted(twins))
    return {"drop": sorted(drop), "same": same} if drop or same else {}


def of_show(files: list[dict]) -> dict:
    """The same for a show's files [{"path", "kind", "season", "numbers", "coded"}], with "episodes": [[season, number]]
    for `drop`. A file from DVD can only go when every episode in it is there from Blu-ray. A file whose name has no
    episode number ("Blake V5 Character Short") only has Jellyfin's guess at one: its name must be the same too."""
    files = list({f["path"]: f for f in files if f["path"]}.values())
    stems: dict[tuple, list[str]] = {}
    for f in files:
        stems.setdefault((f["season"], tuple(f["numbers"])), []).append(_split(f["path"])[1].casefold())

    def named(f) -> str:
        stem = _split(f["path"])[1].casefold()
        if not f.get("coded"):
            return stem
        # "S9.E23 ∙ Last Forever - Alternative Cut" beside "S9.E23 ∙ Last Forever" is another version of it
        plain = min((s for s in stems[f["season"], tuple(f["numbers"])] if stem.startswith(s + " - ")), key=len, default="")
        return " ".join(re.findall(r"[^\W_]+", _JUNK.sub(" ", stem[len(plain):]))) if plain else ""
    good = {(f["season"], n, named(f)) for f in files if f["kind"] == "Blu-ray" for n in f["numbers"]}
    drop, episodes, left = [], set(), {}
    for f in files:
        mine = {(f["season"], n) for n in f["numbers"]}
        if f["kind"] != "Blu-ray" and {(*e, named(f)) for e in mine} <= good:
            drop.append(f["path"])
            episodes |= mine
            continue
        part = _PART.search(_split(f["path"])[1])
        left.setdefault((f["kind"], f["season"], tuple(f["numbers"]), part[1] if part else "", named(f)), []).append(f["path"])
    same = [sorted(p) for _, p in sorted(left.items()) if len(p) > 1]
    return {"drop": sorted(drop), "same": same, "episodes": sorted(map(list, episodes))} if drop or same else {}


def _some(paths: list[str], most: int = 5) -> str:
    more = f"\n… and {len(paths) - most} more" if len(paths) > most else ""
    return "\n".join(paths[:most]) + more


def note_texts(data: dict, reminded: list = ()) -> list[str]:
    """The notes for the list from Jellyfin. `reminded`: [name, year, tmdb] of films that have a note about their DVD
    version already."""
    from discrip.imdb import same_title
    from discrip.serverfilms import codes
    out = []
    for f in data.get("films", []) + data.get("shows", []):
        twice = f.get("twice")
        if not twice:
            continue
        name = f"{f['name']} ({f['year']})" if f.get("year") else f["name"]
        known = any(t and t == f.get("tmdb") or same_title(n, f["name"]) and y == f.get("year") for n, y, t in reminded)
        if twice["drop"] and not (known and "episodes" not in twice):
            what = f"{name} {codes({tuple(e) for e in twice['episodes']})}" if twice.get("episodes") else name
            files = "this MP4" if len(twice["drop"]) == 1 else f"these {len(twice['drop'])} MP4s"
            out.append(f"You have {what} in Jellyfin both from Blu-ray and from DVD. The DVD version can be deleted "
                       f"({files}):\n{_some(twice['drop'])}")
        if twice["same"]:
            pairs = [" and\n".join(p) for p in twice["same"]]
            out.append(f"You have {name} in Jellyfin more than once, in the same quality. One of these is enough"
                       f"{' for each episode' if 'episodes' in twice and len(pairs) > 1 else ''}:\n{_some(pairs, 3)}")
    return out


def update_notes(state_dir: Path, data: dict) -> None:
    """Bring DiscRip's notes in line with the newest list from Jellyfin."""
    from discrip import notes
    wanted = note_texts(data, [n["film"] for n in notes.load(state_dir) if n.get("film")])
    path = Path(state_dir) / TOLD
    try:
        told = json.loads(path.read_text(encoding="utf-8"))
        told = [t for t in told if isinstance(t, str)] if isinstance(told, list) else []
    except (OSError, ValueError):
        told = []
    for n in notes.load(state_dir):
        if n.get("duplicate") and n["text"] not in wanted:
            log.info("Not there twice any more: %s", n["text"].splitlines()[0])
            notes.remove(state_dir, n["text"])
    for text in wanted:
        if text not in told and not notes.add(state_dir, text, duplicate=True):
            wanted = [t for t in wanted if t != text]                  # couldn't be written: next time
    if wanted != told:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(wanted, indent=1, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            log.debug("what was told about duplicates wasn't kept: %s", exc)
