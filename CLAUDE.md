# Working on DiscRip

DiscRip rips DVDs and Blu-rays with MakeMKV, encodes them with HandBrake and files them into a Jellyfin
library (films and TV series, with episode names from TMDB/IMDb). Read README.md, CHANGELOG.md and
docs/GUIDE.md before changing anything. The owner uses it on Windows from source (`pythonw`), so a code
change only takes effect after DiscRip is restarted.

## Rules from the owner

### Git, pushing and releases
- Commit or push only when the owner asks. The release of a big step is asked for once and for all (see below).
- **Every update to DiscRip raises the version**, on test branches too: the owner must see
  a new number every time there is something to update to. Write it in both `pyproject.toml` and
  `discrip/__init__.py`. Only the owner can change these rules.
  1. **Small, the 4th number** (0.7.0 → 0.7.0.1): a repaint. What is there gets better: a fix, wording, something
     moved, faster, a new colour, icon or sound.
  2. **Medium, the 3rd number** (0.7.0.4 → 0.7.1): quality of life. Something new that makes DiscRip nicer to use.
  3. **Big, the 2nd number** (0.7.3.1 → 0.8.0): a room torn down and built anew, or a new front door: the owner
     never uses DiscRip in the same way again. "Start a series", the e-mail when it's done and
     taking out Watch were big.
  4. **Unsure? Always the smaller one.** Tell the owner which size you chose and why. Cases already settled:
     - a new choice inside something that is there: small; a new thing of its own: medium;
     - a fix is always small, however bad the mistake or long the work; so are changes nobody can see;
     - something DiscRip now does by itself: medium. Big only when it takes over a main part of getting a disc into
       the library that the owner had to do (finding film names). Updating itself (not part of a disc) and
       scanning a new disc by itself (the owner still presses Rip disc) are medium;
     - DiscRip does something differently: small if it only makes the result more right, medium if it gives
       something new.
  5. **Removing something** has the size of the thing removed.
  6. **A pile is one update.** When the owner says yes to several things (like 20 ideas from the ideas list), start
     on the first at once, but leave the number alone until the whole pile is done. Then raise it once, by the
     biggest thing in the pile: all small, 4th; one medium, 3rd; one big, 2nd. What the owner says yes to
     meanwhile joins the pile: when everything is built, look at the list again, and only if nothing new is green
     or added is the pile done. Keep the pile on its own branch and put it in the test version all at once, so
     nothing new ever arrives under an old number.
     If an idea needs the owner's answer, ask right away and build the others meanwhile; the whole pile waits for
     it. An important fix (DiscRip doesn't work, can't update, or could lose something) doesn't
     wait: it goes out at once with its own number.
     **Small fixes and other single changes are collected too:** those made around the same time wait until
     everything being built is done, then go out together as one update with one new number, by the biggest thing
     in it. How sessions working side by side do that:
     - The waiting changes are on the branch `claude/next-update`. Start from it, and when your change passes its
       tests, merge the branch's newest into yours and push there. Never force it. Leave the number alone.
     - Is anybody else still building something for DiscRip? Then stop there; the last one to finish sends it.
     - The last one raises the number once, runs the tests on everything together, and pushes the same commit to
       the test version's branches and to `claude/next-update`.
     - An important fix is made on the test version itself, and then merged into `claude/next-update`.
     - Tell the owner that a change is ready and waiting, and tell them again when it can be updated to.
  7. **99 small updates make a medium, 99 medium make a big:** after 0.7.0.99 comes 0.7.1, after 0.7.99 comes 0.8.0.
     When a number goes up, the ones after it start again at 0.
  8. **The number never goes down, and none is used twice.** Work done side by side: whoever is merged last takes
     the next free number.
  9. **Notes, rules and tests** don't count. They wait on `claude/next-update` and go along with the next update:
     sent alone, DiscRip would offer an update with the same number.
  10. **1.0** is only for the owner to decide.
  - **`check_version.py` stops an update that has the old number.** Turn it on once in each copy, before the first
    push: `git config core.hooksPath .githooks`. Never go around it (`--no-verify`).
  - A situation these rules don't cover: ask the owner, don't guess.
- **When an update becomes a release on GitHub** (the owner, 2027-01-01):
  - **A big step, the 2nd number** (0.8.x → 0.9.0): release it as soon as the tests pass and the built program is checked,
    without waiting for the owner. It takes all the smaller updates before it along. Tell the owner that it is out.
  - **Any smaller update** (the 3rd or 4th number): a release of its own only after the owner has tried it and says so in Claude.
  - **1.0** is only for the owner to decide (rule 10 above).
  - The test version and the main PC get every update as before; that is where the owner tries it. A release uses the number
    DiscRip already has. What comes after a release is a new update.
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
