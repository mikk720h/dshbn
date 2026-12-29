"""Update a DiscRip folder that came from a GitHub zip (no git needed).

A small file in the folder (.discrip-copy.json) remembers which branch and commit the files came from and
what each file looked like, so changes of your own are noticed and never overwritten. The files an update
replaces are kept in .discrip-backup, and put back if the update fails halfway."""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable

REPO = "mikk720h/dshbn"
MASTER = "master"
MARKER = ".discrip-copy.json"
BACKUP = ".discrip-backup"
UNDO = "_undo.json"                      # in BACKUP: how to go back to the version before
_VERSION_RE = re.compile(r'__version__\s*=\s*"([^"]+)"')
_NUMBERING_RE = re.compile(r"^NUMBERING\s*=\s*(\d+)", re.M)

Fetch = Callable[[str], bytes]


class ZipUpdateError(Exception):
    pass


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "DiscRip"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()
    except http.client.HTTPException as exc:         # cut off halfway
        raise OSError(f"the download was cut off ({exc})") from exc


def read_marker(root: Path) -> dict:
    try:
        data = json.loads((root / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("commit") else {}


def _write_marker(root: Path, branch: str, commit: str, files: dict[str, bytes]) -> None:
    data = {"branch": branch, "commit": commit,
            "files": {n: hashlib.sha256(b).hexdigest() for n, b in sorted(files.items())}}
    tmp = root / (MARKER + ".new")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, root / MARKER)


def _version(text: str) -> str:
    m = _VERSION_RE.search(text)
    return m.group(1) if m else ""


def _order(text: str) -> tuple[int, ...]:
    """Which of two DiscRips is the later one: the way versions are counted first, then the number."""
    m = _NUMBERING_RE.search(text)
    return (int(m.group(1)) if m else 1, *(int(n) for n in re.findall(r"\d+", _version(text))))


def _local_init(root: Path) -> str:
    return (root / "discrip" / "__init__.py").read_text(encoding="utf-8", errors="replace")


def local_version(root: Path) -> str:
    return _version(_local_init(root))


def _api(path: str, fetch: Fetch):
    return json.loads(fetch(f"https://api.github.com/repos/{REPO}/{path}"))


def _commit_of(branch: str, fetch: Fetch) -> str:
    return _api("commits/" + urllib.parse.quote(branch, safe=""), fetch)["sha"]


def remote_version(commit: str, fetch: Fetch = _fetch) -> str:
    return _version(_remote_init(commit, fetch))


def _remote_init(commit: str, fetch: Fetch) -> str:
    return fetch(f"https://raw.githubusercontent.com/{REPO}/{commit}/discrip/__init__.py").decode("utf-8", "replace")


def newer(root: Path, fetch: Fetch = _fetch) -> tuple[str, str, int] | None:
    """(branch, commit, how many changes) when GitHub has something newer: on the branch this copy came
    from, or else on master once master has everything this copy has. None: up to date."""
    marker = read_marker(root)
    if not marker:                       # a plain zip download: only a later version counts as newer
        commit = _commit_of(MASTER, fetch)
        return (MASTER, commit, 1) if _order(_remote_init(commit, fetch)) > _order(_local_init(root)) else None
    for branch in dict.fromkeys((marker.get("branch") or MASTER, MASTER)):
        try:
            commit = _commit_of(branch, fetch)
            if commit == marker["commit"]:
                continue
            diff = _api(f"compare/{marker['commit']}...{commit}", fetch)
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 422) and branch != MASTER:
                continue                 # the test is over and its branch is gone
            raise
        if diff.get("status") == "ahead":
            return branch, commit, int(diff.get("ahead_by") or 1)
    return None


def download(commit: str, fetch: Fetch = _fetch) -> dict[str, bytes]:
    """Every file of DiscRip at `commit`, checked to be whole."""
    try:
        with zipfile.ZipFile(io.BytesIO(fetch(f"https://codeload.github.com/{REPO}/zip/{commit}"))) as z:
            files = {}
            for info in z.infolist():
                if info.is_dir():
                    continue
                path = PurePosixPath(PurePosixPath(info.filename).as_posix().partition("/")[2])
                if not path.parts or ".." in path.parts or path.is_absolute() or re.search(r"[\\:]", str(path)):
                    raise ZipUpdateError(f"the download has a file with an odd name: {info.filename}")
                files[str(path)] = z.read(info)              # also checks the file's checksum
    except zipfile.BadZipFile as exc:
        raise ZipUpdateError(f"the download is damaged ({exc})") from None
    if "discrip/__init__.py" not in files or "pyproject.toml" not in files:
        raise ZipUpdateError("the download isn't a whole DiscRip")
    return files


def changed_files(root: Path) -> list[str]:
    """DiscRip's own files that were changed here since they were downloaded."""
    out = []
    for name, digest in (read_marker(root).get("files") or {}).items():
        p = root / name
        if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() != digest:
            out.append(name)
    return out


def remember(root: Path, branch: str, commit: str, fetch: Fetch = _fetch) -> list[str]:
    """Note where a copy that is already here came from. Files that differ from GitHub's are returned
    (and count as your own changes from then on)."""
    _write_marker(root, branch, commit, download(commit, fetch))
    return changed_files(root)


def install(root: Path, branch: str, commit: str, files: dict[str, bytes]) -> None:
    """Put `files` in place. On any error everything is put back as it was."""
    old = read_marker(root).get("files") or {}
    write = {n: b for n, b in files.items() if not (root / n).is_file() or (root / n).read_bytes() != b}
    gone = [n for n in old if n not in files and (root / n).is_file()]
    backup = root / BACKUP
    if backup.exists():
        shutil.rmtree(backup)
    backup.mkdir()
    kept, new = [], []
    try:
        for n in [*write, *gone]:
            if (root / n).is_file():
                (backup / n).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(root / n, backup / n)
                kept.append(n)
            else:
                new.append(n)
        for n, data in write.items():
            p = root / n
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + ".new")
            tmp.write_bytes(data)
            os.replace(tmp, p)
        for n in gone:
            (root / n).unlink()
        marker = (root / MARKER).read_text(encoding="utf-8") if (root / MARKER).is_file() else None
        (backup / UNDO).write_text(json.dumps({"new": new, "marker": marker, "commit": commit}), encoding="utf-8")
        _write_marker(root, branch, commit, files)
    except OSError as exc:
        for n in kept:
            shutil.copy2(backup / n, root / n)
        for n in write:
            (root / n).with_name((root / n).name + ".new").unlink(missing_ok=True)
        for n in new:
            (root / n).unlink(missing_ok=True)
        raise ZipUpdateError(f"the files couldn't be replaced, so they were put back: {exc}") from exc


def undo(root: Path) -> str:
    """Put the version before the last update back. The commit that was taken away ("" when there is nothing to undo)."""
    backup = root / BACKUP
    try:
        how = json.loads((backup / UNDO).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if how.get("commit") != read_marker(root).get("commit"):
        return ""
    for p in sorted(backup.rglob("*")):
        rel = p.relative_to(backup)
        if p.is_file() and rel.as_posix() != UNDO:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, root / rel)
    for n in how.get("new") or []:
        (root / n).unlink(missing_ok=True)
    if how.get("marker") is None:
        (root / MARKER).unlink(missing_ok=True)
    else:
        (root / MARKER).write_text(how["marker"], encoding="utf-8")
    (backup / UNDO).unlink()
    return how["commit"]


def update(root: Path, fetch: Fetch = _fetch) -> bool:
    """Get and install what newer() finds. False: there was nothing newer."""
    mine = changed_files(root)
    if mine:
        raise ZipUpdateError(f"DiscRip's own files have changes in them ({', '.join(mine[:3])}): not updated, "
                             "so nothing is lost")
    found = newer(root, fetch)
    if found is None:
        return False
    branch, commit, _ = found
    install(root, branch, commit, download(commit, fetch))
    return True
