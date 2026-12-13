"""Update DiscRip itself: is a newer version on GitHub, and get it when DiscRip closes.

DiscRip runs from its git folder (`pythonw -m discrip gui`), so an update is a fast-forward of that
folder to GitHub's master. It is only done when it is safe: a git folder on master (or main), no
changes of your own to DiscRip's files (your own extra files, like my-preset.json, don't count), and
nothing running. The built Windows program (no git folder) is not updated here: it says where to
download the new version instead."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from discrip import proc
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
    """DiscRip's own git folder, when it runs from one (not the built program)."""
    if getattr(sys, "frozen", False):
        return None
    root = Path(__file__).resolve().parent.parent
    return root if (root / ".git").exists() else None


def _git(root: Path, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    git = shutil.which("git")
    if git is None:
        raise OSError("git isn't installed (or not on the PATH)")
    return proc.capture([git, "-C", str(root), *args], timeout=timeout)


def _current_version() -> str:
    from discrip import __version__
    return __version__


def check(root: Path | None = None) -> Update | None:
    """Fetch GitHub's master and say whether this folder is behind it. None: up to date, or it can't
    tell (not a git folder, no git, offline). Never raises."""
    root = root or source_dir()
    if root is None:
        return None
    try:
        r = _git(root, "fetch", "--quiet", "origin", REMOTE_BRANCH)
        if r.returncode != 0:
            log.info("Update check: git fetch failed: %s", (r.stderr or r.stdout).strip()[-200:])
            return None
        r = _git(root, "rev-list", "--count", f"HEAD..origin/{REMOTE_BRANCH}")
        behind = int(r.stdout.strip() or 0) if r.returncode == 0 else 0
        if behind <= 0:
            return None
        r = _git(root, "show", f"origin/{REMOTE_BRANCH}:discrip/__init__.py")
        m = _VERSION_RE.search(r.stdout or "") if r.returncode == 0 else None
        return Update(_current_version(), m.group(1) if m else "", behind)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.info("Update check: %s", exc)
        return None


def apply(root: Path | None = None) -> tuple[bool, str]:
    """Bring the folder up to GitHub's master (fast-forward only). (done, what happened)."""
    root = root or source_dir()
    if root is None:
        return False, f"This copy of DiscRip isn't a git folder: download the new version from {RELEASES}"
    try:
        branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if branch not in ("master", "main"):
            return False, f"DiscRip's folder is on the branch '{branch}', not master: not updated"
        mine = _git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip()
        if mine:
            files = ", ".join(line[3:] for line in mine.splitlines()[:3])
            return False, f"DiscRip's own files have changes in them ({files}): not updated, so nothing is lost"
        r = _git(root, "merge", "--ff-only", f"origin/{REMOTE_BRANCH}")
        if r.returncode != 0:
            return False, "git couldn't update DiscRip's folder: " + (r.stderr or r.stdout).strip()[-200:]
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"DiscRip couldn't be updated: {exc}"
    m = _VERSION_RE.search((root / "discrip" / "__init__.py").read_text(encoding="utf-8", errors="replace"))
    return True, f"DiscRip is updated to {m.group(1) if m else 'the newest version'}"


def restart_command() -> list[str]:
    """The command that started this DiscRip ('pythonw -m discrip gui'), to start it again."""
    argv = list(getattr(sys, "orig_argv", []) or [])
    if argv:
        return [sys.executable, *argv[1:]]
    return [sys.executable, *sys.argv]


def restart(root: Path | None = None) -> None:
    """Start DiscRip again, on its own (this one is closing)."""
    cmd = restart_command()
    flags = {}
    if proc.IS_WINDOWS:
        flags["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    else:
        flags["start_new_session"] = True
    log.info("Starting DiscRip again: %s", subprocess.list2cmdline(cmd))
    subprocess.Popen(cmd, cwd=str(root or source_dir() or Path.cwd()), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, **flags)
