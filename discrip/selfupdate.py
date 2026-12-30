"""Update DiscRip itself: is a newer version on GitHub, and get it when DiscRip closes.

DiscRip runs from its git folder (`pythonw -m discrip gui`), so an update is a fast-forward of that
folder to GitHub's master, or to the newest of the test branch it is on. It is only done when it is
safe: a git folder on master, main or a branch that came from GitHub, no changes of your own to DiscRip's files (your own extra files, like my-preset.json, don't count), and
nothing running. A folder that came from a GitHub zip (no git) is updated by zipupdate, with the same
rules. The built Windows program is not updated here: it says where to
download the new version instead."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from discrip import proc, zipupdate
from discrip.logsetup import log

RELEASES = "https://github.com/mikk720h/dshbn/releases/latest"
REMOTE_BRANCH = "master"
_VERSION_RE = re.compile(r'__version__\s*=\s*"([^"]+)"')


@dataclass
class Update:
    current: str          # the version running now ("0.12.1")
    latest: str           # the version on GitHub ("0.12.2"; "" when it can't be read)
    commits: int          # how many changes the folder is behind

    def text(self) -> str:
        new = f"DiscRip {self.latest}" if self.latest and self.latest != self.current else "A new DiscRip"
        return f"{new} is ready (you have {self.current})."


def source_dir() -> Path | None:
    """The folder DiscRip's source is in: a git folder or an unpacked GitHub zip (None: the built program)."""
    if getattr(sys, "frozen", False):
        return None
    root = Path(__file__).resolve().parent.parent
    return root if (root / ".git").exists() or (root / "pyproject.toml").is_file() else None


def _is_zip_copy(root: Path) -> bool:
    return not (root / ".git").exists() and (root / "pyproject.toml").is_file()


def _git(root: Path, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    git = shutil.which("git")
    if git is None:
        raise OSError("git isn't installed (or not on the PATH)")
    # Windows can't keep a file's "may be run" mark, so with core.fileMode on, git calls such a file changed
    return proc.capture([git, "-C", str(root), "-c", "core.fileMode=false", *args], timeout=timeout)


def _current_version() -> str:
    from discrip import __version__
    return __version__


def head_commit(root: Path | None = None) -> str:
    """The commit DiscRip's folder is on ("" when it can't tell)."""
    root = root or source_dir()
    if root is None:
        return ""
    if _is_zip_copy(root):
        return zipupdate.read_marker(root).get("commit", "")
    try:
        r = _git(root, "rev-parse", "HEAD")
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def folder_newer(started: str, root: Path | None = None) -> str:
    """The commit DiscRip's folder is on when that is later than `started`, else "" (no internet used)."""
    root, now = root or source_dir(), head_commit(root)
    if root is None or not started or not now or now == started:
        return ""
    if _is_zip_copy(root):
        return now
    try:
        return now if _git(root, "merge-base", "--is-ancestor", started, now).returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def opens(root: Path | None = None) -> str:
    """Can the DiscRip in the folder start? "" when it can, else what is wrong with it."""
    root = root or source_dir()
    try:
        r = subprocess.run([sys.executable, "-c", "import discrip.gui.app, discrip.gui.mainwindow"], cwd=str(root),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=120, **proc.child_flags())
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    lines = (r.stderr or "").strip().splitlines()
    return "" if r.returncode == 0 else lines[-1][:200] if lines else f"it stopped with code {r.returncode}"


def _branches(root: Path) -> list[str]:
    """The GitHub branches this folder may follow, best first: master, or the test branch it is on and
    then master (once the test is over). None for a branch that never was on GitHub."""
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch in ("master", "main"):
        return [REMOTE_BRANCH]
    known = _git(root, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}").returncode == 0
    return [branch, REMOTE_BRANCH] if known else []


def _newer(root: Path, branches: list[str]) -> tuple[str, int]:
    """The first branch that is ahead of this folder and can simply be moved to, and by how many changes."""
    for b in branches:
        if _git(root, "merge-base", "--is-ancestor", "HEAD", f"origin/{b}").returncode != 0:
            continue
        r = _git(root, "rev-list", "--count", f"HEAD..origin/{b}")
        behind = int(r.stdout.strip() or 0) if r.returncode == 0 else 0
        if behind > 0:
            return b, behind
    return "", 0


def look(root: Path | None = None) -> tuple[Update | None, str]:
    """Fetch from GitHub and say whether this folder is behind: (the update, or None; why it couldn't
    tell, or ""). Never raises."""
    root = root or source_dir()
    if root is None:
        return None, f"This copy of DiscRip can't update itself: download the new version from {RELEASES}"
    if _is_zip_copy(root):
        try:
            found = zipupdate.newer(root)
            if found and found[1] == bad_update():
                return None, ""
            return (Update(_current_version(), zipupdate.remote_version(found[1]), found[2]) if found else None), ""
        except (OSError, ValueError, KeyError) as exc:
            return None, f"GitHub couldn't be reached: {exc}"
    try:
        branches = _branches(root)
        if not branches:
            return None, "DiscRip's folder is on a branch that isn't on GitHub"
        fetched, problem = [], ""
        for b in branches:
            r = _git(root, "fetch", "--quiet", "origin", f"+refs/heads/{b}:refs/remotes/origin/{b}")
            if r.returncode == 0:
                fetched.append(b)
            else:
                problem = (r.stderr or r.stdout).strip()[-200:]
        if not fetched:
            return None, f"GitHub couldn't be reached: {problem}"
        target, behind = _newer(root, fetched)
        if not target or _git(root, "rev-parse", f"origin/{target}").stdout.strip() == bad_update():
            return None, ""
        r = _git(root, "show", f"origin/{target}:discrip/__init__.py")
        m = _VERSION_RE.search(r.stdout or "") if r.returncode == 0 else None
        return Update(_current_version(), m.group(1) if m else "", behind), ""
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return None, str(exc)


def check(root: Path | None = None) -> Update | None:
    """The newer DiscRip on GitHub. None: up to date, or it can't tell. Never raises."""
    found, problem = look(root)
    if problem:
        log.info("Update check: %s", problem)
    return found


def apply(root: Path | None = None) -> tuple[bool, str]:
    """Bring the folder up to what look() fetched (fast-forward only). (done, what happened)."""
    root = root or source_dir()
    if root is None:
        return False, f"This copy of DiscRip can't update itself: download the new version from {RELEASES}"
    if _is_zip_copy(root):
        try:
            zipupdate.update(root)
            return True, f"DiscRip is updated to {zipupdate.local_version(root) or 'the newest version'}"
        except (OSError, ValueError, KeyError, zipupdate.ZipUpdateError) as exc:
            return False, f"DiscRip couldn't be updated: {exc}"
    try:
        branches = _branches(root)
        if not branches:
            return False, "DiscRip's folder is on a branch that isn't on GitHub: not updated"
        mine = _git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip()
        if mine:
            files = ", ".join(line.split(None, 1)[-1] for line in mine.splitlines()[:3])
            return False, f"DiscRip's own files have changes in them ({files}): not updated, so nothing is lost"
        target, _ = _newer(root, branches)
        r = _git(root, "merge", "--ff-only", f"origin/{target or branches[0]}")
        if r.returncode != 0:
            return False, "git couldn't update DiscRip's folder: " + (r.stderr or r.stdout).strip()[-200:]
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return False, f"DiscRip couldn't be updated: {exc}"
    m = _VERSION_RE.search((root / "discrip" / "__init__.py").read_text(encoding="utf-8", errors="replace"))
    return True, f"DiscRip is updated to {m.group(1) if m else 'the newest version'}"


def restart_command() -> list[str]:
    """The command that started this DiscRip ('pythonw -m discrip gui'), to start it again."""
    argv = list(getattr(sys, "orig_argv", []) or [])
    if argv:
        return [sys.executable, *argv[1:]]
    return [sys.executable, *sys.argv]


# --------------------------------------------------------------------------- a new version that can't open

OPENED = "DISCRIP_OPENED"               # the new DiscRip writes this file once its window is open
BAD_FILE = "bad_update.json"


def bad_update() -> str:
    """The commit that couldn't open here and was taken back: it isn't offered again (a later one is)."""
    from discrip.config import user_config_dir
    try:
        return str(json.loads((user_config_dir() / BAD_FILE).read_text(encoding="utf-8")).get("commit") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def say_opened() -> None:
    """The window is open: the DiscRip that started this one needs to do nothing."""
    path = os.environ.pop(OPENED, "")
    if path:
        try:
            Path(path).write_text("open", encoding="utf-8")
        except OSError:
            pass


def take_back(root: Path, before: str) -> str:
    """Put the version before the update back. The commit taken away, "" when it couldn't be."""
    if _is_zip_copy(root):
        return zipupdate.undo(root)
    now = head_commit(root)
    if not before or now == before or _git(root, "merge-base", "--is-ancestor", before, now).returncode != 0:
        return ""
    return now if _git(root, "reset", "--keep", before).returncode == 0 else ""      # --keep: never over your changes


def restart_guarded(before: str, wait: float = 120) -> bool:
    """Start the updated DiscRip and stay until its window is open. When it stops before that, the version `before`
    is put back and started instead. This is still the old DiscRip, so nothing in the new one can break it.
    False: the update was taken back."""
    from discrip import notes
    from discrip.config import user_config_dir
    root, state = source_dir(), user_config_dir()
    opened, said = state / "opened.tmp", state / "update-error.txt"
    if root is None or not before:
        restart()
        return True
    try:
        state.mkdir(parents=True, exist_ok=True)
        opened.unlink(missing_ok=True)
        with open(said, "wb") as err:
            p = restart(env={**os.environ, OPENED: str(opened)}, stderr=err)
    except OSError:
        restart()
        return True
    end = time.monotonic() + wait
    while time.monotonic() < end and not opened.is_file():
        code = p.poll()
        if code is not None and not opened.is_file():
            if code == 0:                                # it closed as it should (another DiscRip was open)
                break
            lines = said.read_text(encoding="utf-8", errors="replace").strip().splitlines()
            why = lines[-1][:200] if lines else f"it stopped with code {code}"
            version = zipupdate.local_version(root)
            try:
                gone = take_back(root, before)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                log.error("The version before couldn't be put back: %s", exc)
                gone = ""
            if not gone:
                log.error("DiscRip %s can't open: %s", version, why)
                return True
            back = zipupdate.local_version(root)
            log.error("DiscRip %s can't open (%s): %s is put back.", version, why, back)
            (state / BAD_FILE).write_text(json.dumps({"commit": gone, "why": why}), encoding="utf-8")
            notes.add(state, f"DiscRip {version} couldn't open, so {back} was put back. It isn't offered again; the "
                             f"next version is. What it said: {why}")
            restart()
            return False
        time.sleep(0.2)
    for f in (opened, said):
        try:
            f.unlink(missing_ok=True)
        except OSError:                                  # the new DiscRip still holds it
            pass
    return True


def restart(root: Path | None = None, env: dict | None = None, stderr=subprocess.DEVNULL) -> subprocess.Popen:
    """Start DiscRip again, on its own (this one is closing)."""
    cmd = restart_command()
    flags = {}
    if proc.IS_WINDOWS:
        flags["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    else:
        flags["start_new_session"] = True
    log.info("Starting DiscRip again: %s", subprocess.list2cmdline(cmd))
    return subprocess.Popen(cmd, env=env, cwd=str(root or source_dir() or Path.cwd()), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=stderr, close_fds=True, **flags)
