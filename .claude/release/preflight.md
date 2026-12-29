# Before a DiscRip release

The rules in `CLAUDE.md` ("Git, pushing and releases") come first. These files say how the release skill
follows them. Say what you're doing in plain words before anything slow, and give the owner's answers a
real wait: only the owner approves a release.

## Can this computer release at all?

A release carries the Windows program, so it can only be made on Windows. Run:

```bash
python -c "import sys, PyInstaller, PySide6; print(sys.platform, sys.version.split()[0], PySide6.__version__)"
gh auth status
```

**Stop the release before changing anything** if the first word isn't `win32`, if an import fails, or if
`gh` isn't signed in. In the cloud, say that the release has to be made on the owner's PC.

## What is being released?

```bash
git fetch origin --tags
git status --short --branch
git merge-base --is-ancestor origin/master HEAD && echo "contains the last release"
git log origin/master..HEAD --oneline
```

- The release is the commit that is checked out (HEAD), often a test branch. Don't switch branches in the
  owner's folder: DiscRip runs from it.
- **Stop** if "contains the last release" isn't printed: pushing would drop something already released.
- **Stop and ask** if a tracked file has uncommitted changes, unless it is the version left from a release
  that was broken off.
- `Downloads - Shortcut.lnk` and `my-preset.json` are the owner's own. Leave them alone, never add them.
- List what is new since the last release in plain words. If project notes say something hasn't been tried
  with a real disc, say so, so the owner can decide.

## The version (phase 2)

Every change already raises the version when it is made (the rule is in `CLAUDE.md`), so the release normally
uses the number that is in the files. Don't raise it once more just because it is a release.

- Read the commits since the last release. If a change didn't raise the number, raise it now by the rule:
  small (nothing new, only better), the 4th number; medium (new, but DiscRip could do without it), the 3rd;
  big (it changes how someone uses DiscRip from now on, or is a really big redesign), the 2nd.
- Numbers used only on a test branch are simply skipped in the list of releases. That is fine.
- **The tag is `new-vX.Y.Z`**, for every release from 0.7.1.2 on. Versions were counted differently up to
  0.12.2.1, so tags like `v0.7.2` and `v0.8.0` already belong to old releases. Those tags stay where they are:
  never move, delete or reuse one. The number itself has no `new-`: not in the program, the changelog, the zip
  or the release's title.
- The skill's own idea of major/minor/patch doesn't count here.

Tell the owner the number and why, and let them confirm it. It must be the same in **both** `pyproject.toml`
and `discrip/__init__.py`:

```bash
python -c "import tomllib, discrip; v = tomllib.load(open('pyproject.toml', 'rb'))['project']['version']; print(v, discrip.__version__); assert v == discrip.__version__"
```

**Stop** if `git ls-remote --tags origin "refs/tags/new-vX.Y.Z"` prints anything: a published tag is never moved
or used again.

## Simplify (phase 3)

At most the version lines are uncommitted at this point, so there is nothing to simplify. Don't let
`/simplify` rewrite code that is already committed: that code would ship without having been tried.

## Tests (phase 4)

The suite takes about 8 minutes; say so before starting it. If only `test_newwindow` errors, and only while
cleaning up its temporary folder, run `python -m unittest tests.test_newwindow` alone. If that passes, the
tests passed. Anything else that fails stops the release.

## README and guide (phase 5)

Put everything new since the last release into `README.md` ("What it does for you", "The desktop app",
"When something goes wrong") and check that `docs/GUIDE.md` agrees. Compare the repository's About text with
what DiscRip now does; if it needs changing, show the new text together with the release notes.
