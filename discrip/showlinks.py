"""Films that belong in a show: which of yours do, what you answered, and the link on your server.

DiscRip only remembers the place (show_films.json) until both the film and the show are in your server's folders. When
you press the button, the show's folder there gets the film's file under a second name: a hard link, which takes no
space. A link made before the files are moved would become a second full file, so none is made before, and when a link
can't be made it is never a copy instead."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

from discrip import imdb, series
from discrip.logsetup import log
from discrip.naming import long_path, safe_name, strip_id
from discrip.showfilm import AFTER, FIRST_NUMBER, MARK, SEASON, START, Place, nfo_text

FILE = "show_films.json"
VIDEO = {".mkv", ".mp4", ".m4v"}
SUBTITLES = {".srt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".vtt"}
BIG = 100 * 1024 ** 2              # smaller files are never looked at as copies of a film
BLOCK = 4 * 1024 ** 2
DIRECTLY = 5                       # years: a film this soon after a season came "right after" it
VOTES = 20                         # a film TMDB's users hardly know isn't asked about
_lock = threading.RLock()

ANIMATION, DOCUMENTARY = 16, 99    # TMDB's numbers for the genres
SHORT = 40                         # minutes: less is a short or a making-of, not a film
RECAP = re.compile(r"\bvolume \d|\bspecial edition\b|\blego\b", re.I)     # the show's own episodes again, or a toy's
MANY = 4                           # a show with so many films: each is a story of its own (Justice League)

# The same people in a film don't make it a part of the show: it must carry the show on, or add something to it, and fit in
# its time. That can only be judged. Those judged to be, which go into the show without a question:
# (film, its year, show, the show's year, where, season, its TMDB number when its name isn't enough)
KNOWN = (
    ("Battlestar Galactica", 2003, "Battlestar Galactica", 2004, START, 1),              # the miniseries it begins with
    ("Serenity", 2005, "Firefly", 2002, SEASON, 1),
    ("24: Redemption", 2008, "24", 2001, SEASON, 6),
    ("Battlestar Galactica: Razor", 2007, "Battlestar Galactica", 2004, SEASON, 3),
    ("Battlestar Galactica: The Plan", 2009, "Battlestar Galactica", 2004, SEASON, 4),
    ("Neon Genesis Evangelion: The End of Evangelion", 1997, "Neon Genesis Evangelion", 1995, SEASON, 1),
    ("The End of Evangelion", 1997, "Neon Genesis Evangelion", 1995, SEASON, 1),
    ("The X-Files", 1998, "The X-Files", 1993, SEASON, 5),
    ("The X-Files: Fight the Future", 1998, "The X-Files", 1993, SEASON, 5),
    ("Twin Peaks: Fire Walk with Me", 1992, "Twin Peaks", 1990, SEASON, 2),
    ("Teen Titans: Trouble in Tokyo", 2006, "Teen Titans", 2003, SEASON, 5),
    ("Star Wars: The Clone Wars", 2008, "Star Wars: The Clone Wars", 2008, START, 1),
    ("Sex and the City", 2008, "Sex and the City", 1998, SEASON, 6),
    ("The Inbetweeners Movie", 2011, "The Inbetweeners", 2008, SEASON, 3),
    ("Batman Beyond: Return of the Joker", 2000, "Batman Beyond", 1999, SEASON, 3),
    ("The Thorn Birds: The Missing Years", 1996, "The Thorn Birds", 1983, SEASON, 1),
    ("Prescription: Murder", 1968, "Columbo", 1968, START, 1),
    ("Ransom for a Dead Man", 1971, "Columbo", 1968, START, 1),
    ("El Camino: A Breaking Bad Movie", 2019, "Breaking Bad", 2008, SEASON, 5),
    ("Deadwood: The Movie", 2019, "Deadwood", 2004, SEASON, 3),
    ("Veronica Mars", 2014, "Veronica Mars", 2004, SEASON, 3),
    # they go on with the same people's lives after the last season
    ("The X-Files: I Want to Believe", 2008, "The X-Files", 1993, SEASON, 9),
    ("Sex and the City 2", 2010, "Sex and the City", 1998, SEASON, 6),
    ("The Inbetweeners 2", 2014, "The Inbetweeners", 2008, SEASON, 3),
    ("Downton Abbey", 2019, "Downton Abbey", 2010, SEASON, 6),
    ("Downton Abbey: A New Era", 2022, "Downton Abbey", 2010, SEASON, 6),
    ("Downton Abbey: The Grand Finale", 2025, "Downton Abbey", 2010, SEASON, 6),
    # a story of their own that adds something, with the show's people in the show's time
    ("Batman: Mask of the Phantasm", 1993, "Batman: The Animated Series", 1992, SEASON, 1),
    ("Batman & Mr. Freeze: SubZero", 1998, "Batman: The Animated Series", 1992, SEASON, 4),
    ("Batman: Mystery of the Batwoman", 2003, "The New Batman Adventures", 1997, SEASON, 2),
    ("Oskar og Josefine", 2005, "Jesus & Josefine", 2003, SEASON, 1),
    ("Doctor Who", 1996, "Doctor Who", 1963, SEASON, 26),
    ("Doctor Who: The Movie", 1996, "Doctor Who", 1963, SEASON, 26),
    ("Ballade på Christianshavn", 1971, "Huset på Christianshavn", 1970, None, 0, 52549),
    ("Guldhornene", 2007, "Jul i Valhal", 2005, SEASON, 1, 25173),
    ("Pyrus på pletten", 2000, "Pyrus: Alletiders julemand", 1997, SEASON, 1),
    ("Sherlock: Many Happy Returns", 2013, "Sherlock", 2010, SEASON, 2),
    ("Sherlock: The Abominable Bride", 2016, "Sherlock", 2010, SEASON, 3),
    ("Those Who Kill - Shadow of the Past", 2012, "Den som dræber", 2011, SEASON, 1),
    *((f"Star Trek: {name}", year, "Star Trek: The Next Generation", 1987, SEASON, 7)
      for name, year in (("Generations", 1994), ("First Contact", 1996), ("Insurrection", 1998), ("Nemesis", 2002))),
    ("Daria: Is It Fall Yet?", 2000, "Daria", 1997, SEASON, 4),
    ("Daria: Is It College Yet?", 2002, "Daria", 1997, SEASON, 5),
)
# ... and those of the show where you may think either way: you are asked. Without a place, it goes by the day it came out.
# One of a show you don't have isn't offered for another: Dragon Ball Super's aren't Dragon Ball Z's.
MAYBE = (
    ("Blackadder's Christmas Carol", 1988, "Blackadder the Third", 1987, SEASON, 1),
    ("Blackadder: The Cavalier Years", 1988, "Blackadder the Third", 1987, SEASON, 1),
    ("Blackadder: Back & Forth", 1999, "Blackadder Goes Forth", 1989, SEASON, 1, 194113),
    ("Red vs. Blue: Restoration", 2024, "Red vs. Blue", 2003, None, 0, 1266068),
    ("A Parks and Recreation Special", 2020, "Parks and Recreation", 2009, SEASON, 7),
    ("Justice League x RWBY: Super Heroes & Huntsmen, Part One", 2023, "RWBY", 2012, SEASON, 9),
    ("Justice League x RWBY: Super Heroes & Huntsmen, Part Two", 2023, "RWBY", 2012, SEASON, 9),
    ("Roots: The Gift", 1988, "Roots", 1977, SEASON, 1, 88655),
    ("Mater and the Ghostlight", 2006, "Mater's Tall Tales", 2006, START, 1),
    ("Dragon Ball: Sleeping Princess in Devil's Castle", 1987, "Dragon Ball", 1986, None, 0, 39145),
    ("Dragon Ball GT: A Hero's Legacy", 1997, "Dragon Ball GT", 1996, None, 0),
    ("Dragon Ball Super: Broly", 2018, "Dragon Ball Super", 2015, None, 0, 503314),
    ("Dragon Ball Super: Super Hero", 2022, "Dragon Ball Super", 2015, None, 0),
    *((f"Code Geass: Akito the Exiled {n}: {name}", year, "Code Geass: Lelouch of the Rebellion", 2006, SEASON, 2, tmdb)
      for n, name, year, tmdb in ((1, "The Wyvern Arrives", 2012, 185526), (2, "The Wyvern Divided", 2013, 212161),
                                  (3, "The Brightness Falls", 2015, 347200), (4, "From the Memories of Hatred", 2015, 347187),
                                  (5, "To Beloved Ones", 2016, 372751))),
    *((f"Star Trek: {name}", year, show, 1966, SEASON, 3) for show in ("Star Trek", "Star Trek: The Original Series")
      for name, year in (("The Motion Picture", 1979), ("The Wrath of Khan", 1982), ("The Search for Spock", 1984),
                         ("The Voyage Home", 1986), ("The Final Frontier", 1989), ("The Undiscovered Country", 1991))),
)
# ... and those that are quite their own thing or don't fit in the show's time: never offered. Avatar is about Aang at twelve, and
# the grown-up Aang would spoil its ending.
OWN = (
    *((name, year, "Jackass", 2000, None, 0) for name, year in (("Jackass: The Movie", 2002), ("Jackass Number Two", 2006),
                                                                 ("Jackass 2.5", 2007), ("Jackass 3D", 2010))),
    ("Battlestar Galactica: Blood & Chrome", 2012, "Battlestar Galactica", 2004, SEASON, 4, 257368),
    ("Rejseholdet: Det første mord", 2025, "Rejseholdet", 2000, SEASON, 4, 1387190),
    ("Avatar Aang: The Last Airbender", 2026, "Avatar: The Last Airbender", 2005, SEASON, 3),
    ("The Legend of Aang: The Last Airbender", 2026, "Avatar: The Last Airbender", 2005, SEASON, 3),
    ("Hercules and Xena - The Animated Movie: The Battle for Mount Olympus", 1998, "Xena: Warrior Princess", 1995, None, 0),
)
BOTH = KNOWN + MAYBE + OWN
ROMAN = {"ii", "iii", "iv", "v", "vi"}


# --------------------------------------------------------------------------- what you answered

def load(state_dir) -> list[dict]:
    """[{"film", "year", "show", "show_year", "place": {…} or None for "not in the show", "at": when}]"""
    return [a for a in _every(state_dir) if not a.get("gone")]


def _every(state_dir) -> list[dict]:
    """Those you took back too ("gone"), so that another PC doesn't bring them again."""
    try:
        data = json.loads((Path(state_dir) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return _sound(data)


def _sound(data) -> list[dict]:
    return [a for a in data if isinstance(a, dict) and isinstance(a.get("film"), str) and isinstance(a.get("show"), str)
            and a["film"] and a["show"] and (a.get("gone") or _a_place(a.get("place")))] if isinstance(data, list) else []


def _a_place(place) -> bool:
    try:
        return place is None or bool(Place(**place))
    except TypeError:
        return False


def _save(state_dir, answers: list[dict]) -> None:
    path = Path(state_dir) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(answers, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _pair(film: str, year, show: str) -> tuple:
    return " ".join(_plain(film)), year, " ".join(words(show))


def _about(answer: dict) -> tuple:
    return _pair(answer["film"], answer.get("year"), answer["show"])


def remember(state_dir, film: str, year: int | None, show: str, place: Place | None, show_year: int | None = None,
             **more) -> None:
    """Your answer for a film and a show: its place, or None for "not in the show". `more`: their TMDB numbers ("tmdb",
    "show_tmdb"), and "itself" when DiscRip chose the place. Raises OSError."""
    with _lock:
        mine = _pair(film, year, show)
        every = _every(state_dir)
        was = next((a for a in every if _about(a) == mine), {})
        kept = {k: was[k] for k in ("tmdb", "show_tmdb", "linked") if was.get(k)}
        _save(state_dir, [a for a in every if _about(a) != mine] + [
            {"film": film, "year": year, "show": show, "show_year": show_year, **kept, **{k: v for k, v in more.items() if v},
             "place": asdict(place) if place else None, "at": time.time()}])


def title_of(answer: dict) -> str:
    return answer["film"] + (f" ({answer['year']})" if answer.get("year") else "")


def to_do(state_dir) -> list[dict]:
    """The answers the button has something to do for: those not linked in the place they have now, and links to take out."""
    return [a for a in load(state_dir) if a["place"] != a.get("linked") and not left_alone(a["show"])]


def _linked(state_dir, answer: dict) -> None:
    """This answer is carried out on the server."""
    with _lock:
        every = _every(state_dir)
        for a in every:
            if _about(a) == _about(answer) and not a.get("gone") and a["place"] == answer["place"]:
                a["linked"], a["at"] = a["place"], time.time()
        _save(state_dir, every)


def forget(state_dir, film: str, year: int | None, show: str) -> None:
    with _lock:
        old = _every(state_dir)
        left = [a for a in old if _about(a) != _pair(film, year, show)]
        if len(left) != len(old):
            _save(state_dir, [*left, {"film": film, "year": year, "show": show, "gone": True, "at": time.time()}])


def merged(mine: list[dict], theirs: list[dict]) -> list[dict]:
    """The answers of two PCs: the newest for each film and show, but one you gave goes before a place DiscRip chose."""
    out = {_about(a): a for a in mine}
    for a in theirs:
        have = out.get(_about(a))
        if have is None:
            out[_about(a)] = a
            continue
        old, new = (have, a) if (not a.get("itself"), a.get("at") or 0) > (not have.get("itself"), have.get("at") or 0) else (a, have)
        if old.get("linked") and "linked" not in new and not new.get("gone"):
            new = {**new, "linked": old["linked"]}           # the link on the server is there, whoever made it
        out[_about(a)] = new
    return list(out.values())


def _of_server(state_dir, server: str) -> None:
    """The answers belong to one Jellyfin and your user there: with another one, those of the first are put aside until it is back."""
    note, path = Path(state_dir) / "show_films_server.txt", Path(state_dir) / FILE
    try:
        was = note.read_text(encoding="utf-8").strip()
    except OSError:
        was = ""
    if not server or server == was:
        return

    def aside(of):
        return path.with_name(f"show_films-{re.sub(r'[^0-9A-Za-z]', '', of)}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    if was:
        if path.exists():
            os.replace(path, aside(was))
        if aside(server).exists():
            os.replace(aside(server), path)
    note.write_text(server, encoding="utf-8")


def share(cfg) -> str:
    """Get the answers you gave on another PC, and keep yours on your Jellyfin server for it. Gives what went wrong ("" for
    nothing): then they wait here until the next time."""
    from discrip import jellyfin
    if not jellyfin.is_on(cfg):
        return ""

    def merge(theirs, server):
        theirs = _sound(theirs)
        with _lock:
            _of_server(cfg.state_dir, server)
            mine = _every(cfg.state_dir)
            every = merged(mine, theirs)
            if every != mine:
                _save(cfg.state_dir, every)
        return every if merged(theirs, every) != theirs else None
    try:
        jellyfin.share(cfg, merge)
    except (jellyfin.JellyfinError, OSError) as exc:
        log.info("Your answers in Movies in shows aren't on your Jellyfin server yet: %s", exc)
        return str(exc)
    return ""


_sending = threading.Lock()
_more = threading.Event()


def share_soon(cfg, wait: float = 2.0) -> None:
    """In the background, and once for answers given right after each other."""
    from discrip import jellyfin
    if not jellyfin.is_on(cfg):
        return
    _more.set()

    def run():
        while _more.is_set() and _sending.acquire(blocking=False):
            try:
                time.sleep(wait)
                _more.clear()
                share(cfg)
            finally:
                _sending.release()
    threading.Thread(target=run, name="share-answers", daemon=True).start()


# --------------------------------------------------------------------------- which films belong to which show

def words(name: str) -> list[str]:
    return list(_words(name))


@lru_cache(20000)                      # asked for every film and show over and over
def _words(name: str) -> tuple:
    plain = unicodedata.normalize("NFKD", strip_id(name).casefold().replace("&", " and "))
    plain = "".join(c for c in plain if not unicodedata.combining(c)).replace("'", "").replace("’", "")
    found = ["and" if w == "og" else w for w in re.findall(r"\w+", plain)]
    return tuple(found[1:] if found[:1] == ["the"] and len(found) > 1 else found)


@lru_cache(20000)
def _plain(name: str) -> tuple:
    """Star Trek II: The Wrath of Khan is also called Star Trek: The Wrath of Khan (the year tells sequels apart)."""
    return tuple(w for w in words(name) if w not in ROMAN)


def left_alone(name: str) -> bool:
    """A show put in an order of your own ("chronological order") is never offered and never touched."""
    return "chronological" in name.casefold()


def _names(item: dict) -> list[str]:
    return [n for n in (item["name"], item.get("original")) if n]


def _by_name(show: str, film: str) -> int:
    """How many words of the film's name are the show's name (0: it isn't one of the show's, by its name)."""
    s, f = _words(show), _words(film)
    if not s or len(s) > len(f):
        return 0
    if len(s) > 1:
        return len(s) if any(f[i:i + len(s)] == s for i in range(len(f) - len(s) + 1)) else 0
    if f[0] != s[0]:                                     # one word: "24: Redemption", not "24 Hour Party People"
        return 0
    rest = re.sub(r"^\W*(the\s+)?\w+", "", film.strip(), count=1, flags=re.I)
    return 1 if len(f) == 1 or f[1] in ("movie", "film") or len(f) == 2 and f[1].isdigit() \
        or re.match(r"\s*[:∙]|\s+[-–]\s", rest) else 0


PART = re.compile(r"[\s,:∙-]*(?:\(\s*(?:part\s*)?(?:\d|i{1,3}|iv)\s*\)|\bpart\s+(?:\d|i{1,3}|iv|one|two|three|four))\s*$", re.I)


def _an_own_episode(film: dict, show: dict, length: float = 0, specials: bool = True) -> tuple[str, bool]:
    """(the episode that is the film, "S4.E14", or "", whether that is certain): Daria's Is It Fall Yet? is in season 4 on
    some discs, in one piece or in parts. By its title, and its length where that is known: Serenity is also the name of
    an episode of Firefly. An episode as long as the film under another name isn't certain."""
    length = film.get("seconds") or length
    title = [words("x " + n)[1:] for n in _names(film)]
    each = [(tuple(map(int, code.split("."))), *about) for code, about in (show.get("each") or {}).items()
            if specials or not code.startswith("0.")]
    called = []
    for code, names, seconds in sorted(each):
        for n in names.split(" | "):
            n = words("x " + PART.sub("", n))[1:]
            if n and n not in (["movie"], ["the", "movie"]) and any(t[-len(n):] == n for t in title) and (len(n) > 1 or n in title):
                called.append((code, seconds, len(n)))
                break

    def text(code):
        return f"S{code[0]}.E{code[1]}"
    if called:
        whole = sum(s for _, s, _ in called)
        if length and all(s for _, s, _ in called):
            if .85 <= whole / length <= 1.15 or any(.85 <= s / length <= 1.15 for _, s, _ in called):
                return text(called[0][0]), True
        elif max(n for *_, n in called) > 1:
            return text(called[0][0]), False
    for code, _, seconds in sorted(each):
        others = sorted(s for c, _, s in each if c[0] == code[0] and s)
        if length and seconds >= 40 * 60 and abs(seconds / length - 1) <= .05 and seconds > 1.5 * others[len(others) // 2]:
            return text(code), False
    return "", False


NAMELESS = re.compile(r"(?:(?:episode|afsnit|part|del|chapter)\s*)?\d*", re.I)


def _counted(listed: dict) -> dict:
    return {s["season_number"]: s.get("episode_count") or 0 for s in listed.get("seasons") or [] if s.get("season_number")}


def _by_imdb(film: dict, show: dict, listed: dict, imdb_has: dict) -> str:
    """The episode IMDb has the film as, when you have that episode too: Daria's Is It Fall Yet? is S4.E14 there. Only one
    TMDB doesn't count: Firefly has an ordinary episode with the film's name."""
    counted, title = _counted(listed), [words("x " + n)[1:] for n in _names(film)]
    for (season, number), names in sorted(imdb_has.items()):
        if season and counted.get(season) and not 0 < number <= counted[season] and str(number) in (show.get("seasons") or {}).get(str(season), {}):
            for n in names:
                n = words("x " + PART.sub("", n))[1:]
                if n and any(t[-len(n):] == n for t in title) and (len(n) > 1 or n in title):
                    return f"S{season}.E{number}"
    return ""


def _more_than_tmdb(film: dict, show: dict, place: Place, listed: dict, length: float = 0, imdb_has: dict | None = None) -> str:
    """The first episode you have more of than TMDB knows, in the season the film goes last in or a next one TMDB doesn't
    have ("S4.E14"), when that may be the film, whole or in parts: Daria's films are also the last episodes of their seasons. Not when those
    episodes have titles of their own and aren't as long as the film together, nor those IMDb has under other names."""
    counted = _counted(listed)
    length, each = film.get("seconds") or length, show.get("each") or {}
    after = [place.season + 1] if place.season + 1 not in counted else []
    for season in (*after, place.season) if counted and place.where == SEASON else ():
        have = sorted(int(n) for n in (show.get("seasons") or {}).get(str(season)) or {})
        more = [n for n in have if not 0 < n <= counted.get(season, 0) and (season, n) not in (imdb_has or {})]
        if not more or len(have) <= counted.get(season, 0):
            continue
        about = [each.get(f"{season}.{n}") or ["", 0] for n in more]
        titled = all(a[0] and not all(NAMELESS.fullmatch(x.strip()) for x in a[0].split(" | ")) for a in about)
        whole = sum(a[1] for a in about)
        if not titled or not each or length and all(a[1] for a in about) and .85 <= whole / length <= 1.15 and len(more) <= 4:
            return f"S{season}.E{more[0]}"
    return ""


TIME = re.compile(r"\byears? (?:after|before|later|earlier)\b|\b(?:decades?|centur(?:y|ies)) (?:after|before|later|earlier)\b", re.I)
AT_ONCE = re.compile(r"\W*(?:[\w-]+\W+){1,3}?(?:years?|decades?|centur(?:y|ies)) (?:after|before|later|earlier)\b(?! (?:his|her|their)\b)", re.I)
YOUNG = re.compile(r"\byoung(?:er)?((?:\W+\w+){1,3})")


def _says(film: dict, show: dict, asked: dict) -> str:
    """What TMDB says that helps you choose: its summary when that tells of another time, or that it is one of the show's
    specials. Only a help: Serenity isn't listed, and Avatar Aang's summary doesn't say that he is grown up."""
    text = asked.get(f"movie/{film.get('tmdb')}", {}).get("overview") or ""
    people = {w for c in asked.get(f"tv/{show.get('tmdb')}/aggregate_credits", {}).get("cast") or [] for x in c.get("roles") or []
              if (x.get("episode_count") or 0) >= 3 for w in re.findall(r"\b[A-Z]\w{3,}", x.get("character") or "")} - {"Self", "Voice", "Young"}

    def tells(sentence: str) -> bool:                    # of the show's people, not of a villain who died fifty years ago
        who = YOUNG.search(sentence)
        return bool(AT_ONCE.match(sentence) or TIME.search(sentence) and people & set(re.findall(r"\w+", sentence))
                    or who and people & set(re.findall(r"\w+", who[1])))
    told = next((s.strip() for s in re.split(r"(?<=[a-z0-9)][.!?])\s+", text) if tells(s)), "")
    if told:
        return f"The summary says: “{told if len(told) <= 160 else told[:157].rstrip() + '…'}”"
    title = {tuple(words(n)) for n in _names(film)}
    for e in asked.get(f"tv/{show.get('tmdb')}/season/0", {}).get("episodes") or []:
        name = tuple(words(e.get("name") or ""))
        if name and (name in title or len(name) > 1 and any(t[-len(name):] == name for t in title)):
            return "TMDB lists it as one of the show's specials."
    return ""


def _starts_with(show: dict, film: dict) -> bool:
    """A show of one word, and the film's name only begins with it: Jackass Number Two, but also Lost in Translation. Two
    of its actors must tell which."""
    return any(len(words(a)) == 1 and words(b)[:1] == words(a) and not _by_name(a, b) for a in _names(show) for b in _names(film))


def _is(film: dict, entry: tuple) -> bool:
    name, year = entry[:2]
    if film.get("tmdb") and film["tmdb"] in entry[6:]:
        return True
    if film.get("year") and abs(film["year"] - year) > 1:
        return False
    its = _plain(name)                                   # "Oskar og Josefine - Heksen fra nutiden" too
    longer = len(its) > 2 and words(name) != words(entry[2])        # not Sex and the City: Fergie in the Studio
    return any(n == its or longer and n[:len(its)] == its for n in map(_plain, _names(film)))


@lru_cache(5000)
def _of_show(name: tuple) -> list[tuple]:
    return [e for e in BOTH if _words(e[2]) == name]


def _known(film: dict, show: dict, films: tuple | None = None) -> tuple | None:
    """(where, season) of a film on DiscRip's own lists; where is None when the day it came out tells. `films`: only on
    that one."""
    for entry in {e: 1 for n in _names(show) for e in _of_show(_words(n))}:
        if not (show.get("year") and abs(show["year"] - entry[3]) > 3) and (films is None or entry in films) and _is(film, entry):
            return entry[4], entry[5]
    return None


def _others(film: dict, show: dict) -> bool:
    """It belongs to quite another show by DiscRip's own lists."""
    return not _known(film, show) and any(_is(film, e) for e in BOTH)


def _inside(film: dict, show: dict) -> bool:
    """The show has a file as long as the film, to the second: you put the film in it already."""
    return bool(film.get("seconds")) and any(abs(film["seconds"] - n) <= 1 for n in show.get("long") or [])


def pairs(films: list[dict], shows: list[dict]) -> list[tuple[dict, dict]]:
    """(film, show) for every film that belongs to one of the shows, by the known ones and by name. Batman Beyond's film
    isn't Batman's, and a film from before a show isn't from it."""
    shows = [s for s in shows if not left_alone(s["name"])]
    out = []
    for film in films:
        known = [s for s in shows if _known(film, s)]
        if not known and not any(_is(film, e) for e in BOTH):
            fits = [(max(_by_name(a, b) for a in _names(s) for b in _names(film)), s) for s in shows
                    if not (film.get("year") and s.get("year") and film["year"] < s["year"] - 1)]
            best = max((n for n, _ in fits), default=0)
            if not best:
                out += [(film, s) for _, s in fits if _starts_with(s, film) and not _inside(film, s)]
            known = [s for n, s in fits if n and n == best]
            newest = max((s.get("year") or 0 for s in known), default=0)      # Battlestar Galactica: the one of its time
            known = [s for s in known if (s.get("year") or 0) == newest]
        out += [(film, s) for s in known if not _inside(film, s)]
    return out


@dataclass
class Found:
    """A film that may belong in a show, and your answer if you gave one."""
    film: str
    year: int | None
    show: str
    show_year: int | None
    place: Place                           # where it is supposed to be
    sure: bool = False                     # the place is known or told by the dates, not only "last"
    seasons: list[int] = field(default_factory=list)
    answer: Place | None = None
    answered: bool = False
    tmdb: int | None = None
    show_tmdb: int | None = None
    missing: bool = False                  # you don't have the film yet
    certain: bool = False                  # a part of the show's story, by DiscRip's own list
    says: str = ""                         # what TMDB says that helps you choose
    why: str = ""                          # why it was left out: "other actors"
    there: str = ""                        # the episode that may be this film already: "S4.E14"
    story: bool | None = None              # its people are the show's; False: others, or a story of its own; None: can't be told

    @property
    def itself(self) -> bool:
        """It is judged to be a part of the show's story, and its place is known: no question."""
        return self.certain and self.sure and self.place.where != AFTER and not self.there


def _tmdb(api_key: str, path: str, fetch, **params) -> dict:
    from discrip import discinfo
    try:
        return discinfo._get(api_key, path, fetch, **params) or {}
    except Exception as exc:  # noqa: BLE001 - the place is only guessed less well
        log.info("TMDB doesn't tell about %s: %s", path, exc)
        return {}


MAKERS = {"Director", "Co-Director", "Series Director", "Writer", "Screenplay", "Story", "Teleplay", "Series Composition"}


def _new_actors(film: dict, show: dict, asked: dict) -> bool:
    """Others play the roles, but it is still the show's: two of its characters are in it, and one who wrote or directed the
    show wrote or directed the film. Spider-Man's films have the cartoon's characters, but quite other makers."""
    here, there = asked.get(f"movie/{film.get('tmdb')}/credits", {}), asked.get(f"tv/{show.get('tmdb')}/aggregate_credits", {})
    roles = {r for c in there.get("cast") or [] for x in c.get("roles") or [] if (x.get("episode_count") or 0) >= 3
             for r in _roles(x.get("character"))}
    if len({r for c in here.get("cast") or [] for r in _roles(c.get("character"))} & roles) < 2:
        return False
    made = {c.get("id") for c in there.get("crew") or [] if MAKERS & {j.get("job") for j in c.get("jobs") or []}} \
        | {c.get("id") for c in asked.get(f"tv/{show.get('tmdb')}", {}).get("created_by") or []}
    return any(c.get("id") in made and c.get("job") in MAKERS for c in here.get("crew") or [])


def _still_the_shows(film: dict, show: dict, asked: dict) -> str:
    """Other actors play the roles, but something else tells that it is the show's ("" when nothing does): its makers, or
    TMDB has it among the show's specials or as made from a TV show that hadn't ended long ago. Always a question."""
    other = "Other actors play the roles, but "
    if _new_actors(film, show, asked):
        return other + "it has the same makers and characters."
    if film.get("tmdb"):
        if _says(film, show, {**asked, f"movie/{film['tmdb']}": {}}):
            return "Other actors play the roles."        # and _says() tells the rest
        marks = {str(k.get("name")).casefold() for k in asked.get(f"movie/{film['tmdb']}/keywords", {}).get("keywords") or []}
        if marks & {"based on tv series", "based on cartoon", "based on animated series"} and not marks & {"reboot", "remake"} \
                and not (_ended(show, asked) and film.get("year") and film["year"] - _ended(show, asked) > DIRECTLY):
            return other + "TMDB says it is made from a TV show."
    return ""


def _ended(show: dict, asked: dict) -> int:
    last = str(asked.get(f"tv/{show.get('tmdb')}", {}).get("last_air_date") or "")[:4]
    return int(last) if last.isdigit() else 0


def supposed(cfg, film: dict, show: dict, fetch=None, asked: dict | None = None) -> tuple[Place, bool, list[int]]:
    """(where the film goes, whether that is known, the show's seasons): the known place, else by the day it came out
    among the episodes, else last in the show."""
    own = sorted(int(s) for s in show.get("seasons") or {} if int(s))
    asked = {} if asked is None else asked

    def get(path):
        if path not in asked:
            asked[path] = _tmdb(cfg.tmdb.api_key, path, fetch) if cfg.tmdb.api_key else {}
        return asked[path]
    known = _known(film, show)
    listed = [dict(s) for s in get(f"tv/{show['tmdb']}").get("seasons") or [] if s.get("season_number")] \
        if show.get("tmdb") else []
    numbers = own or sorted(s["season_number"] for s in listed) or [1]
    counted = {str(s["season_number"]) for s in listed}
    if known and known[0]:
        where, season = known
        return Place(show["name"], where, numbers[0] if where == START else season), where == START or season in numbers, numbers
    out = get(f"movie/{film['tmdb']}").get("release_date") if film.get("tmdb") else ""
    for s in listed if out else []:                      # One Piece: TMDB knows the episodes' dates, not the seasons'
        if not s.get("air_date"):
            dates = [e["air_date"] for e in get(f"tv/{show['tmdb']}/season/{s['season_number']}").get("episodes") or []
                     if e.get("air_date")]
            s["air_date"] = min(dates, default="")
    if any(not s.get("air_date") for s in listed):       # a season without a day: it could be before or after the film
        listed = []
    before = [s for s in listed if out and s["air_date"] <= out]
    if any(str(n) not in counted for n in own):          # your seasons are divided in another way than TMDB's
        before = listed = []
    if out and listed and not before:
        return Place(show["name"], START, numbers[0]), True, numbers
    if before:
        season = max(before, key=lambda s: s["air_date"])["season_number"]
        aired = [e for e in get(f"tv/{show['tmdb']}/season/{season}").get("episodes") or [] if e.get("air_date")]
        seen = [e for e in aired if e["air_date"] <= out]
        if season in numbers and aired:                  # your own numbering can differ from TMDB's: then not by it
            if len(seen) == len(aired):                  # years later it is often another story with the same people: asked
                late = int(out[:4]) - int(max(e["air_date"] for e in aired)[:4])
                return Place(show["name"], SEASON, season), late <= DIRECTLY, numbers
            if seen:
                return Place(show["name"], AFTER, season, max(e["episode_number"] for e in seen)), True, numbers
    return Place(show["name"], SEASON, numbers[-1]), False, numbers


RANKS = set("""admiral captain capt commander cmdr lieutenant lt colonel col major general gen sergeant sgt corporal private
ensign chief officer agent detective inspector special constable doctor dr professor prof mr mrs ms miss sir lord lady king
queen prince princess president master the a young old older adult himself herself themselves self voice""".split())


def _roles(name: str) -> set[frozenset]:
    """{{"james", "t", "kirk"}}: who an actor plays, without "(voice)" and ranks. Old clips don't count."""
    if re.search(r"archive|stock footage", name or "", re.I):
        return set()
    plain = re.sub(r"\(.*?\)", "", name or "").replace("'", " ").replace('"', " ")
    out = set()
    for part in plain.split("/"):
        every = set(words(part))
        if not every & {"himself", "herself", "themselves", "self"} and every - RANKS:       # nobody plays a role in Jackass
            out.add(frozenset(every - RANKS))
    return out


def _plays_same(a: set, b: set) -> str:
    """"same" for the same role, "like" when one is written shorter (Kirk, James T. Kirk), else ""."""
    if a & b:
        return "same"
    return "like" if any(x <= y or y <= x for x in a for y in b) else ""


def _its_story(cfg, film: dict, show: dict, fetch, asked: dict, least: int = 1) -> tuple[bool | None, bool]:
    """(whether an actor plays the same character in the film as in several of the show's episodes, whether that is
    certain). One is enough: 24's film has little more than Jack Bauer. The Spider-Man films have the cartoon's characters,
    but not its actors. One whose role is only written like it isn't certain (Spock in the 2009 Star Trek). None: it can't
    be told."""
    if _known(film, show):
        return True, True
    if not (cfg.tmdb.api_key and film.get("tmdb") and show.get("tmdb")):
        return None, False

    def cast(path):
        if path not in asked:
            asked[path] = _tmdb(cfg.tmdb.api_key, path, fetch)
        return asked[path].get("cast") or []
    there = cast(f"tv/{show['tmdb']}/aggregate_credits")
    here = cast(f"movie/{film['tmdb']}/credits")
    if not (there and here):
        return None, False
    plays: dict = {}
    for c in there:
        for r in c.get("roles") or []:
            if (r.get("episode_count") or 0) >= 3:
                plays.setdefault(c.get("id"), set()).update(_roles(r.get("character")))
    hits = {c.get("id"): how for c in here for how in [_plays_same(_roles(c.get("character")), plays.get(c.get("id"), set()))] if how}
    return len(hits) >= least, len(hits) >= 2 or "same" in hits.values()


def by_cast(cfg, shows: list[dict], fetch, asked: dict, stop=lambda: False) -> list[tuple[dict, dict]]:
    """(film, show) where three or more of the show's six main actors play their own characters in the film, whatever it is
    called: Serenity has Firefly's whole crew. One star isn't enough: Nicolas Cage is Spider-Noir in the Spider-Verse
    films too."""
    shows = [s for s in shows if s.get("tmdb") and not left_alone(s["name"])]
    _ahead(cfg, {f"tv/{s['tmdb']}/aggregate_credits" for s in shows}, fetch, asked, stop)
    main = []
    for s in shows:
        cast = [(c.get("id"), {r for x in c.get("roles") or [] if (x.get("episode_count") or 0) >= 3
                               for r in _roles(x.get("character"))}, c.get("total_episode_count") or 0)
                for c in asked.get(f"tv/{s['tmdb']}/aggregate_credits", {}).get("cast") or []]
        main.append(sorted((c for c in cast if c[1]), key=lambda c: -c[2])[:6])
    _ahead(cfg, {f"person/{c[0]}/movie_credits" for cast in main if len(cast) >= 3 for c in cast}, fetch, asked, stop)
    out = []
    for s, cast in zip(shows, main):
        films, actors = {}, {}
        for who, plays, _ in cast if len(cast) >= 3 else []:
            for m in asked.get(f"person/{who}/movie_credits", {}).get("cast") or []:
                if _plays_same(_roles(m.get("character")), plays):
                    films[m["id"]] = m
                    actors.setdefault(m["id"], set()).add(who)
        for n, m in films.items():
            film = _film(m) if len(actors[n]) >= 3 else None
            if film and not (s.get("year") and film["year"] < s["year"] - 1):
                out.append((film, s))
    return out


def shows_by_cast(cfg, film: dict, shows: list[dict], fetch, asked: dict, stop=lambda: False) -> list[dict]:
    """The same the other way round, for one film: the shows that three of its actors play the same characters in."""
    if not film.get("tmdb"):
        return []
    credits = f"movie/{film['tmdb']}/credits"
    _ahead(cfg, {credits}, fetch, asked, stop)
    cast = [(c.get("id"), _roles(c.get("character"))) for c in asked.get(credits, {}).get("cast") or []][:10]
    _ahead(cfg, {f"person/{who}/tv_credits" for who, plays in cast if plays}, fetch, asked, stop)
    actors: dict = {}
    for who, plays in cast:
        for s in asked.get(f"person/{who}/tv_credits", {}).get("cast") or []:
            if (s.get("episode_count") or 0) >= 3 and _plays_same(_roles(s.get("character")), plays):
                actors.setdefault(s.get("id"), set()).add(who)
    return [s for s in shows if len(actors.get(s.get("tmdb"), ())) >= 3 and not left_alone(s["name"])
            and not (film.get("year") and s.get("year") and film["year"] < s["year"] - 1)]


def _ahead(cfg, paths, fetch, asked: dict, stop) -> None:
    """Ask TMDB several things at a time."""
    from concurrent.futures.thread import ThreadPoolExecutor        # not from concurrent.futures: see sublang._ocr
    paths = sorted(set(paths) - set(asked)) if cfg.tmdb.api_key else []
    with ThreadPoolExecutor(6) as pool:
        for path, got in zip(paths, pool.map(lambda p: {} if stop() else _tmdb(cfg.tmdb.api_key, p, fetch), paths)):
            asked[path] = got


def _film(hit: dict, few: bool = False) -> dict | None:
    """A film as TMDB lists it; None for one that hardly anybody knows (a making-of, a fan film). `few`: that one too, and
    look() wants two of the show's actors in it (a new film has few votes)."""
    year = str(hit.get("release_date") or "")[:4]
    if not hit.get("title") or not year.isdigit() or hit.get("video"):
        return None
    unknown = (hit.get("vote_count") or 0) < VOTES
    return None if unknown and not few else {
        "name": hit["title"], "original": hit.get("original_title"), "year": int(year), "tmdb": hit.get("id"), "few": unknown}


def _ask_ahead(cfg, found: list, fetch, asked: dict, stop) -> None:
    """What TMDB is asked about all of them, several at a time."""
    _ahead(cfg, {p for f, s in found for p in (
        *((f"movie/{f['tmdb']}", f"movie/{f['tmdb']}/credits", f"movie/{f['tmdb']}/keywords") if f.get("tmdb") else ()),
        *((f"tv/{s['tmdb']}", f"tv/{s['tmdb']}/aggregate_credits",
           f"tv/{s['tmdb']}/season/0") if s.get("tmdb") else ()))}, fetch, asked, stop)


def _an_episode(cfg, film: dict, show: dict, fetch, asked: dict, stop=lambda: False) -> bool:
    """TMDB has it as an episode of a season too, by its first day and a film's length, or its title (the Beck films): you have it as one, or
    will."""
    if not show.get("tmdb") or _known(film, show):
        return False
    its = f"tv/{show['tmdb']}"
    _ahead(cfg, {f"{its}/season/{s['season_number']}" for s in asked.get(its, {}).get("seasons") or [] if s.get("season_number")},
           fetch, asked, stop)
    day = asked.get(f"movie/{film.get('tmdb')}", {}).get("release_date")
    title, weekly = [" ".join(words(n)) for n in _names(film)], _anime(asked.get(its, {}))
    for path, got in asked.items():
        for e in (got.get("episodes") or []) if path.startswith(f"{its}/season/") and path != f"{its}/season/0" else []:
            name = words("x " + PART.sub("", e.get("name") or ""))[1:]       # with its "the"
            near = day and abs(int(day[:4]) - int((e.get("air_date") or "0")[:4])) <= 1 or film.get("few")      # First Contact is an episode's name too
            # One Piece is shown every week: another episode came the same day as the film
            if day and e.get("air_date") == day and (not weekly or (e.get("runtime") or 60) >= SHORT) or near and (len(name) > 1 or name and film.get("few")) and name != ["the", "movie"] and any(n.endswith(" ".join(name)) for n in title):
                return True
    return False


def _own(cfg, queue) -> tuple[list[dict], list[dict]]:
    """Your films and shows on this PC's side: the Movies and TV folders and what the queue will put there."""
    from discrip import serverfilms
    from discrip.library import _name_year

    def about(folder: str) -> dict:
        name, year = _name_year(folder)
        m = serverfilms._TMDB.search(folder)
        return {"name": name, "year": year, "tmdb": int(m[1]) if m else None}
    try:
        films = serverfilms.films_in(Path(cfg.paths.output_dir))
    except OSError:
        films = []
    root = Path(cfg.paths.series_dir)
    try:
        folders = {d.name for d in root.iterdir() if d.is_dir() and not d.name.startswith((".", "#", "@"))}
    except OSError:
        folders = set()
    for j in queue.jobs if queue else []:
        if j.kind == "episode" and Path(j.dst).is_relative_to(root):
            folders.add(Path(j.dst).relative_to(root).parts[0])
        elif j.kind == "movie" and not j.review:
            films.append(about(Path(j.dst).parent.name))
    return films, [{**about(f), "folder": f} for f in sorted(folders)]


def _merged(*lists) -> list[dict]:
    """The same film or show in two lists counts once; the first one wins."""
    out, seen = [], set()
    for item in (i for each in lists for i in each):
        keys = {("name", *_plain(item["name"]), item.get("year"))} | ({("id", item["tmdb"])} if item.get("tmdb") else set())
        if not keys & seen and words(item["name"]):
            out.append(item)
        seen |= keys
    return out


def _with_episodes(cfg, queue, shows: list[dict], own: list[dict]) -> list[dict]:
    """The titles of the episodes on this PC's side too: those in your TV folder and those the queue will put there."""
    root, names = Path(cfg.paths.series_dir), {}
    for s in own:
        try:
            names[s["folder"]] = [v.name for v, _ in _videos(root / s["folder"])]
        except OSError:
            names[s["folder"]] = []
    for j in queue.jobs if queue else []:
        if j.kind == "episode" and Path(j.dst).is_relative_to(root):
            names.setdefault(Path(j.dst).relative_to(root).parts[0], []).append(Path(j.dst).name)
    out = []
    for s in shows:
        each = dict(s.get("each") or {})
        for o in own:
            if o is s or len(_merged([s], [o])) == 1:
                for n in names[o["folder"]]:
                    code = series.file_episodes(n)
                    if code and series.file_title(n):
                        each.setdefault(f"{code[0]}.{code[1][0]}", [series.file_title(n), 0])
        out.append({**s, "each": each})
    return out


def not_had(cfg, shows: list[dict], films: list[dict], fetch=None, stop=lambda: False) -> list[dict]:
    """Films of these shows that you don't have. TMDB has no list of a show's films, so it is asked for films with the
    show's name; few-voted ones (a making-of, a fan film) are left out. Those DiscRip knows are added."""
    searched, known = [], []
    for s in shows:
        if left_alone(s["name"]) or stop():
            continue
        known += [item for name, year, _, _, _, _, *n in KNOWN + MAYBE for item in [{"name": name, "year": year, "tmdb": n[0] if n else None}] if _known(item, s)
                and not any(h.get("year") and abs(h["year"] - year) <= 1 and (
                    _known(h, s) or any(_by_name(s["name"], n) for n in _names(h))) for h in films)]
        searched.append(s)

    def search(s: dict) -> list[dict]:
        found = []
        for page in range(1, 4) if cfg.tmdb.api_key and not stop() else ():        # Dragon Ball has more than one page
            got = _tmdb(cfg.tmdb.api_key, "search/movie", fetch, query=s["name"], **({"page": page} if page > 1 else {}))
            hits = [f for f in (_film(h, True) for h in got.get("results") or [])
                    if f and (not f["few"] or any(_by_name(s["name"], n) for n in _names(f)))]
            found += hits
            if page >= (got.get("total_pages") or 1) or not any(_by_name(s["name"], n) for f in hits for n in _names(f)):
                break
        return found
    from concurrent.futures.thread import ThreadPoolExecutor        # not from concurrent.futures: see sublang._ocr
    with ThreadPoolExecutor(6) as pool:
        out = [f for found in pool.map(search, searched) for f in found]
    had, new = _merged(films), []
    for f in out + known:
        if any(f is k for k in known) and any(h["year"] == f["year"] and _plain(f["name"])[:len(_plain(h["name"]))]
                                              == _plain(h["name"]) for h in new):
            continue                                     # Doctor Who: The Movie is Doctor Who (1996)
        if any(f is k for k in known) and any(abs(h["year"] - f["year"]) <= 1 and words(h["name"])[-len(words(f["name"])):]
                                              == words(f["name"]) for h in new):
            continue                                     # The End of Evangelion is Neon Genesis Evangelion: The End of ...
        if _among(f, had) is None and _among(f, new) is None:
            new.append(f)
    return new


def _genres(about: dict) -> set:
    return {g.get("id") for g in about.get("genres") or []}


def _anime(about: dict) -> bool:
    return about.get("original_language") == "ja" and ANIMATION in _genres(about)


def _not_a_film(film: dict, show: dict, about: dict) -> bool:
    """A short, a making-of or the show's episodes again, among those you don't have. Not for one on DiscRip's lists."""
    return not _known(film, show) and (
        0 < (about.get("runtime") or 0) < SHORT or film.get("few") and about.get("runtime") == 0 or DOCUMENTARY in _genres(about) or bool(RECAP.search(film["name"]))
        or bool(film.get("few")) and any(words(a) == words(b) for a in _names(film) for b in _names(show)))


def _on_its_own(cfg, film: dict, show: dict, films: list[dict], fetch, asked: dict, count: dict) -> str:
    """Why it is a story of its own, with the show's people ("" when it isn't): one of many films of the show, or from years after it ended. The films
    of an anime are a fun pause all the same, and are asked about; only one with real people isn't the anime's."""
    if _anime(asked.get(f"tv/{show.get('tmdb')}", {})):
        genres = _genres(asked.get(f"movie/{film.get('tmdb')}", {}))
        return "real people in it" if genres and ANIMATION not in genres else ""
    if _ended(show, asked) and film.get("year") and film["year"] - _ended(show, asked) > DIRECTLY:
        return "made years after the show"
    if id(show) not in count:
        every = [f for f in _merged(films, not_had(cfg, [show], films, fetch))
                 if any(_by_name(a, b) for a in _names(show) for b in _names(f)) and not _known(f, show)
                 and not (f.get("year") and show.get("year") and f["year"] < show["year"] - 1)]
        _ask_ahead(cfg, [(f, show) for f in every], fetch, asked, lambda: False)
        count[id(show)] = sum(_its_story(cfg, f, show, fetch, asked)[0] is not False
                              for f in every)
    return "one of many movies, each with its own story" if count[id(show)] >= MANY else ""


def _among(film: dict, films: list[dict]) -> dict | None:
    """The same film in a list: by TMDB's number, else by name, a year apart at most."""
    return next((h for h in films if h.get("tmdb") and h["tmdb"] == film.get("tmdb")), None) or next(
        (h for h in films if h.get("year") and abs(h["year"] - film["year"]) <= 1
         and {_plain(n) for n in _names(h)} & {_plain(n) for n in _names(film)}), None)


def _found(film: dict, show: dict, place: tuple, **more) -> Found:
    return Found(film["name"], film.get("year"), show["name"], show.get("year"), *place, tmdb=film.get("tmdb"),
                 show_tmdb=show.get("tmdb"), **more)


def look(cfg, queue=None, show: str = "", film: str = "", fetch=None, missing: bool = False, stop=lambda: False) -> list[Found]:
    """The films that belong in a show, those you answered too. `show`/`film`: only for that one (a folder's name).
    `missing`: also the films you don't have. Nothing is opened but the list of your server DiscRip saved and your own
    Movies and TV folders."""
    from discrip import serverfilms
    listed = serverfilms.load(cfg.state_dir)
    own_films, own_shows = _own(cfg, queue)
    films = _merged(listed.get("films") or [], own_films)
    shows = _with_episodes(cfg, queue, _merged(listed.get("shows") or [], own_shows), own_shows)
    answers, asked, out = load(cfg.state_dir), {}, []
    found = pairs(films, shows)
    its = [s for s in shows if words(_bare(show)[0]) in map(words, _names(s))] if show else shows
    new = not_had(cfg, its, films, fetch, stop) if missing else []
    found += pairs(new, shows)
    crew = set()                                         # found by who is in them, whatever they are called
    its_cast = by_cast(cfg, its, fetch, asked, stop) if missing else []
    if film:
        its_cast += [(f, s) for f in films if words(f["name"]) == words(_bare(film)[0]) and f.get("year") == _bare(film)[1]
                     for s in shows_by_cast(cfg, f, shows, fetch, asked, stop)]
    for f, s in its_cast:
        if _others(f, s):
            continue
        mine = f if any(f is x for x in films) else _among(f, films) or _among(f, new)
        if mine is None:
            new.append(f)
        f = mine or f
        its_own = pairs([f], shows)                      # its name or DiscRip's list tells of another show of yours
        if its_own and not any(b is s for _, b in its_own) and any(_its_story(cfg, f, b, fetch, asked)[1] for _, b in its_own):
            continue
        crew.add((id(f), id(s)))
        if not _inside(f, s) and not any(a is f and b is s for a, b in found):
            found.append((f, s))
    if show:
        found = [p for p in found if any(p[1] is s for s in its)]
    if film:
        found = [p for p in found if words(_bare(film)[0]) in map(words, _names(p[0]))
                 and (not _bare(film)[1] or p[0].get("year") in (None, _bare(film)[1]))]
    _ask_ahead(cfg, found, fetch, asked, stop)
    count, imdb_has = {}, {}
    for f, s in found:
        unseen, (story, certain) = any(f is n for n in new), _its_story(cfg, f, s, fetch, asked)
        if (id(f), id(s)) not in crew and not _known(f, s) and _starts_with(s, f) \
                and not any(_by_name(a, b) for a in _names(s) for b in _names(f)) \
                and _its_story(cfg, f, s, fetch, asked, 2)[0] is not True:
            continue
        named = _known(f, s) or any(_by_name(a, b) for a in _names(s) for b in _names(f))
        if _known(f, s, OWN):
            if not unseen:
                out.append(_found(f, s, supposed(cfg, f, s, fetch, asked), story=False, why="doesn't fit in the show"))
            continue
        if (id(f), id(s)) in crew and not (story and named):      # only the actors tell: always a question
            story = True
        certain, why = _known(f, s, KNOWN) is not None, ""
        others = named and story is False and _still_the_shows(f, s, asked)
        if others:
            story = True
        if f.get("few") and not others and not _known(f, s) and _its_story(cfg, f, s, fetch, asked, 2)[0] is not True:
            continue
        if unseen and not story:                         # one you don't have must surely be the show's
            continue
        place, sure, seasons = supposed(cfg, f, s, fetch, asked)
        there, surely = _an_own_episode(f, s, 60 * (asked.get(f"movie/{f.get('tmdb')}", {}).get("runtime") or 0))
        its = asked.get(f"tv/{s.get('tmdb')}", {})
        if id(s) not in imdb_has:
            imdb_has[id(s)] = next((e for n in _names(s) for e in [imdb.every_episode(cfg.cache_dir, n, s.get("year"))] if e), {})
        if surely or _by_imdb(f, s, its, imdb_has[id(s)]):
            continue
        there = there or certain and _more_than_tmdb(f, s, place, its, 60 * (asked.get(f"movie/{f.get('tmdb')}", {}).get("runtime") or 0),
                                                     imdb_has[id(s)]) or ""
        if unseen and (_not_a_film(f, s, asked.get(f"movie/{f.get('tmdb')}", {})) or _an_episode(cfg, f, s, fetch, asked, stop)):
            continue
        if story and not _known(f, s):
            why = _on_its_own(cfg, f, s, films, fetch, asked, count)
            if why and unseen:
                continue
            story = not why
        elif story is False:
            why = "other actors"
        out.append(_found(f, s, (place, sure, seasons), missing=unseen, there=there, story=story, certain=certain,
                          says="" if certain or story is False else " ".join(
                              t for t in (others, _says(f, s, asked)) if t), why=why))
    if not show and not film:                            # those you put in a show yourself
        have = {_pair(f.film, f.year, f.show) for f in out}
        out += [Found(a["film"], a.get("year"), a["show"], a.get("show_year"), Place(**a["place"]), True, story=True)
                for a in answers if a.get("place") and _about(a) not in have]
    given = {_about(a): a for a in answers}
    for f in out:
        a = given.get(_pair(f.film, f.year, f.show))
        if a:
            f.answered, f.answer = True, Place(**a["place"]) if a["place"] else None
    return sorted(out, key=lambda f: (f.story is False and f.answer is None, f.show.casefold(), f.year or 0, f.film.casefold()))


def _bare(label: str) -> tuple[str, int | None]:
    from discrip.library import _name_year
    return _name_year(label)


# --------------------------------------------------------------------------- the links on your server

class Problem(Exception):
    """Nothing was done; the text says why."""


@dataclass
class Report:
    linked: list[str] = field(default_factory=list)
    there: list[str] = field(default_factory=list)
    moved: list[str] = field(default_factory=list)
    out: list[str] = field(default_factory=list)
    freed: list[str] = field(default_factory=list)
    size: int = 0
    waiting: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    stopped: bool = False


def folders(cfg) -> tuple[Path, Path]:
    """Your server's Movies and TV folders. Raises Problem."""
    movies, shows = cfg.behavior.server_movies_folder, cfg.behavior.server_tv_folder
    if not (movies and shows):
        raise Problem("Choose your server's Movies folder and TV folder in Settings, Behaviour first.")
    for p in (movies, shows):
        if not Path(p).is_dir():
            raise Problem(f"{p} can't be opened now. Is the server on?")
    return Path(movies), Path(shows)


def _dirs(root: Path) -> list[dict]:
    from discrip.library import _name_year
    from discrip.serverfilms import _TMDB
    out = []
    with os.scandir(root) as it:
        for e in it:
            if e.is_dir() and not e.name.startswith((".", "#", "@", "$")):
                name, year = _name_year(e.name)
                m = _TMDB.search(e.name)
                out.append({"name": name, "year": year, "tmdb": int(m[1]) if m else None, "path": Path(e.path)})
    return out


def _folder(dirs: list[dict], name: str, year: int | None, tmdb: int | None = None) -> Path | None:
    """The one folder with this TMDB number, else of this name (and year). Two that fit: none, as it can't be told which."""
    same = [d for d in dirs if tmdb and d["tmdb"] == tmdb]
    if len(same) == 1:
        return same[0]["path"]
    fits = [d for d in dirs if _plain(d["name"]) == _plain(name) and not (year and d["year"] and d["year"] != year)]
    exact = [d for d in fits if year and d["year"] == year]
    fits = exact or fits
    return fits[0]["path"] if len(fits) == 1 else None


def _main_file(folder: Path) -> Path | None:
    """The film itself: of several versions the one from Blu-ray, then the biggest."""
    from discrip.serverfilms import _EXTRA
    files = [f for f in folder.iterdir() if f.suffix.lower() in VIDEO and ".incomplete" not in f.name
             and not _EXTRA.search(f.stem) and f.is_file()]
    return max(files, key=lambda f: (f.suffix.lower() == ".mkv", f.stat().st_size), default=None)


def _videos(folder: Path):
    """Every video under a folder, with what the folder's list says of it (no file is opened)."""
    with os.scandir(folder) as it:
        entries = list(it)
    for e in entries:
        if e.is_dir(follow_symlinks=False):
            if not e.name.startswith((".", "#", "@")):
                yield from _videos(Path(e.path))
        elif Path(e.name).suffix.lower() in VIDEO and ".part" not in e.name:
            yield Path(e.path), e.stat().st_size


def _nfo(video: Path) -> Path:
    return video.with_name(video.name[:-len(video.suffix)] + ".nfo")


def _ours(video: Path) -> bool:
    try:
        return MARK in _nfo(video).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _link(film: Path, name: Path) -> None:
    """`name` becomes the film's file under a second name, in the place of what is there. Raises OSError; then what was
    there is still there."""
    part = long_path(name.with_name(name.name + ".part"))
    part.unlink(missing_ok=True)
    try:
        os.link(long_path(film), part)
        if not os.path.samefile(film, part):
            raise OSError("the server made something else than a link")
        os.replace(part, long_path(name))
    finally:
        part.unlink(missing_ok=True)


def _specials(folder: Path, videos: list[Path]) -> Path:
    """Where the show keeps its specials: their folder, a new one when its episodes are in season folders, else loose."""
    for d in folder.iterdir():
        if d.is_dir() and re.fullmatch(r"season 0+|specials", d.name, re.I):
            return d
    return folder if not videos or any(v.parent == folder for v in videos) else folder / "Season 00"


def _put(cfg, film: Path, title: str, place: Place, folder: Path, report: Report) -> None:
    videos = [v for v, _ in _videos(folder)]
    label = f"{title} {place.text()}"
    for v in videos:
        if os.path.samefile(film, v):
            code = series.file_episodes(v.name)
            if code and not code[0] and _ours(v):
                text = nfo_text(title, place, code[1][0])
                if _nfo(v).read_text(encoding="utf-8") != text:
                    _nfo(v).write_text(text, encoding="utf-8")
                    report.moved.append(label)
                    return
            report.there.append(label)
            return
    size = film.stat().st_size
    if any(v.stat().st_size == size for v in videos):    # the same film as a file of its own: not a third one
        report.failed.append(f"{title}: {folder.name} has a file just as big that isn't a link, so nothing was added")
        return
    taken = {n for v in videos for c in [series.file_episodes(v.name)] if c and not c[0] for n in c[1]}
    number = next(n for n in range(FIRST_NUMBER, 1000) if n not in taken)
    where = _specials(folder, [v for v in videos if (series.file_episodes(v.name) or (0,))[0]])
    where.mkdir(exist_ok=True)
    stem = safe_name(series.episode_name(cfg.series.naming, place.show, 0, number, _bare(title)[0]))
    target, note = where / (stem + film.suffix), where / (stem + ".nfo")
    if target.exists() or note.exists():
        raise OSError(f"{stem} is there already")
    note.write_text(nfo_text(title, place, number), encoding="utf-8")       # first: Jellyfin reads it with the film
    try:
        _link(film, target)
    except OSError:
        note.unlink(missing_ok=True)
        raise
    for p in film.parent.iterdir():
        if p.suffix.lower() in SUBTITLES and p.name.startswith(film.stem + "."):
            try:
                _link(p, where / (stem + p.name[len(film.stem):]))
            except OSError as exc:
                log.info("%s isn't linked: %s", p.name, exc)
    log.info("Linked on your server: %s -> %s", film, target)
    report.linked.append(label)


def _take(film: Path, title: str, folder: Path, report: Report) -> None:
    """You said "not in the show" about one DiscRip linked: its second name goes, the film stays under your films."""
    for v, _ in list(_videos(folder)):
        if _ours(v) and v.parent != film.parent and os.path.samefile(film, v):
            stem = v.name[:-len(v.suffix)]
            for p in list(v.parent.iterdir()):
                if p.name == v.name or p.name.startswith(stem + ".") and p.suffix.lower() in SUBTITLES:
                    p.unlink()
            _nfo(v).unlink()
            report.out.append(f"{title} ({folder.name})")


def _equal(a: Path, b: Path, stop, said) -> bool:
    """Every byte is the same, read from both files now."""
    before = [(s.st_size, s.st_mtime_ns) for s in (a.stat(), b.stat())]
    size, done = before[0][0], 0
    with open(long_path(a), "rb") as x, open(long_path(b), "rb") as y:
        while True:
            if stop():
                return False
            p, q = x.read(BLOCK), y.read(BLOCK)
            if p != q:
                return False
            if not p:
                break
            done += len(p)
            said(done * 100 // max(size, 1))
    return done == size and before == [(s.st_size, s.st_mtime_ns) for s in (a.stat(), b.stat())]


def _copies(movies: list[dict], shows: list[dict], report: Report, say, stop) -> None:
    """Films that lie in a show as a file of their own, byte for byte the same: that file becomes a link."""
    by_size: dict[int, list[Path]] = {}
    for d in movies:
        if stop():
            return
        try:
            for v, size in _videos(d["path"]):
                if size >= BIG:
                    by_size.setdefault(size, []).append(v)
        except OSError as exc:
            log.info("%s can't be looked in: %s", d["path"], exc)
    for d in shows:
        if left_alone(d["path"].name):
            continue
        say(f"Looking for films stored twice: {d['path'].name}")
        try:
            videos = list(_videos(d["path"]))
        except OSError as exc:
            log.info("%s can't be looked in: %s", d["path"], exc)
            continue
        for v, size in videos:
            for film in by_size.get(size, []):
                if stop():
                    return
                try:
                    if os.path.samefile(film, v):
                        break
                    if _equal(film, v, stop, lambda n, v=v: say(f"Comparing {v.name} with your movie: {n}%")):
                        _link(film, v)
                        log.info("Stored twice, a link now: %s -> %s", film, v)
                        report.freed.append(f"{v.name} ({d['path'].name})")
                        report.size += size
                        break
                except OSError as exc:
                    report.failed.append(f"{v.name}: {exc}")
                    break


def _became_an_episode(cfg, answer: dict) -> str:
    """The episode that is the film, in a show that got more episodes after DiscRip chose the place by itself."""
    from discrip import serverfilms
    listed = serverfilms.load(cfg.state_dir)

    def mine(items, name, tmdb, year):
        return next((i for i in items or [] if tmdb and i.get("tmdb") == tmdb or words(i["name"]) == words(name)
                     and year in (None, i.get("year"))), None)
    film = mine(listed.get("films"), answer["film"], answer.get("tmdb"), answer.get("year"))
    show = mine(listed.get("shows"), _bare(answer["show"])[0], answer.get("show_tmdb"), answer.get("show_year"))
    return _an_own_episode(film, show, specials=False)[0] if film and show else ""


def fix(cfg, say=lambda text: None, stop=lambda: False, answers: list[dict] | None = None) -> Report:
    """What the button does, on your server: the links you said OK to (`answers`; None: all), and films stored twice become
    links. Raises Problem."""
    movies_root, tv_root = folders(cfg)
    report = Report()
    try:
        say("Looking at your server's folders")
        movies, shows = _dirs(movies_root), _dirs(tv_root)
    except OSError as exc:
        raise Problem(f"Your server's folders can't be read: {exc}") from exc
    _copies(movies, shows, report, say, stop)
    # oldest first: Jellyfin plays those in the same place by their numbers, and those are given in this order
    for a in sorted(load(cfg.state_dir) if answers is None else answers, key=lambda a: a.get("year") or 9999):
        if stop():
            break
        title = title_of(a)
        if left_alone(a["show"]):
            continue
        name, year = _bare(a["show"])
        film, show = _folder(movies, a["film"], a.get("year"), a.get("tmdb")), _folder(
            shows, name, year or a.get("show_year"), a.get("show_tmdb"))
        code = _became_an_episode(cfg, a) if a["place"] and a.get("itself") else ""
        if code:
            report.waiting.append(f"{title} seems to be in {a['show']} already as {code}, so it isn't linked. Choose its place "
                                  "again if you want it")
            continue
        if film is None or show is None or left_alone(show.name):
            if a["place"]:
                report.waiting.append(f"{title}: " + " and ".join(
                    w for w, p in (("the movie", film), (a["show"], show)) if p is None) + " isn't found on your server")
            continue
        try:
            file = _main_file(film)
            if file is None:
                report.waiting.append(f"{title}: there is no movie file in {film.name}")
            elif a["place"]:
                say(f"Linking {title}")
                failed = len(report.failed)
                _put(cfg, file, title, Place(**a["place"]), show, report)
                if len(report.failed) > failed:
                    continue
            else:
                _take(file, title, show, report)
            _linked(cfg.state_dir, a)
        except OSError as exc:
            log.warning("%s can't be linked in %s: %s", title, show, exc)
            report.failed.append(f"{title}: {exc}")
    report.stopped = stop()
    return report


def told(r: Report) -> str:
    """What was done, in words."""
    parts = []
    for head, lines in (("Linked", r.linked), ("Moved to another place in the show", r.moved), ("Taken out of the show", r.out),
                        (f"Stored twice, links now ({r.size / 1e9:.0f} GB)", r.freed), ("There already", r.there),
                        ("Waiting", r.waiting), ("Didn't work (nothing was copied)", r.failed)):
        if lines:
            parts.append(f"{head}:\n" + "\n".join(f"  • {x}" for x in lines))
    if r.linked:
        parts.append("Now let Jellyfin scan the library, and the movies show up in their shows.")
    if r.moved:
        parts.append("For those that moved: in Jellyfin, choose Refresh metadata on the show, and Search for missing metadata.")
    if r.freed:
        parts.append("The replaced copies may be in your NAS's recycle bin; then the space is free when you empty it.")
    return ("Stopped before everything was looked at.\n\n" if r.stopped else "") + ("\n\n".join(parts) or "There was nothing to do.")
