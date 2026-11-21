# PLAN.md — DiscRip (MakeMKV + HandBrake automation)

## Goal
A cross-platform (Windows + Linux) command-line program that:
1. Detects a disc in the drive
2. Uses **MakeMKV** (`makemkvcon`) to rip the main movie to MKV, keeping only **Danish and English** audio and subtitle tracks
3. Uses **HandBrakeCLI** with **my own exported HandBrake preset** to compress it
4. Names, organizes and cleans up the files, then optionally ejects the disc and waits for the next one

## Tech choices
- **Language:** Python 3.11+ — same code on both OSes, easy subprocess handling, can be packaged to a single `.exe` / Linux binary with PyInstaller.
- **Interface:** CLI first (`discrip rip`, `discrip encode`, `discrip watch`). Optional GUI/web UI later.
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
rip_dir     = "D:/Rips/raw"        # temp MKV output
output_dir  = "D:/Movies"          # final compressed files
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

## Phases

### Phase 1 — Project skeleton + config
- Python package layout, `config.toml` loading with validation, logging to console + log file
- Tool detection per OS (`platform.system()`), friendly errors

### Phase 2 — MakeMKV wrapper
- `makemkvcon -r --cache=1 info disc:9999` → list drives; `makemkvcon -r info disc:0` → list titles
- Parse robot-mode output: `DRV:` (drives), `TINFO:` (titles, durations, sizes), `SINFO:` (track types + languages), `PRGV:` (progress)
- Apply the language selection rule (see above) before ripping; log which tracks will be kept
- Pick a title by `title_mode`, rip with
  `makemkvcon -r --progress=-same mkv disc:0 <titleId> <rip_dir> --minlength=<n>`
- Live progress bar from `PRGV`
- Restore MakeMKV settings afterwards

### Phase 3 — HandBrake wrapper
- Validate preset language settings; apply CLI override if needed
- Run HandBrakeCLI with the imported preset; parse `Encoding: task 1 of 1, 45.2 %` for progress + ETA
- Verify output exists and is non-empty before deleting the raw MKV

### Phase 4 — Naming + organizing
- Default name from the disc label, cleaned up (`THE_MATRIX` → `The Matrix`)
- `--name "..."` flag to override
- Final layout: `output_dir/Movie Name (Year)/Movie Name (Year).mkv` (Plex/Jellyfin friendly)

### Phase 5 — Pipeline + queue
- `discrip rip` → rip → encode → organize for one disc
- `discrip watch` → loop: wait for disc, rip, eject, queue encode in the background so the next disc can rip while the previous one encodes
- `discrip encode <folder>` → encode existing MKVs only
- Simple JSON queue file so interrupted encodes resume after a restart

### Phase 6 — Cross-platform details
- Eject: Windows via PowerShell/WMI, Linux via `eject /dev/sr0`
- Disc detection: Windows drive letter / Linux `/dev/sr*`, or poll `makemkvcon info disc:9999` on both
- `pathlib` everywhere, quote paths with spaces, clean Ctrl+C handling (kill child processes, restore MakeMKV settings)

### Phase 7 — Packaging
- PyInstaller single-file builds for Windows (`discrip.exe`) and Linux
- README: installing MakeMKV, HandBrakeCLI, exporting the preset, setting languages

### Phase 8 (optional) — GUI / web UI
- Small local web dashboard (FastAPI + simple page): queue, progress, history

## Testing
- Fake `makemkvcon` / `HandBrakeCLI` stubs that print sample robot-mode / progress output, so parsing and the pipeline can be tested without a real disc
- Stub disc includes Danish, English, German and untagged tracks — check only the right ones are kept
- Unit tests for: output parsers, selection-string builder, preset validator, name cleaner, settings backup/restore
- I'll test with real discs on both OSes myself

## Out of scope (for now)
- TV-series episode splitting (later: `title_mode = "all"` + episode naming)
- Per-disc manual track picking beyond the language rules
