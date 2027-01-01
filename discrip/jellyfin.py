"""The films and shows in Jellyfin, asked from Jellyfin itself: DiscRip never opens the folder they are in.

DiscRip logs in as a user you make for it in Jellyfin, one that isn't an administrator and only sees your films and
shows. It asks "what is there", and keeps your answers in Movies in shows (share) among that user's own settings, where
nothing in Jellyfin shows them, so every PC has them. Your films and shows are never changed. The
password is typed in Settings and saved encrypted (jellyfin-password.bin), never in config.toml."""

from __future__ import annotations

import hashlib
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

from discrip import __version__
from discrip.logsetup import log

PASSWORD_FILE = "jellyfin-password.bin"
PAGE = 300                       # films asked for at a time
EPISODES = 1000                  # episodes: less is asked about each
TIMEOUT = 20.0


class JellyfinError(Exception):
    """The list can't be fetched; the text says why, in plain words."""


class LoginRefused(JellyfinError):
    """The username or password isn't accepted: asking again won't help, and could get the user locked."""


def address(text: str) -> str:
    """What you type or copy from the browser as Jellyfin's address: '192.168.1.10:8096/web/#/home' ->
    'http://192.168.1.10:8096' ("" for blank)."""
    text = text.strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    text = text.split("#")[0].split("?")[0].rstrip("/")
    for end in ("/index.html", "/web"):
        text = text.removesuffix(end)
    return text.rstrip("/")


def is_on(cfg) -> bool:
    jf = getattr(cfg, "jellyfin", None)
    return bool(jf and address(jf.address) and jf.username)


class _Stay(urllib.request.HTTPRedirectHandler):
    """The password goes to the address you typed and nowhere else."""

    def redirect_request(self, *a, **k):
        return None


# straight to the server at home, not through a proxy
_open = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Stay()).open


HOME = "Let DiscRip through there, or use Jellyfin's address at home, like http://192.168.1.10:8096."


def _from_jellyfin(exc: urllib.error.HTTPError) -> bool:
    """A no from Jellyfin itself, not from something in front of it (Cloudflare, a reverse proxy), which answers with
    a page or a code of its own."""
    try:
        text = exc.read(2000).decode("utf-8", "replace")
    except (OSError, ValueError):
        text = ""
    exc.said = text
    if exc.headers.get("cf-mitigated") or "error code:" in text.lower():
        return False
    return "<html" not in text.lower()


def _in_front(base: str, exc: urllib.error.HTTPError) -> str:
    who = "Cloudflare" if "cloudflare" in (exc.headers.get("Server") or "").lower() else "Something"
    m = re.search(r"error code:\s*(\d+)", exc.said, re.I)
    return (f"{who} in front of Jellyfin stops DiscRip at {base} (error {m[1] if m else exc.code}). The username and "
            f"password weren't looked at. {HOME}")


def _ask(base: str, path: str, token: str = "", login: dict | None = None, send: dict | None = None):
    who = f'MediaBrowser Client="DiscRip", Device="DiscRip", DeviceId="discrip", Version="{__version__}"'
    headers = {"Authorization": who + (f', Token="{token}"' if token else ""), "Accept": "application/json",
               "User-Agent": f"DiscRip/{__version__}"}         # Python's own name is turned away by Cloudflare
    body = send if login is None else login
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        req = urllib.request.Request(base + path, headers=headers,
                                     data=None if body is None else json.dumps(body).encode("utf-8"))
        with _open(req, timeout=TIMEOUT) as r:
            text = r.read().decode("utf-8")
            return json.loads(text) if text or send is None else None        # a kept setting is answered with nothing
    except urllib.error.HTTPError as exc:
        if exc.code == 401 and login is not None:
            raise LoginRefused("Jellyfin doesn't accept the username or password.") from exc
        if exc.code in (401, 403, 429, 503) and not _from_jellyfin(exc):
            raise JellyfinError(_in_front(base, exc)) from exc
        if exc.code == 403 and login is not None:
            raise LoginRefused("Jellyfin itself doesn't let this user in. On the user's page in Jellyfin, \"Disable this "
                               "user\" must be off and \"Allow remote connections to this server\" on.") from exc
        if exc.code in (301, 302, 303, 307, 308):
            there = urllib.parse.urlsplit(exc.headers.get("Location", "")).hostname
            if there and there != urllib.parse.urlsplit(base).hostname:
                raise JellyfinError(f"{base} sends DiscRip on to {there}. If that is a login page in front of Jellyfin, "
                                    f"DiscRip can't get past it. {HOME}") from exc
            to = address(urllib.parse.urljoin(base + "/", exc.headers.get("Location", "")).split("/Users/")[0])
            raise JellyfinError(f"Jellyfin has moved to another address. Try {to} in Settings.") from exc
        raise JellyfinError(f"Jellyfin answered with error {exc.code}. Is the address right?") from exc
    except (urllib.error.URLError, OSError) as exc:
        why = getattr(exc, "reason", exc)
        if isinstance(why, ssl.SSLError):
            raise JellyfinError("The secure (https) connection to Jellyfin failed. Try the http address.") from exc
        if isinstance(why, (TimeoutError, socket.timeout)):
            raise JellyfinError("Jellyfin doesn't answer. Is the server on, and is the address right?") from exc
        raise JellyfinError(f"Jellyfin can't be reached at {base}. Is the server on, and is the address right?") from exc
    except ValueError as exc:
        raise JellyfinError(f"{base} answers, but not like Jellyfin does. Is the address right?") from exc


def _kind(source: dict, item: dict) -> str:
    """'.mkv' for one version of a film: from its file name, else from what Jellyfin says is in it."""
    from discrip.serverfilms import FROM
    path = str(source.get("Path") or item.get("Path") or "")
    ext = "." + path.replace("\\", "/").rsplit("/", 1)[-1].rpartition(".")[2].lower()
    if ext in FROM:
        return ext
    box = str(source.get("Container") or "").lower().split(",")
    return ".mkv" if "mkv" in box or "matroska" in box else ".mp4" if "mp4" in box else ""


def _name(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def _items(base: str, token: str, user_id: str, kind: str, fields: str, stop, page: int):
    """Everything of a kind the user may see, a page at a time."""
    start = 0
    while not stop():
        got = _ask(base, "/Items?" + urllib.parse.urlencode({
            "userId": user_id, "Recursive": "true", "IncludeItemTypes": kind, "CollapseBoxSetItems": "false",
            "Fields": fields, "EnableImages": "false", "EnableUserData": "false", "SortBy": "SortName",
            "StartIndex": start, "Limit": page}), token)
        yield from got["Items"]
        start += len(got["Items"])
        if not got["Items"] or start >= got.get("TotalRecordCount", 0):
            return


def _about(item: dict) -> dict:
    """{"name", "year", "tmdb"} of a film or show, and "original" when it was made under another name."""
    from discrip.library import _name_year
    name, year = _name_year(item.get("Name") or "")
    tmdb = str((item.get("ProviderIds") or {}).get("Tmdb") or "")
    out = {"name": name, "year": item.get("ProductionYear") or year, "tmdb": int(tmdb) if tmdb.isdigit() else None}
    if item.get("OriginalTitle") and item["OriginalTitle"] != name:
        out["original"] = item["OriginalTitle"]
    return out


def _by_name(found) -> list[dict]:
    return sorted(found, key=lambda f: (f["name"].casefold(), f["year"] or 0))


def _key(about: dict) -> str:
    return str(about["tmdb"]) if about["tmdb"] else f"{about['name'].casefold()}|{about['year']}"


def _films(items) -> list[dict]:
    from discrip import duplicates
    from discrip.serverfilms import FROM
    found: dict[str, dict] = {}
    every: dict[str, list] = {}                      # each film's files with their whole paths
    others = 0
    for i in items:
        about, files = _about(i), []
        for s in i.get("MediaSources") or [{}]:
            ext = _kind(s, i)
            if ext:
                path = str(s.get("Path") or i.get("Path") or "")
                every.setdefault(_key(about), []).append({"path": path, "kind": FROM[ext],
                                                          "seconds": (s.get("RunTimeTicks") or 0) / 10 ** 7})
                path = _name(path)
                files.append((path if path.lower().endswith(ext) else f"{path or about['name']}{ext}", ext))
        if not files:
            others += 1
            continue
        film = found.setdefault(_key(about), {**about, "kinds": [], "files": []})
        film["kinds"] = sorted({FROM[ext] for _, ext in files} | set(film["kinds"]))
        film["files"] += [f for f, _ in files if f not in film["files"]]
        film["seconds"] = max(round((s.get("RunTimeTicks") or 0) / 10 ** 7) for s in i.get("MediaSources") or [{}]) \
            or film.get("seconds", 0)
    for key, film in found.items():
        twice = duplicates.of_film([film["name"], film.get("original", "")], every[key])
        if twice:
            film["twice"] = twice
    if others:
        log.info("%d films in Jellyfin are neither MKV nor MP4 and aren't in the list", others)
    return _by_name(found.values())


def _shows(shows, episodes) -> list[dict]:
    """[{"name", "year", "tmdb", "seasons": {"1": {"4": ["DVD"]}}, "each": {"1.4": [title, seconds]}}]. The numbers are those in your file names, as you
    count them; Jellyfin's own only when a name has none."""
    from discrip import duplicates
    from discrip.series import file_episodes, file_title
    from discrip.serverfilms import FROM
    every: dict[str, list] = {}                      # each show's files, of all the libraries it is in
    found = {i["Id"]: {**_about(i), "seasons": {}} for i in shows}
    for e in episodes:
        show, ext = found.get(e.get("SeriesId")), _kind({}, e)
        if show is None or not ext:                  # one that hasn't been made or bought has no file
            continue
        seconds = round((e.get("RunTimeTicks") or 0) / 10 ** 7)
        if seconds >= 40 * 60:                       # a film in the show is known by its length (showlinks.py)
            show["long"] = sorted({*show.get("long", []), seconds})
        code = file_episodes(_name(str(e["Path"])))
        coded = bool(code)
        if not code:
            season, first = e.get("ParentIndexNumber"), e.get("IndexNumber")
            if season is None or first is None:
                continue
            code = season, list(range(first, max(first, e.get("IndexNumberEnd") or first) + 1))
        titles = [str(e.get("Name") or ""), file_title(_name(str(e["Path"])))]       # Jellyfin may only say "Episode 14"
        show.setdefault("each", {})[f"{code[0]}.{code[1][0]}"] = [" | ".join(dict.fromkeys(t for t in titles if t)), seconds]
        every.setdefault(_key(show), []).append({"path": str(e["Path"]), "kind": FROM[ext], "season": code[0],
                                                 "numbers": code[1], "coded": coded})
        for n in code[1]:
            kinds = show["seasons"].setdefault(str(code[0]), {}).setdefault(str(n), [])
            if FROM[ext] not in kinds:
                kinds.append(FROM[ext])
                kinds.sort()
    for show in found.values():
        twice = duplicates.of_show(every.pop(_key(show), []))
        if twice:
            show["twice"] = twice
    return _by_name(s for s in found.values() if s["seasons"])


def fetch(base: str, username: str, password: str, stop=lambda: False) -> tuple[list[dict], list[dict], dict]:
    """(every film as serverfilms.films_in gives them, every show with its episodes, the user's rights in Jellyfin).
    Raises JellyfinError."""
    base = address(base)
    try:
        who = _ask(base, "/Users/AuthenticateByName", login={"Username": username, "Pw": password})
        me = who["AccessToken"], who["User"]["Id"]
        films = _films(_items(base, *me, "Movie", "MediaSources,ProviderIds,Path,OriginalTitle", stop, PAGE))
        shows = _shows(_items(base, *me, "Series", "ProviderIds,OriginalTitle", stop, PAGE),
                       _items(base, *me, "Episode", "Path", stop, EPISODES))
        return films, shows, who["User"].get("Policy") or {}
    except (KeyError, TypeError, AttributeError) as exc:
        raise JellyfinError(f"{base} answers, but not like Jellyfin does. Is the address right?") from exc


_refused: set[str] = set()       # logins Jellyfin said no to: not tried again by itself


def everything(cfg, stop=lambda: False, asked: bool = False) -> tuple[list[dict], list[dict]]:
    """(films, shows) with the login from Settings."""
    return _with_login(cfg, lambda *login: fetch(*login, stop)[:2], asked)


KEPT = "/DisplayPreferences/discrip-movies-in-shows?"
ANSWERS = "answers"


def share(cfg, merge) -> None:
    """Your answers in Movies in shows, the same on every PC. merge(what the server has, the ids of the server and the user) gives what it should have, or None
    when nothing is new. They are kept as a setting of DiscRip's own user. Raises JellyfinError."""
    def work(base, username, password):
        base = address(base)
        try:
            who = _ask(base, "/Users/AuthenticateByName", login={"Username": username, "Pw": password})
            path = KEPT + urllib.parse.urlencode({"userId": who["User"]["Id"], "client": "DiscRip"})
            kept = _ask(base, path, who["AccessToken"])
            try:
                theirs = json.loads((kept.get("CustomPrefs") or {}).get(ANSWERS) or "[]")
            except ValueError:
                theirs = []
            new = merge(theirs if isinstance(theirs, list) else [], f"{who['ServerId']} {who['User']['Id']}")
            if new is not None:
                kept["CustomPrefs"] = {**(kept.get("CustomPrefs") or {}), ANSWERS: json.dumps(new, ensure_ascii=False)}
                _ask(base, path, who["AccessToken"], send=kept)
        except (KeyError, TypeError, AttributeError) as exc:
            raise JellyfinError(f"{base} answers, but not like Jellyfin does. Is the address right?") from exc
    _with_login(cfg, work)


def _with_login(cfg, work, asked: bool = False):
    """work(address, username, password) with the login from Settings. One that was refused is only tried again when you ask
    for it."""
    from discrip import mailer
    jf = cfg.jellyfin
    try:
        password = mailer.load_password(cfg.state_dir, PASSWORD_FILE)
    except (mailer.MailError, OSError, ValueError) as exc:
        raise JellyfinError("The saved Jellyfin password can't be read. Type it again in Settings.") from exc
    login = hashlib.sha256(repr((address(jf.address), jf.username, password)).encode()).hexdigest()
    if login in _refused and not asked:
        raise LoginRefused("Jellyfin doesn't accept the username or password.")
    try:
        got = work(jf.address, jf.username, password)
    except LoginRefused:
        _refused.add(login)
        raise
    _refused.discard(login)
    return got


def try_it(base: str, username: str, password: str) -> str:
    """What the "Try it" button says when the login works. Raises JellyfinError."""
    if not address(base) or not username:
        raise JellyfinError("Fill in the address and the username first.")
    got, shows, may = fetch(base, username, password)
    text = (f"It works. DiscRip sees {len(got)} films: {sum('Blu-ray' in f['kinds'] for f in got)} on Blu-ray (MKV) "
            f"and {sum('Blu-ray' not in f['kinds'] for f in got)} only from DVD (MP4).")
    if shows:
        count = sum(len(s) for show in shows for s in show["seasons"].values())
        text += f" It also sees {len(shows)} TV shows with {count} episodes."
    missing = " and ".join(w for w, there in (("films", got), ("TV shows", shows)) if not there)
    if missing:
        text = (text if got or shows else "The login works.") + (
            f"\n\nThis user sees no {missing}. To give it more: in Jellyfin, Dashboard, Users, DiscRip, the Access tab, "
            "tick the libraries and press Save.")
    if may.get("IsAdministrator"):
        text += "\n\nThis user is an administrator in Jellyfin. DiscRip never changes your films or shows, but a user that isn't one is safer."
    elif may.get("EnableContentDeletion") or may.get("EnableContentDeletionFromFolders"):
        text += "\n\nThis user may delete films in Jellyfin. DiscRip never does, but turning that off is safer."
    return text
