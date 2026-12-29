# Working on DiscRip

DiscRip rips DVDs and Blu-rays with MakeMKV, encodes them with HandBrake and files them into a Jellyfin
library (films and TV series, with episode names from TMDB/IMDb). Read README.md, CHANGELOG.md and
docs/GUIDE.md before changing anything. The owner uses it on Windows from source (`pythonw`), so a code
change only takes effect after DiscRip is restarted.

## Rules from the owner

### Git, pushing and releases
- Commit or push only when the owner asks.
- **Every change to DiscRip raises the version**, in the same commit, on test branches too (not only at a
  release). Write it in both `pyproject.toml` and `discrip/__init__.py`. How much:
  - **small**, the 4th number (0.7.1 → 0.7.1.1): nothing new, only better. A mistake fixed, wording,
    something moved to another place, something that got faster (a much faster rip too);
  - **medium**, the 3rd number (0.7.1.2 → 0.7.2): something new that DiscRip could do without. Quality of
    life, or a very small addition;
  - **big**, the 2nd number (0.7.2 → 0.8.0): it changes how someone uses DiscRip from now on, like "Start a
    series" or an e-mail when something is done. A really big redesign of the program is big too.

  To choose, ask in this order: Will the owner use DiscRip differently from now on, or is its design
  fundamentally changed? Yes: big. Is anything new? Yes: medium. Otherwise: small. If it is still
  a close call, take medium, and tell the owner which size you chose and why.

  - **Several changes at once** (one piece of work, sent together) are one step, and the biggest decides. But 5
    or more small ones count as one medium, and 5 or more medium ones as one big.
  - **Removing something** has the size of the thing removed.
  - **Version 1.0** is only for the owner to decide.

  The numbers after the raised one start over, and 9 is followed by 10 (0.7.9 → 0.7.10). Work done side by
  side: whoever is merged last takes the next free number. Changes only to notes, rules or tests don't count.
- **Every push to `master`/`main` is a release.** Check the version (above), add the version's section to
  `CHANGELOG.md`, commit, `git tag -a new-vX.Y.Z`, then push `master`, `main` (kept equal to `master`) and
  the tag: `git push origin master:main master new-vX.Y.Z`. The tag starts with `new-` because versions were
  counted differently up to 0.12.2.1, and tags like `v0.7.2` belong to those old releases.
- Each release on GitHub carries the built Windows program as a zip: `python build.py` from a clean
  checkout of the tag (a `git worktree`, so no uncommitted work gets in), copy `dist/windows/DiscRip`
  **without HandBrakeCLI.exe** (GPL; the README tells users to download it), zip it as
  `DiscRip-X.Y.Z-windows.zip` and `gh release create new-vX.Y.Z <zip> --title "DiscRip vX.Y.Z"
  --notes-file <the CHANGELOG section> --verify-tag --latest`. Check the built program has what the new
  features need before releasing.
- Never move or reuse a published tag.
- **README and CHANGELOG are written at commit/push time**, not after every change: put everything new
  since the last release into README.md ("What it does for you", "The desktop app", "When something goes
  wrong") and CHANGELOG.md, and keep the GitHub repository's About text current.
- **Releases with the claude-release skill** follow `.claude/release/`. Where the skill says something else,
  those files and this one win: DiscRip is built and checked before anything is pushed.
- Never commit `Downloads - Shortcut.lnk` or `my-preset.json` (the owner's own files in the folder).
- Write commit messages and release notes to a file and use `-F` / `--notes-file` (Windows shells mangle
  "∙" and quotes in inline text).

### How to work
- Break work into many small steps and say what you're doing ("now X, next Y") before anything slow
  (the test suite takes ~8 minutes, `build.py` a few). The owner wants to see how far you are.
- Explain things in plain words; the owner isn't a programmer.
- Ask before anything outward-facing (posting, deleting files you didn't make, changing the owner's
  library or settings). Stop only processes you started.
- Keep the owner's personal details (e-mail, names) out of anything sent outside.

### The app
- **Colours:** green means done and nothing else (finished steps, episodes in the library). Work in
  progress, ripping and encoding alike, is blue; waiting is grey/outline; missing or failed is red.
- **Don't propose copying every disc first** to avoid MakeMKV rescanning the disc for each title (about
  80 s a title on Blu-ray). The owner declined that twice; if a scan is slow, explain that it's MakeMKV's
  own step. (The copy DiscRip makes for a DVD episode MakeMKV cuts short is a different, narrow case: only
  when the disc's index shows part of an episode is missing.)

## Tests
`python -m unittest discover -s tests` (pytest isn't used). `tests/__init__.py` points `DISCRIP_HOME` at
a temporary folder. `test_newwindow` sometimes errors in its temp-folder cleanup on Windows; it passes
when run alone.

## What a cloud session can't do
Discs, the drive, MakeMKV, HandBrake, the Jellyfin library (`Z:\`) and DiscRip's state
(`%APPDATA%\DiscRip`: queue, sessions, known discs, log) are only on the owner's PC. In the cloud, work on
the code and tests; leave anything about a real disc or the library to a session on the PC.
