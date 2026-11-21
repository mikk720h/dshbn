# PLAN.md — DiscRip (MakeMKV + HandBrake automation)

## Goal
A cross-platform (Windows + Linux) command-line program that:
1. Detects a disc in the drive
2. Uses **MakeMKV** (`makemkvcon`) to rip the main movie, or all episodes of a **TV series** disc, to MKV, keeping only **Danish and English** audio and subtitle tracks
3. Uses **HandBrakeCLI** with **my own exported HandBrake preset** (optionally a separate one for series) to compress it
4. Names, organizes and cleans up the files, then optionally ejects the disc and waits for the next one

## Tech choices
- **Language:** Python 3.11+ — same code on both OSes, easy subprocess handling, can be packaged to a single `.exe` / Linux binary with PyInstaller.
- **Interface:** CLI first (`discrip rip`, `discrip encode`, `discrip watch`), then a native desktop GUI with **PySide6 (Qt)** in Phase 8. No web interface. Keep the core logic UI-independent so both the CLI and the GUI call the same functions.
- **Config:** one `config.toml` (next to the program, or `~/.config/discrip/` on Linux / `%APPDATA%\discrip\` on Windows).
- **Version control:** local git repo only — no GitHub.

## External tools (user installs these, not bundled)
| Tool | Windows default path | Linux |
|---|---|---|
| makemkvcon | `C:\Program Files (x86)\MakeMKV\makemkvcon64.exe` | `makemkvcon` on PATH |
| HandBrakeCLI | `HandBrakeCLI.exe` (separate download from the GUI) | `HandBrakeCLI` on PATH (`handbrake-cli` package or Flatpak) |
| ffprobe / mkvmerge (optional) | for verifying tracks after rip | same |

Auto-detect paths, allow overrides in config, and show a clear error if a required tool is missing.

## My HandBrake settings
- Export my preset from the HandBrake GUI: **Presets → Export** → `my-preset.json`, placed in the project folder.
- The program calls:
  `HandBrakeCLI --preset-import-file my-preset.json -Z "My Preset Name" -i input.mkv -o output.mkv`
- Config holds `preset_file` and `preset_name`. **No encoder settings are hardcoded.**

## config.toml (example)
```toml
[paths]
rip_dir     = "D:/Rips"            # temp MKV output (keep short — Windows path limits)
output_dir  = "D:/Movies"          # final compressed movies
series_dir  = "D:/TV"              # final compressed series
makemkvcon  = ""                   # blank = auto-detect
handbrake   = ""                   # blank = auto-detect

[makemkv]
min_length_seconds = 3600          # skip extras/trailers
drive = "disc:0"
title_mode = "longest"             # "longest" | "all" | "ask"
restore_makemkv_settings = true    # put back the user's own MakeMKV settings afterwards

[languages]
audio         = ["dan", "eng"]     # ISO 639-2 codes
subtitles     = ["dan", "eng"]
keep_untagged = true               # keep tracks with no language tag
preferred     = "dan"

[handbrake]
preset_file = "my-preset.json"
preset_name = "My Preset Name"
output_ext  = "mkv"
force_language_override = false    # pass language flags on the CLI even if the preset has them
series_preset_file = ""            # blank = use the movie preset
series_preset_name = ""

[series]
min_episode_seconds = 900          # 15 min — shorter titles are treated as extras
max_episode_seconds = 5400         # 90 min — longer titles are likely "play all"
naming = "{show} - S{season:02}E{episode:02} - {episode_title}"
rip_extras = false

[behavior]
delete_raw_after_encode = true
eject_when_done = true
naming = "{title} ({year})"
```

## Audio & subtitle languages (Danish + English)

### MakeMKV side
`makemkvcon` has no track-selection command-line flag; it uses MakeMKV's **default selection rule** from its settings. The program manages that setting:

- **Linux:** `~/.MakeMKV/settings.conf`
- **Windows:** registry `HKEY_CURRENT_USER\Software\MakeMKV` (same key names)

Values to write (generated from `[languages]`):
```
app_PreferredLanguage = "dan"
app_DefaultSelectionString = "-sel:all,+sel:video,+sel:((audio|subtitle)&(dan|eng|nolang)),-sel:mvcvideo,-sel:core"
```
Rule meaning: deselect everything → keep video → keep audio/subtitles in Danish, English or untagged → drop 3D (MVC) video and duplicate DTS core tracks.

Implementation notes:
- Build the selection string from config so more languages can be added later (separate audio/subtitle language lists → separate `+sel:(audio&(...))` and `+sel:(subtitle&(...))` clauses; drop `nolang` if `keep_untagged = false`).
- **Back up** the user's existing MakeMKV settings before changing them; restore on exit (including on Ctrl+C / crash) if `restore_makemkv_settings = true`.
- Check whether the installed makemkvcon supports `--profile=<file>`; if so, prefer a custom profile file over editing global settings.
- **Verify the selection-string syntax against the installed MakeMKV version** before relying on it.
- After ripping, verify tracks with `ffprobe` or `mkvmerge -J` (if available) and warn if no Danish/English audio was kept.

### HandBrake side
HandBrake re-selects tracks itself, so the preset must keep them too:
- In the GUI preset: **Audio → Selection Behavior** = "All matching selected languages" with Danish + English. **Subtitles → Selection Behavior** = same languages, "All matching selected languages", burn-in off. Re-export the JSON.
- The program reads the preset JSON and **warns** if `AudioLanguageList` / `SubtitleLanguageList` don't include `dan` and `eng`, or `AudioTrackSelectionBehavior` isn't `"all"`.
- CLI override (used when the preset doesn't match, or `force_language_override = true`):
  `--audio-lang-list dan,eng --all-audio --subtitle-lang-list dan,eng --all-subtitles`

## Picking the right title

Order of trust: **known_discs.json → TheDiscDB → heuristic scoring → ask me.**

### 1. TheDiscDB lookup (first choice)
TheDiscDB (thediscdb.com) is a community database that maps each title on a disc to what it actually is (main movie, extended cut, extras, episodes).

- **Identify the disc by ContentHash:** an MD5 over the *file sizes* of the disc's video files: `BDMV/STREAM/*.m2ts` on Blu-ray/UHD, `VIDEO_TS/*.VOB/IFO/BUP` on DVD. File sizes are readable from the mounted disc without decryption, so this takes milliseconds and doesn't need MakeMKV.
  - **Copy the exact algorithm** (file order, how sizes are serialized, upper/lowercase hex) from TheDiscDB's open-source code (github.com/TheDiscDb), and test it against a disc that's already in the database. Getting this wrong means nothing ever matches.
- **Look up the hash** with TheDiscDB's public GraphQL API. Get the endpoint and schema from the site/repo; don't guess field names.
- **Match titles by source playlist, not title number.** Title numbers differ between MakeMKV versions and min-length settings. Join on the source file name (`TINFO` attribute 16, e.g. `00800.mpls`) and double-check with duration (± a few seconds).
- **Use the result:** choose the title TheDiscDB marks as the main feature, and take the movie name + year from it for file naming (Phase 4). If there are several cuts (theatrical/extended), ask me which one, or use `preferred_cut` from config.
- **Fallbacks:** if the API is down, use the raw data repo (TheDiscDB's data repository on GitHub), cached locally and refreshed at most daily. If the disc isn't mounted or isn't in the database, fall through to scoring.
- **Be polite:** cache results in `cache/thediscdb/<hash>.json`, set a clear User-Agent (`DiscRip/1.0`), add a timeout of ~10 s, no retry loops. Support an optional API key in config in case one is ever required.

```toml
[thediscdb]
enabled = true
api_key = ""                 # not required today
preferred_cut = "ask"        # "ask" | "theatrical" | "extended"
```

### 2. Heuristic scoring (when TheDiscDB doesn't know the disc)
- Candidates: titles longer than `min_length_seconds` and within ~3% of the longest title's duration
- Collect per title from `TINFO`: duration (9), chapters (8), size in bytes (11), source playlist (16), segment count (25), segment map (26). Verify attribute IDs against real output.
- Score:
  - **Segment map in order** (rising numbers): big plus. Fake/obfuscated playlists use the same segments in scrambled order.
  - Has Danish/English audio + subtitles: plus
  - Higher chapter count: small plus (fakes often have 0–1)
  - Identical segment maps = same movie, keep one
- If the top two scores are close, or there are several in-order candidates (different cuts): **don't guess**.

### 3. Ask me / remember
- Interactive: print a table (title ID, duration, chapters, size, playlist, in-order yes/no, languages, TheDiscDB name if any) and let me pick.
- `watch` mode: rip all top candidates and flag the disc in the log instead of blocking the queue.
- Save the final choice to `known_discs.json` (keyed by ContentHash, plus disc label) so the same disc never needs deciding again. `--title <id>` overrides everything.

### 4. Verify after ripping
- `ffprobe` duration matches the chosen title within a few seconds, and the expected audio/subtitle tracks exist. Stop before encoding if not.

### Optional: contribute back
- For discs TheDiscDB doesn't have, save the output of `makemkvcon --minlength=0 -r info disc:0` to `logs/makemkv/<hash>.txt`, since that's the log TheDiscDB asks for when you contribute a disc. Print a hint telling me I can submit it. Never upload automatically.

## TV series support

### Movie or series?
- Mode chosen per disc: `--mode movie|series|auto` (CLI) or a **Movie / Series** toggle (GUI). Default `auto`.
- `auto`: TheDiscDB says what the disc is. Without a match, guess "series" when there are 3+ titles of similar length between `min_episode_seconds` and `max_episode_seconds`, and **ask me to confirm**.

### Season sessions (numbering across discs)
- A series is ripped as a **session**: I enter show name + season once (or TheDiscDB fills it in), then insert disc 1, 2, 3… and episode numbers continue where the previous disc stopped.
- Session state saved in `sessions/<show>-S<season>.json` (show, season, next episode number, discs done by ContentHash), so it survives restarts and inserting the same disc twice doesn't create duplicates.
- Commands: `discrip series start "Show Name" --season 1`, `discrip series status`, `discrip series end`. Option to set the starting episode manually (e.g. a disc that starts at episode 5).

### Picking episodes on a disc
1. **TheDiscDB match:** it says which title is which episode (season + episode number + episode title) and which are extras. Use it directly, matched by source playlist as for movies.
2. **No match (heuristics):**
   - Episode candidates: titles between `min_episode_seconds` and `max_episode_seconds`.
   - **Skip "play all" titles:** a title whose segment map contains the segments of other candidate titles, or whose length ≈ the sum of the others.
   - Remove duplicates (same segment map).
   - Order by title/playlist number, but treat this as a guess: disc order isn't always episode order.
3. **Review before ripping (always for series):** show the list of titles with proposed names (`S01E01`, `S01E02`…), durations, and "skipped: play all / extra / duplicate". I can reorder, rename, untick or change numbers before confirming. In `watch` mode without a TheDiscDB match: rip everything, but hold the final naming until I've reviewed it.

### Episode titles
- From TheDiscDB when matched.
- Optional fallback: TMDB (needs a free API key in config: `[tmdb] api_key = ""`). Look up the show once per session, fill in episode titles by season + episode number.
- Without either: `Show Name - S01E01.mkv` (no episode title).

### Ripping, encoding, naming
- Rip the selected titles in one MakeMKV run where possible (or one title at a time for clearer progress), with the same language rules as movies.
- Encode each episode as a separate queue item; use the series preset if set.
- Layout (Plex/Jellyfin): `series_dir/Show Name/Season 01/Show Name - S01E01 - Episode Title.mkv`
- Extras (if `rip_extras = true`): `series_dir/Show Name/Season 01/Extras/`
- Save the disc's episode mapping to `known_discs.json` like movies.
- Verify after ripping: each episode file's duration matches its title.

## Windows notes
- **Illegal file name characters:** Windows forbids `< > : " / \ | ? *` and names ending in a dot or space, plus reserved names (`CON`, `NUL`, `COM1`…). The name cleaner replaces them (`:` → ` -`, e.g. "Mission - Impossible") on **both** OSes, so the library looks the same everywhere.
- **No pop-up console windows:** when started from the GUI, run makemkvcon/HandBrakeCLI with `CREATE_NO_WINDOW` (or via `QProcess`), otherwise a black console window opens for every call.
- **MakeMKV settings in the registry:** backup/restore via `winreg` (`HKEY_CURRENT_USER\Software\MakeMKV`); Linux uses `~/.MakeMKV/settings.conf`. One interface, two implementations.
- **Disc drive letter:** map MakeMKV's `disc:N` to the drive letter (from the `DRV:` line / drive info) to read `X:\BDMV\STREAM` or `X:\VIDEO_TS` for the TheDiscDB ContentHash.
- **Long paths:** keep `rip_dir` short; use `\\?\` prefixed paths if a full path would exceed 260 characters; warn when it happens.
- **Encoding of output:** read subprocess output as UTF-8 with `errors="replace"` (disc labels and titles can contain odd characters; Windows consoles default to other code pages).
- **Antivirus / SmartScreen:** unsigned PyInstaller builds may be flagged. Prefer a **one-folder** build over one-file for Windows; document "More info → Run anyway" in the README.
- **Install notes in README:** Python from python.org (not the Microsoft Store), HandBrakeCLI is a separate download from the HandBrake GUI. No admin rights needed.

## Phases

### Phase 1 — Project skeleton + config
- Python package layout, `config.toml` loading with validation, logging to console + log file
- Tool detection per OS (`platform.system()`), friendly errors

### Phase 2 — MakeMKV wrapper
- `makemkvcon -r --cache=1 info disc:9999` → list drives; `makemkvcon -r info disc:0` → list titles
- Parse robot-mode output: `DRV:` (drives), `TINFO:` (titles, durations, sizes), `SINFO:` (track types + languages), `PRGV:` (progress)
- Apply the language selection rule (see above) before ripping; log which tracks will be kept
- Compute the ContentHash from the mounted disc and pick the title via **Picking the right title** (known_discs → TheDiscDB → scoring → ask), then rip with
  `makemkvcon -r --progress=-same mkv disc:0 <titleId> <rip_dir> --minlength=<n>`
- Live progress bar from `PRGV`
- Restore MakeMKV settings afterwards

### Phase 3 — HandBrake wrapper
- Validate preset language settings; apply CLI override if needed
- Run HandBrakeCLI with the imported preset; parse `Encoding: task 1 of 1, 45.2 %` for progress + ETA
- Verify output exists and is non-empty before deleting the raw MKV

### Phase 4 — Naming + organizing
- Name + year from TheDiscDB when matched; otherwise the disc label, cleaned up (`THE_MATRIX` → `The Matrix`)
- `--name "..."` flag to override
- Final layout: `output_dir/Movie Name (Year)/Movie Name (Year).mkv` (Plex/Jellyfin friendly)
- Name cleaner handles Windows-illegal characters and reserved names (see Windows notes)

### Phase 4b — TV series
- Implement everything in **TV series support**: mode detection, season sessions, episode picking (TheDiscDB → heuristics incl. play-all detection), review step, episode titles (TheDiscDB / optional TMDB), series naming + folders, per-episode queue items

### Phase 5 — Pipeline + queue
- `discrip rip` → rip → encode → organize for one disc
- `discrip watch` → loop: wait for disc, rip, eject, queue encode in the background so the next disc can rip while the previous one encodes
- `discrip encode <folder>` → encode existing MKVs only
- Simple JSON queue file so interrupted encodes resume after a restart

### Phase 6 — Cross-platform details
- Eject: Windows via PowerShell/WMI, Linux via `eject /dev/sr0`
- Disc detection: Windows drive letter / Linux `/dev/sr*`, or poll `makemkvcon info disc:9999` on both
- `pathlib` everywhere, quote paths with spaces, clean Ctrl+C handling (kill child processes, restore MakeMKV settings)
- Everything in **Windows notes** (no console pop-ups, registry settings, drive-letter mapping, long paths, UTF-8 output decoding)

### Phase 7 — Packaging
- PyInstaller builds: **one-folder** for Windows (`discrip.exe` + files, fewer antivirus false positives), single-file for Linux (redo after Phase 8 so the GUI is included)
- README: installing MakeMKV, HandBrakeCLI, exporting the preset(s), setting languages, TMDB key (optional), Windows SmartScreen note

### Phase 8 — Desktop GUI (PySide6 / Qt)
- PySide6 (LGPL, fine for closed-source). The GUI is a thin layer over the existing core; no logic duplicated.
- **Main window:** drive status, **Movie / Series toggle**, current rip progress, current encode progress + ETA, encode queue as a list.
- **Series session panel:** show name, season, next episode number, discs done; start/end session.
- **Episode review dialog:** list of titles with proposed `S01E01` names, durations and skip reasons; drag to reorder, edit names/numbers, untick titles, then confirm.
- **Title picker dialog:** when the program can't decide, show the candidate table (duration, chapters, playlist, segments in order, languages, TheDiscDB name) and let me click the right one. Replaces the CLI prompt when running in the GUI.
- **Settings window:** edit `config.toml` (paths, preset file, languages, TheDiscDB options).
- **Log tab:** live log output.
- **System tray icon** + notifications ("Rip done — insert next disc", "Encode finished").
- Ripping/encoding run in worker threads (`QThread` / `QProcess`) so the window never freezes; progress sent to the UI via Qt signals.
- Closing the window while jobs run: ask whether to minimize to tray or cancel (cancel = kill child processes + restore MakeMKV settings).
- `discrip gui` starts the GUI; CLI commands keep working.
- Packaged with PyInstaller as a windowed app (no console window on Windows).

## Testing
- Fake `makemkvcon` / `HandBrakeCLI` stubs that print sample robot-mode / progress output, so parsing and the pipeline can be tested without a real disc
- Stub disc includes Danish, English, German and untagged tracks — check only the right ones are kept
- Stub discs for title picking: normal disc, disc with 20 scrambled fake playlists, theatrical + extended cuts, DVD with a "play all" title
- TheDiscDB: ContentHash test against a known disc's file sizes; mocked API responses (match, no match, API down → data-repo fallback); title matching by playlist when title numbers differ
- Series stub discs: 4 episodes + "play all" + extras; episodes out of order on disc; same disc inserted twice in a session; disc 2 continuing numbering from disc 1
- Name cleaner: `Mission: Impossible`, `What If...?`, `AC/DC`, names ending in a dot, reserved names (`CON`)
- Unit tests for: output parsers, scoring, play-all detection, session numbering, selection-string builder, preset validator, name cleaner, settings backup/restore (registry + file)
- I'll test with real discs on both OSes myself

## Out of scope (for now)
- Multi-season discs / complete-series box sets with mixed seasons on one disc (handle manually in the review step for now)
- Anime-style absolute episode numbering
- Per-disc manual track picking beyond the language rules
