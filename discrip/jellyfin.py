"""The films in Jellyfin, asked from Jellyfin itself: DiscRip never opens the folder they are in.

DiscRip logs in as a user you make for it in Jellyfin, one that isn't an administrator and only sees your films. It
sends two kinds of request: the login, and "which films are there". Nothing here can change the server. The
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


def _ask(base: str, path: str, token: str = "", login: dict | None = None):
    who = f'MediaBrowser Client="DiscRip", Device="DiscRip", DeviceId="discrip", Version="{__version__}"'
    headers = {"Authorization": who + (f', Token="{token}"' if token else ""), "Accept": "application/json",
               "User-Agent": f"DiscRip/{__version__}"}         # Python's own name is turned away by Cloudflare
    if login is not None:
        headers["Content-Type"] = "application/json"
    try:
        req = urllib.request.Request(base + path, headers=headers,
                                     data=None if login is None else json.dumps(login).encode("utf-8"))
        with _open(req, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode("utf-8"))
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


def fetch(base: str, username: str, password: str, stop=lambda: False) -> tuple[list[dict], dict]:
    """(every film as serverfilms.films_in gives them, the user's rights in Jellyfin). Raises JellyfinError."""
    from discrip.library import _name_year
    base = address(base)
    try:
        who = _ask(base, "/Users/AuthenticateByName", login={"Username": username, "Pw": password})
        token, user = who["AccessToken"], who["User"]
        found: dict[str, dict] = {}
        start, others = 0, 0
        while not stop():
            page = _ask(base, "/Items?" + urllib.parse.urlencode({
                "userId": user["Id"], "Recursive": "true", "IncludeItemTypes": "Movie",
                "CollapseBoxSetItems": "false", "Fields": "MediaSources,ProviderIds,Path,OriginalTitle",
                "EnableImages": "false", "EnableUserData": "false", "SortBy": "SortName",
                "StartIndex": start, "Limit": PAGE}), token)
            items = page["Items"]
            for i in items:
                name, year = _name_year(i.get("Name") or "")
                year = i.get("ProductionYear") or year
                tmdb = str((i.get("ProviderIds") or {}).get("Tmdb") or "")
                tmdb = int(tmdb) if tmdb.isdigit() else None
                files = []
                for s in i.get("MediaSources") or [{}]:
                    ext = _kind(s, i)
                    if ext:
                        path = str(s.get("Path") or i.get("Path") or "").replace("\\", "/").rsplit("/", 1)[-1]
                        files.append((path if path.lower().endswith(ext) else f"{path or name}{ext}", ext))
                if not files:
                    others += 1
                    continue
                film = found.setdefault(str(tmdb) if tmdb else f"{name.casefold()}|{year}", {
                    "name": name, "year": year, "tmdb": tmdb, "kinds": [], "files": []})
                original = i.get("OriginalTitle") or ""
                if original and original != name:
                    film["original"] = original
                from discrip.serverfilms import FROM
                film["kinds"] = sorted({FROM[ext] for _, ext in files} | set(film["kinds"]))
                film["files"] += [f for f, _ in files if f not in film["files"]]
            start += len(items)
            if not items or start >= page.get("TotalRecordCount", 0):
                break
    except (KeyError, TypeError, AttributeError) as exc:
        raise JellyfinError(f"{base} answers, but not like Jellyfin does. Is the address right?") from exc
    if others:
        log.info("%d films in Jellyfin are neither MKV nor MP4 and aren't in the list", others)
    return (sorted(found.values(), key=lambda f: (f["name"].casefold(), f["year"] or 0)),
            user.get("Policy") or {})


_refused: set[str] = set()       # logins Jellyfin said no to: not tried again by itself


def films(cfg, stop=lambda: False, asked: bool = False) -> list[dict]:
    """The films with the login from Settings. One that was refused is only tried again when you ask for it."""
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
        got = fetch(jf.address, jf.username, password, stop)[0]
    except LoginRefused:
        _refused.add(login)
        raise
    _refused.discard(login)
    return got


def try_it(base: str, username: str, password: str) -> str:
    """What the "Try it" button says when the login works. Raises JellyfinError."""
    if not address(base) or not username:
        raise JellyfinError("Fill in the address and the username first.")
    got, may = fetch(base, username, password)
    text = (f"It works. DiscRip sees {len(got)} films: {sum('Blu-ray' in f['kinds'] for f in got)} on Blu-ray (MKV) "
            f"and {sum('Blu-ray' not in f['kinds'] for f in got)} only from DVD (MP4).")
    if not got:
        text = "The login works, but this user sees no films. Give it your film library in Jellyfin."
    if may.get("IsAdministrator"):
        text += "\n\nThis user is an administrator in Jellyfin. DiscRip only reads, but a user that isn't one is safer."
    elif may.get("EnableContentDeletion") or may.get("EnableContentDeletionFromFolders"):
        text += "\n\nThis user may delete films in Jellyfin. DiscRip never does, but turning that off is safer."
    return text
