# Commit, build, publish (replaces phases 9, 10 and 11)

Start only after the owner has approved the notes. A big step (0.8.x → 0.9.0) doesn't wait for that: the owner approved
those for good (CLAUDE.md). DiscRip's order is different from the skill's: the
Windows program is built and checked **before** anything is pushed. Follow the steps here and mark phases 10
and 11 done; don't run their commands as well.

Shell variables don't last between commands, so write the values out. `X.Y.Z` is the new version.
The git tag is `new-vX.Y.Z`; everything people read says `vX.Y.Z` (why: `preflight.md`, "The version").

## 1. Changelog and notes

Put the approved section into `CHANGELOG.md` above the newest one. Then make a folder outside the project for
this release (called `REL` below, for example `../DiscRip-release-X.Y.Z`). It must not exist already. Save in it:

- `notes.md`: that same section, saved as UTF-8.
- `commit.txt`: `vX.Y.Z: <the release in one line>`, an empty line, then what changed. Add the attribution
  lines the session asks for.

## 2. Commit and tag, on this computer only

```bash
git add pyproject.toml discrip/__init__.py CHANGELOG.md README.md docs/GUIDE.md
git status --short
git commit -F REL/commit.txt
git tag -a new-vX.Y.Z -m "DiscRip vX.Y.Z"
```

Check the status before committing: nothing else may be staged. Never use `git add -A` or `git add .`.

## 3. Build from the tag

The build takes a few minutes; say so first. The separate checkout keeps the owner's own files out.

```bash
git worktree add --detach REL/src new-vX.Y.Z
cd REL/src && python build.py
```

## 4. Check the built program

```bash
REL/src/dist/windows/DiscRip/discrip.exe --version
```

- It must print `discrip X.Y.Z`.
- Start `discrip-gui.exe` from the same folder with `DISCRIP_HOME` set to a new empty folder in `REL`, so it
  can't touch the owner's queue. See that the window opens, then close only that window. If a DiscRip that is
  already open keeps it from starting, tell the owner instead of closing theirs.
- Check that what the new features need is in the folder (sounds, presets, Qt parts).

## 5. Make the zip

From `REL`. It leaves out HandBrakeCLI.exe (GPL; the README tells people to download it) and stops if the
owner's preset got in:

```bash
python - X.Y.Z <<'PY'
import sys, zipfile
from pathlib import Path

version = sys.argv[1]
base = Path("src/dist/windows")
files = [p for p in sorted((base / "DiscRip").rglob("*"))
         if p.is_file() and p.name.lower() != "handbrakecli.exe"]
names = [p.relative_to(base).as_posix() for p in files]
assert not any(n.lower().endswith("my-preset.json") for n in names), "the owner's preset is in the build"
for need in ("discrip.exe", "discrip-gui.exe", "README.md", "config.example.toml", "docs/GUIDE.md"):
    assert f"DiscRip/{need}" in names, f"{need} is missing"
out = f"DiscRip-{version}-windows.zip"
with zipfile.ZipFile(out, "x", zipfile.ZIP_DEFLATED) as z:
    for path, name in zip(files, names):
        z.write(path, name)
print(out, len(names), "files", round(Path(out).stat().st_size / 1e6), "MB")
PY
```

**If anything in steps 3 to 5 is wrong, stop.** Nothing has been published yet. Tell the owner, and take back
the local commit and tag only after checking that the tag isn't on GitHub.

## 6. Publish

From the project folder. The first command moves `master` and `main` to the same commit and sends the tag, or
does none of it:

```bash
git push --atomic origin HEAD:refs/heads/master HEAD:refs/heads/main refs/tags/new-vX.Y.Z
gh release create new-vX.Y.Z REL/DiscRip-X.Y.Z-windows.zip --title "DiscRip vX.Y.Z" --notes-file REL/notes.md --verify-tag --latest
```

If the push is refused, stop and say why; never force it. If only the second command fails, the version is out
without its zip: say so and try that command again.
