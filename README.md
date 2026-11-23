# DiscRip

**Put in a Blu-ray or DVD, get a properly named movie or TV episode out.**

DiscRip rips your discs with **MakeMKV**, keeps only the audio and subtitle languages you want (Danish and
English by default), compresses them with **your own HandBrake preset**, and files them the way Plex and
Jellyfin like:

```
D:/Movies/Alien (1979)/Alien (1979).mkv
D:/TV/Matador/Season 01/Matador - S01E03 - Title.mkv
```

It runs on Windows and Linux, has a desktop app and a command line, and can work unattended: insert a disc,
it rips, ejects and encodes in the background while you put in the next one.

## What it does for you

- **Finds the real movie** among the dozens of fake playlists many Blu-rays use.
- **Names it correctly**, using [TheDiscDB](https://thediscdb.com), TMDB and IMDb. Disc lengths are
  checked, so a remake is never mistaken for the original.
- **TV series across many discs**: episode numbers carry on from disc to disc, and you check the list before
  anything is ripped.
- **Keeps only the languages you want** and never burns subtitles into the picture.
- **Checks every file**: the raw rip is deleted only once the encoded file has the right length and tracks.
- **Copes with real-world discs**: double features, several episodes in one title, scratched discs.

---

## Quick start

### 1. Install the tools

DiscRip uses these free programs. Install them first; DiscRip finds them by itself.

| Tool | Needed? | Where to get it |
|---|---|---|
| **MakeMKV** | yes | [makemkv.com](https://www.makemkv.com/) |
| **HandBrakeCLI** | yes | [handbrake.fr](https://handbrake.fr/) → Downloads → *Command Line Version* (a separate download from the HandBrake app) |
| **MKVToolNix** or **FFmpeg** | recommended | [mkvtoolnix.download](https://mkvtoolnix.download/): lets DiscRip check every rip and encode |

On Linux: `makemkv-bin` + `makemkv-oss`, `handbrake-cli` (or the HandBrake Flatpak) and `mkvtoolnix` from
your package manager. Nothing needs admin rights on Windows.

### 2. Get DiscRip

- **Ready-made:** download the build and run `discrip-gui` (desktop app) or `discrip` (command line).
  The builds aren't code-signed, so Windows may say *"Windows protected your PC"*: click
  **More info → Run anyway**.
- **From source:** install Python 3.11 or newer (on Windows from python.org, not the Microsoft Store), then:

  ```
  git clone https://github.com/mikk720h/dshbn.git
  cd dshbn
  python -m discrip --help
  pip install PySide6          # only for the desktop app
  ```

### 3. Set it up

```
discrip init       # creates your config.toml
discrip check      # shows which tools it found and whether your settings are OK
```

Open `config.toml` (the desktop app has **File → Settings**) and set at least:

```toml
[paths]
rip_dir    = "D:/Rips"     # temporary raw files, keep this path short on Windows
output_dir = "D:/Movies"
series_dir = "D:/TV"

[handbrake]
preset_file = "my-preset.json"   # your preset, exported from HandBrake (Presets → Export)
preset_name = "My Preset Name"   # exactly as HandBrake shows it
```

**Optional:** for better names, get a free [TMDB API key](https://www.themoviedb.org/settings/api) and set
`[tmdb] api_key`. IMDb's data files are downloaded automatically in the background.

### 4. Rip your first disc

Put a disc in, then:

```
discrip scan       # look first: what's on the disc and what would be ripped (nothing is written)
discrip rip        # rip, encode and file it
```

If DiscRip isn't sure which title is the movie or what the film is called, it asks you.

---

## Everyday use

| You want to… | Run |
|---|---|
| See what's on a disc without ripping | `discrip scan` |
| Rip one disc | `discrip rip` |
| Rip a pile of discs, one after another | `discrip watch` (Ctrl+C stops; encodes resume next time) |
| Give the movie a name yourself | `discrip rip --name "Jagten (2012)"` |
| Pick the title yourself | `discrip rip --title 3` |
| Encode MKV files you already have | `discrip encode <file or folder>` |
| See or retry the encode queue | `discrip queue` / `discrip queue --retry` |
| Use the desktop app | `discrip-gui` (or `discrip gui`) |

### Ripping a TV series

```
discrip series start "Matador" --season 1
discrip rip        # disc 1 → S01E01–E04 (you check the list first)
discrip rip        # disc 2 carries on at E05
discrip series end
```

When TheDiscDB knows the box set, DiscRip finds the show and season by itself. If a disc in `watch` mode can't
be named, run `discrip series review` afterwards to name its episodes.

### The desktop app

`discrip-gui` does everything the commands do: drive status, **Rip disc** and **Watch** buttons, progress
with time left, and the encode queue (retry, rename, remove). When it can't decide, it shows a title
picker or an episode list you can reorder and edit. **File → Settings** edits your config.

---

## When something goes wrong

- **A file ends in `.CHECK-ME.mkv`:** the encode didn't pass the length or track check. The raw rip is
  kept, so nothing is lost. Look at the file, then retry with `discrip queue --retry`.
- **Wrong name or no name:** run `discrip scan` to see where the name came from, then rip with
  `--name "Title (Year)"`, or use **Rename…** in the desktop app afterwards.
- **A tool isn't found:** `discrip check` shows what's missing. Set its path in `config.toml` under `[paths]`.
- **The log:** `discrip.log` in `%APPDATA%\discrip\` (Windows) or `~/.config/discrip/` (Linux).

## Learn more

- [**Full guide**](docs/GUIDE.md): every setting, how titles and names are chosen, languages, series,
  where files are kept, and development.
- [`config.example.toml`](config.example.toml): every setting, explained.
