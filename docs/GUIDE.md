# DiscRip — full guide

The complete reference. New to DiscRip? Start with the short [README](../README.md).

Rip Blu-rays and DVDs with **MakeMKV**, keeping only **Danish and English** audio and subtitles, compress
them with **your own HandBrake preset**, and file them Plex/Jellyfin-style. It works the same on Windows and
Linux, handles movies and TV series, and can run unattended: insert a disc and it rips, ejects, and encodes in
the background while you insert the next one.

```
discrip rip        # one disc: rip -> encode -> organize
discrip watch      # keep going: wait for disc, rip, eject, queue the encode, repeat
discrip encode X   # encode MKVs you already have
```

---

## 1. Install the tools (not bundled)

| Tool | Windows | Linux |
|---|---|---|
| **MakeMKV** | [makemkv.com](https://www.makemkv.com/) installer (gives `makemkvcon64.exe`) | `makemkv-bin` + `makemkv-oss` (distro/AUR/PPA), or build from makemkv.com |
| **HandBrakeCLI** | A **separate download** from the HandBrake GUI: handbrake.fr → Downloads → *Command Line Version*. Unzip `HandBrakeCLI.exe` next to `discrip.exe` or into `C:\Program Files\HandBrake\` | `handbrake-cli` package, or the Flatpak `fr.handbrake.ghb` (found automatically) |
| mkvmerge *(optional)* | [MKVToolNix](https://mkvtoolnix.download/) | `mkvtoolnix` package |
| ffprobe *(optional)* | FFmpeg | `ffmpeg` package |

mkvmerge or ffprobe lets DiscRip **check every rip and encode**: the length must match the title, and
Danish/English audio must be present. Without them those checks are skipped, so install one.

Nothing needs admin rights. Tools are auto-detected; set a path in `config.toml` `[paths]` to override.
`discrip check` shows what it found.

### Running DiscRip
* **Prebuilt:** `discrip.exe` (Windows, in the `discrip` folder) or `discrip` (Linux, one file).
* **From source:** Python 3.11+ (Windows: from **python.org**, not the Microsoft Store), then in this folder:
  `python -m discrip ...` (no packages needed for the CLI). The GUI additionally needs `pip install PySide6`.

**Windows SmartScreen / antivirus:** the builds aren't code-signed, so Windows may say *"Windows protected your
PC"*. Click **More info → Run anyway**. The Windows build is a folder rather than a single .exe because
single-file builds trigger far more antivirus false positives.

## 2. Configure

```
discrip init          # writes config.toml to %APPDATA%\discrip\ or ~/.config/discrip/
```
`config.toml` is also found next to the program or in the folder you run it from. Every setting is explained
in [`config.example.toml`](../config.example.toml). The important ones:

```toml
[paths]
rip_dir    = "D:/Rips"      # temporary raw MKVs - keep it short on Windows (260-character path limit)
output_dir = "D:/Movies"
series_dir = "D:/TV"

[languages]
audio     = ["dan", "eng"]  # ISO 639-2 codes; add more later, e.g. "swe"
subtitles = ["dan", "eng"]
keep_untagged = true        # keep tracks without a language tag
duplicate_audio     = "all" # two+ tracks in one language: "all", "first" or "ask"
duplicate_subtitles = "all"

[handbrake]
preset_file = "my-preset.json"
preset_name = "My Preset Name"
```

### Export your HandBrake preset
1. In the HandBrake GUI, select your preset, then open the **Audio** tab → **Selection Behavior**: choose
   *All matching selected languages* and add **Danish** and **English** (add *Undetermined* too if you want to
   keep untagged tracks).
2. **Subtitles** tab → **Selection Behavior**: the same languages, *All matching selected languages*,
   **Burn-In: None**.
3. Save the preset, then use **Presets → Export** to save it as `my-preset.json` in this folder (or anywhere,
   and point `preset_file` at it).
4. Set `preset_name` to the name exactly as HandBrake shows it.

**Subtitles are never burned into the picture.** HandBrake's own presets have *Burn in Blu-ray/DVD subtitles*
switched on, which burns the first subtitle in even when Burn-In is set to None, and then you can't turn it
off. DiscRip encodes with a temporary copy of your preset that has burn-in off, so every subtitle stays a
track you can switch on and off. Your preset file is not changed.

DiscRip never hard-codes encoder settings. It reads the preset and **warns** if its language settings would
drop Danish/English tracks. In that case it adds `--audio-lang-list dan,eng --all-audio --subtitle-lang-list
dan,eng --all-subtitles` for you (`force_language_override = true` always adds them).

The preset is picked by disc type: `preset_name` for Blu-ray (BD-ROM), `dvd_preset_name` for DVDs. TV series
use the same choice unless you set `series_preset_name` (blank or `"auto"` = by disc type). Leave
`preset_file` blank to use the presets you made in the HandBrake window. With `output_ext = "auto"` each
file gets its preset's own container (an MP4 preset makes `.mp4`).

### Several tracks in the same language
Many discs have two English audio tracks (the movie and a commentary) or two subtitle tracks in one language.
`duplicate_audio` and `duplicate_subtitles` in `[languages]` (also in **Settings → Languages**) decide what
happens:

* `all` (default): keep them all.
* `first`: keep only the first track of each language. That is normally the main track.
* `ask`: before ripping, DiscRip lists the tracks (codec, channels, *commentary*, ...) and you tick the ones
  to keep. On a series disc you're asked once, not for every episode. In `watch` mode nobody is asked, so the
  first one is kept.

Forced subtitles are counted separately from the full subtitles in the same language, so `first` never
throws the full ones away. The choice is applied at the HandBrake step with exact track numbers, and your
preset's audio settings (encoder, bitrate, mixdown) are passed along for each track. If the ripped file
doesn't contain the tracks the scan predicted, DiscRip keeps all of them and logs a warning instead of
guessing.

### TMDB and IMDb (optional)
For names TheDiscDB doesn't have (episode titles, and films it doesn't know), get a free API key or
API Read Access Token at [themoviedb.org](https://www.themoviedb.org/settings/api) and set `[tmdb] api_key`.

`[imdb] enabled = true` (the default) also uses IMDb's own data files. They are about 250 MB, downloaded once
in the background and refreshed weekly; until they are in, IMDb simply has no answer.

## 3. Use it

| Command | What it does |
|---|---|
| `discrip check` | Validate config, list the tools found, check the preset |
| `discrip scan` | Dry run: show the title table and what would be ripped |
| `discrip rip [--name "Jagten (2012)"] [--title 3] [--mode movie\|series] [--no-encode]` | One disc |
| `discrip watch` | Unattended: rip, eject, and encode in the background; Ctrl+C stops (encodes resume next time) |
| `discrip encode <file or folder> [--name ...] [--delete]` | Encode existing MKVs (sources are kept unless `--delete`) |
| `discrip queue [--retry] [--clear] [--clear-failed] [--run]` | Show/retry the encode queue |
| `discrip series start "Show" --season 1 [--episode 5]` / `status` / `rename "New name" [--season N]` / `end` / `review` | TV seasons across discs |
| `discrip gui` | Desktop GUI |

Results: `D:/Movies/Alien (1979)/Alien (1979).mkv`, `D:/TV/Matador/Season 01/Matador - S01E03 - Title.mkv`.
The raw MKV is deleted only after the encode is **verified** (it exists, has the right length and the right
tracks). If verification fails, the encode is kept as `*.CHECK-ME.mkv` and the raw file stays.

### Desktop GUI
`discrip-gui` (or `discrip gui`) does everything the commands do:
* **Main window:** drive status, a *Detect / Movie / Series* switch, **Rip disc** and **Watch**, rip and encode
  progress with ETA, and the encode queue: retry failed, clear failed, clear finished, and **Rename…** /
  **Remove** for the selected entry (also on right-click). Renaming a finished movie renames its file and
  folder. Removing an entry never deletes files.
* When DiscRip can't decide, it opens the **title picker** (the same table as the CLI) or the **episode review**
  (drag to reorder, tick/untick, edit numbers and titles).
* **Series** tab: start, **rename** or end a season session, see the discs done, and review unattended discs.
  Renaming changes the show name and/or season and moves the episodes that are queued or already encoded.
* **File → Settings** edits `config.toml`. Your comments in the file are kept, and nothing is saved if a value
  is invalid.
* **Log** tab, tray icon, and notifications ("Rip done — insert next disc", "Encode finished").
* If you close the window while a job is running, you can minimise to the tray or cancel. Cancelling stops
  MakeMKV/HandBrake and restores your MakeMKV settings; an interrupted encode resumes next time.

On first start without a `config.toml` the GUI creates one from the example. Open Settings to fill it in.

### How the right title is chosen
Discs often hide the movie among dozens of fake playlists. DiscRip decides in this order:

1. **known_discs.json**: you already decided for this disc before.
2. **[TheDiscDB](https://thediscdb.com)**: the disc is identified by its *ContentHash* (file sizes on the
   mounted disc, no decryption) and matched title by title on the source playlist. That gives the main
   feature, the movie name and year, and episode numbers for series. If the API is down, its GitHub data
   repository is used instead.
3. **Scoring**: real playlists play their segments (almost) in order, fake ones scramble them. Chapter count
   and wanted languages also count.
4. **Ask you**: if it's close or there are several cuts (theatrical/extended), you get a table and pick. In
   `watch` mode all top candidates are ripped and the disc is flagged in the log. Set
   `[thediscdb] preferred_cut` to `theatrical` or `extended` to never be asked about cuts.

`--title N` overrides all of this. For a disc TheDiscDB doesn't know yet, its MakeMKV log is saved under
`logs/makemkv/<hash>.txt` in the DiscRip folder in case you want to contribute it. Nothing is uploaded
automatically.

### How the film's name is found
1. **[TheDiscDB](https://thediscdb.com)** knows the disc: its name and year are used.
2. **TMDB, then IMDb**, by the disc's label: only an exact name match counts ("Alien", not "Aliens"), and the
   listed length has to fit the main title, so a remake or namesake is never picked. *The Thing* on a
   109-minute disc is the 1982 film, not the 2011 one.
3. **Films in a series box** (for example *Death (True)²* and *The End of Evangelion* on the last disc of
   *Neon Genesis Evangelion*): TMDB is searched for the show's films and the one whose length fits each film
   is picked, each film only once. Because the name isn't matched here, the length must fit closely (about
   5 minutes) **and IMDb's length must agree too**. If IMDb disagrees, the next film is tried. If IMDb doesn't
   know the film, the name is only offered as a suggestion when you're asked; in `watch` mode the film is
   flagged so you can name it later with **Rename…**.
4. Otherwise the disc's own label is used, or you type the name.

`discrip scan` shows the names it found and whether TMDB and IMDb agree.

### TV series
```
discrip series start "Matador" --season 1
discrip rip        # disc 1 -> S01E01-E04, you review the list first
discrip rip        # disc 2 continues at E05
discrip series end
```
A session stays active until you end it, also after closing DiscRip. When you rip with a session active,
DiscRip asks *"Continue the series session 'Matador' season 1?"*. Answer **No** to end it and type a new show
name. (In `watch` mode nobody is asked, so the session continues.) Typed the wrong name? Use
`discrip series rename "Right Name"` or **Rename…** in the Series tab.
Before ripping you always get a review list where you can untick titles, reorder them, renumber them and type
titles. Play-all titles, duplicates and extras are detected and skipped (`rip_extras = true` puts extras in
`Season 01/Extras/`). In `watch` mode, a disc without a TheDiscDB match is ripped completely, but its final
names wait until you run `discrip series review`. Inserting the same disc twice in a session is detected.

### Languages in MakeMKV
`makemkvcon` has no track-selection flag, so DiscRip writes its rule into MakeMKV's settings for the duration
of the rip and **puts your own settings back afterwards**. This also happens on Ctrl+C, and on the next start
if the program was killed. Your settings are in `~/.MakeMKV/settings.conf` on Linux and in the registry at
`HKCU\Software\MakeMKV` on Windows; only `app_DefaultSelectionString` and `app_PreferredLanguage` are touched.
The generated rule:
```
-sel:all,+sel:video,+sel:((audio|subtitle)&(dan|eng|nolang)),-sel:mvcvideo,-sel:core
```
Don't change MakeMKV preferences in the MakeMKV GUI while DiscRip is ripping. If your MakeMKV version rejects
the rule, DiscRip stops before ripping and tells you; you can then set `[makemkv] selection_rule` yourself.
`selection_method = "profile"` passes the rule as a `--profile` file instead of touching your settings.

## Where things are kept
`%APPDATA%\discrip\` (Windows) or `~/.config/discrip/` (Linux), override with the `DISCRIP_HOME` environment
variable:
`discrip.log`, `queue.json`, `known_discs.json`, `sessions/`, `cache/thediscdb/`, `logs/makemkv/`.

## Development
```
python -m unittest discover -s tests -t .      # or: pytest
python build.py                                # PyInstaller build: Windows dist/windows/DiscRip/, Linux dist/
                                               # (pip install pyinstaller, + PySide6 for discrip-gui)
```
The tests use fake `makemkvcon`, `HandBrakeCLI` and `mkvmerge` programs (`tests/stubs/`) and need no disc
drive. The fake makemkvcon applies the selection rule the way MakeMKV does, so the tests check that only the
right tracks survive. Fixtures from TheDiscDB, including the official ContentHash test vectors and a real
MakeMKV 1.18.4 log, are described in `tests/fixtures/README.md`.
