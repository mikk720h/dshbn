"""Stops an update that would arrive under an old version number (the owner's version rules, CLAUDE.md).

    python check_version.py <commit the test version is on> [<commit to send>]

`.githooks/pre-push` runs this by itself for the test version and for releases, once this folder has been told
to use it: git config core.hooksPath .githooks"""

import re
import subprocess
import sys

from discrip.zipupdate import _order, _version

# What the owner gets on the PC. Notes, rules and tests don't raise the number.
PROGRAM = ["discrip", "Start DiscRip.bat", "config.example.toml", "build.py", "pyproject.toml"]
GUARDED = ("refs/heads/master", "refs/heads/main",
           "refs/heads/claude/project-thread-9rygca", "refs/heads/claude/project-thread-kv74g9")


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise SystemExit(f"check_version: git {args[0]} failed: {r.stderr.strip()}")
    return r.stdout


def problem(old: str, new: str) -> str:
    """Why `new` may not replace `old` ("" when it may)."""
    before, after = (git("show", f"{c}:discrip/__init__.py") for c in (old, new))
    there, here = _version(before), _version(after)
    m = re.search(r'^version = "([^"]+)"', git("show", f"{new}:pyproject.toml"), re.M)
    if not m or m.group(1) != here:
        return f"pyproject.toml says {m.group(1) if m else 'nothing'}, discrip/__init__.py says {here}"
    if not git("diff", "--name-only", old, new, "--", *PROGRAM).strip():
        return ""
    if _order(after) <= _order(before):
        return f"DiscRip has changed, but the version is still {here} (it was {there}): raise it"
    return ""


def main() -> int:
    if sys.argv[1:] == ["--pre-push"]:            # git gives: local ref, local commit, remote ref, remote commit
        pushes = [line.split() for line in sys.stdin if line.strip()]
        pairs = [(p[3], p[1]) for p in pushes if p[2] in GUARDED and p[1].strip("0") and p[3].strip("0")]
    elif len(sys.argv) in (2, 3):
        pairs = [(sys.argv[1], sys.argv[2] if len(sys.argv) == 3 else "HEAD")]
    else:
        print(__doc__)
        return 2
    bad = [p for p in (problem(old, new) for old, new in pairs) if p]
    for p in bad:
        print("Stopped: " + p, file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
