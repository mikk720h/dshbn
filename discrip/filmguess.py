"""A film TheDiscDB doesn't know: how sure is DiscRip of its name, and what could it be otherwise?

Every name comes from a clue (the exact name with the right length, only initials, a Danish title, ...).
Which clue named each disc is kept in name_clues.json, and Wrong film marks that clue as wrong for that
disc. A clue that is too often wrong isn't trusted by itself any more: you're asked, with three guesses."""

from __future__ import annotations

import json
from pathlib import Path

from discrip.logsetup import log

CLUES_FILE = "name_clues.json"
NAME, NO_LENGTH, REGION, INITIALS, LOCAL = "name", "no length", "region", "initials", "local title"
BOX, YOU = "box", "you"          # a film of the box being ripped (filmbox); picked or typed by you
WHAT = {NAME: "the disc's name and the film's length", NO_LENGTH: "the disc's name alone (the film's length isn't known)",
        REGION: "the disc's name without its region letters", INITIALS: "the initials in the disc's name",
        LOCAL: "the film's Danish title", BOX: "the box you're ripping and the film's length"}
UNSURE = (NO_LENGTH,)            # always worth a question
STRONG_WRONG, WEAK_WRONG = 3, 1  # this many corrections before a clue is doubted ...
WRONG_SHARE = 0.2                # ... and at least this share of the names it gave
KEEP_DISCS = 500


class Clues:
    """name_clues.json: {"named": {clue: count}, "wrong": {clue: count}, "discs": {disc key: {clue, name}}}"""

    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / CLUES_FILE

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        return {k: data[k] if isinstance(data.get(k), dict) else {} for k in ("named", "wrong", "discs")}

    def _save(self, data: dict) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as exc:
            log.warning("Couldn't save what was learned about film names: %s", exc)

    def named(self, disc_key: str, clue: str, name: str) -> None:
        """This clue named this disc (counted once a disc)."""
        data = self._load()
        if disc_key not in data["discs"]:
            data["named"][clue] = data["named"].get(clue, 0) + 1
        data["discs"].pop(disc_key, None)
        data["discs"][disc_key] = {"clue": clue, "name": name}
        for old in list(data["discs"])[:-KEEP_DISCS]:
            del data["discs"][old]
        self._save(data)

    def corrected(self, disc_key: str, right_name: str) -> str:
        """You picked another film for this disc: its clue was wrong. Returns the clue ("" when the name
        didn't come from one, or it was the right one after all)."""
        data = self._load()
        disc = data["discs"].get(disc_key)
        if disc and not disc.get("wrong") and disc.get("name") == right_name:
            disc["you"] = True                       # you looked, and it was right
            self._save(data)
            return ""
        if not disc or disc.get("wrong"):
            return ""
        clue = disc["clue"]
        disc["wrong"] = True
        data["wrong"][clue] = data["wrong"].get(clue, 0) + 1
        self._save(data)
        log.info("Learned: %s gave the wrong film (%s, really %s)%s", WHAT.get(clue, clue), disc.get("name"), right_name,
                 "; DiscRip asks next time instead of trusting it" if self.doubted(clue) else "")
        return clue

    def clue(self, disc_key: str) -> str:
        """What named this disc the last time; "you" when you picked or confirmed the name; "" = not known."""
        disc = self._load()["discs"].get(disc_key) or {}
        return YOU if disc.get("you") or disc.get("wrong") else disc.get("clue", "")

    def doubted(self, clue: str) -> bool:
        data = self._load()
        wrong, named = data["wrong"].get(clue, 0), max(1, data["named"].get(clue, 0))
        return wrong >= (STRONG_WRONG if clue == NAME else WEAK_WRONG) and wrong / named >= WRONG_SHARE


def why_ask(clues: Clues, found) -> str:
    """Why the name needs your eyes ("" = sure enough)."""
    if found is None:
        return "No film was found that has this name and this length."
    if found.clue in UNSURE:
        return f"The name comes from {WHAT[found.clue]}."
    if clues.doubted(found.clue):
        return f"The name comes from {WHAT.get(found.clue, found.clue)}, which has been wrong before."
    return ""


def guesses(cfg, label: str, duration: int | None, found=None, limit: int = 3, fetch=None,
            box=()) -> list[dict]:
    """Up to three films the disc could be, best first: DiscRip's own answer, then what TMDB finds for the
    disc's name (and for the name without its last words), and `box`, the films of the box you're ripping that
    are this long (filmbox); the ones whose length fits before the others.
    Entries as pipeline.film_candidates gives them, plus "minutes"."""
    from discrip import imdb, lookup, series
    from discrip.naming import clean_label
    langs = lookup._langs(cfg)
    out: list[dict] = []

    def add(c):
        same = [o for o in out if (c.get("id") and o.get("id") == c["id"])
                or (imdb.key(o["name"]) == imdb.key(c["name"]) and o.get("year") == c.get("year"))]
        if not same:
            out.append(c)
    if found is not None:
        hits = series.tmdb_candidates(cfg.tmdb.api_key, "movie", found.name, fetch, limit=8, langs=langs)
        mine = next((c for c in hits if c["year"] == found.year and imdb.key(found.name) in
                     (imdb.key(c["name"]), imdb.key(c["original"]))), None)
        add({**(mine or {"id": None, "name": found.name, "year": found.year, "original": "", "poster_path": "",
                         "overview": ""}), "name": found.name, "minutes": found.minutes, "mark": "now"})
    for f in box:
        add({"original": "", "overview": "", **f})
    words = clean_label(label).split()
    queries = [" ".join(words[:n]) for n in range(len(words), 0, -1)][:3]
    queries[1:1] = imdb.other_numbers(" ".join(words))[:2]        # 'Rocky 2' is Rocky II
    for q in dict.fromkeys(q for q in (*queries, *series.show_variants(label)[1:]) if len(q) > 2):
        for c in series.tmdb_candidates(cfg.tmdb.api_key, "movie", q, fetch, limit=5, langs=langs):
            add(c)
        if len(out) >= 6:
            break
    if not out and cfg.imdb.enabled:
        for q in queries:
            for t in imdb.search(cfg.cache_dir, q, "movie")[:5]:
                add({"id": None, "name": t.title, "year": t.year, "original": "", "poster_path": "", "overview": "",
                     "minutes": t.minutes, "imdb": t.imdb_id})
    out = out[:8]
    for c in out:
        if c.get("minutes") is None and c.get("id"):
            c["minutes"] = lookup.tmdb_minutes(cfg.tmdb.api_key, c["id"], fetch)
    order = {True: 0, None: 1, False: 2}
    ranked = sorted(out, key=lambda c: (c.get("mark") != "now", order[lookup.fits(c.get("minutes"), duration)]))
    return ranked[:limit]


def settle(cfg, ui, sc, found, duration: int | None, disc_key: str, fetch=None):
    """The film's name: `found` when it is sure enough; else you're asked with three guesses side by side.
    Nobody to ask (Watch), or no answer: `found` as it is. Remembers which clue named the disc."""
    from discrip.lookup import Found
    clues = Clues(cfg.state_dir)
    why = why_ask(clues, found)
    box = ()
    if why and not clues.doubted(BOX):               # a film of the box you're ripping? Then no question is needed
        from discrip import filmbox
        film, box, box_name = filmbox.find(cfg, sc.label, duration, disc_key, found)
        if film is not None:
            log.info("%s (%s) is the film of the %s that fits this disc; not right? Wrong film? picks another",
                     film["name"], film["year"], box_name)
            clues.named(disc_key, BOX, film["name"])
            return Found(film["name"], film["year"], "movie", film["minutes"], "TMDB", clue=BOX)
    answer = ui.ask_film(sc.label, duration, why,
                         lambda: guesses(cfg, sc.label, duration, found, fetch=fetch, box=box)) \
        if why and (cfg.tmdb.api_key or cfg.imdb.enabled) else None
    if found is not None:
        clues.named(disc_key, found.clue, found.name)
    if not answer:
        if why and found is not None:
            log.info("%s %s (%s) is used; not right? Wrong film? picks another", why, found.name, found.year or "?")
        return found
    log.info("You picked %s (%s)", answer["name"], answer.get("year") or "year unknown")
    if found is not None:
        clues.corrected(disc_key, answer["name"])
    else:
        clues.named(disc_key, YOU, answer["name"])
    return Found(answer["name"], answer.get("year"), "movie", answer.get("minutes"), "you", clue=YOU)
