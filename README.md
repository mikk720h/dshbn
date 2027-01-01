# DiscRip

**Put in a Blu-ray or DVD, get a properly named movie or TV episode out.**

DiscRip rips your discs with **MakeMKV**, keeps only the audio and subtitle languages you want (Danish and
English by default), compresses them with **your own HandBrake preset**, and files them the way Plex and
Jellyfin like:

```
D:/Movies/Alien (1979) [imdbid-tt0078748] [tmdbid-348]/Alien (1979).mkv
D:/TV/Matador/Matador - S01E03 - Title.mkv
```

It runs on Windows and Linux, has a desktop app and a command line, and can work unattended: insert a disc,
it rips, ejects and encodes in the background while you put in the next one.

> **Version numbers are counted in a new way, starting after 0.12.2.1.** A big change raises the 2nd number,
> something new the 3rd, and a fix the 4th. Counted that way DiscRip is at 0.8, so the next version has a
> lower number than 0.12.2.1 but is newer. Older versions keep the numbers they had.

## What it does for you

### Finds and names what's on the disc
- **Finds the real movie** among the dozens of fake playlists many Blu-rays use, and asks you when a disc
  has several cuts (theatrical, extended).
- **Names it correctly** with [TheDiscDB](https://thediscdb.com), TMDB and IMDb. Lengths are checked, so a
  remake is never mistaken for the original, and a name found by length alone is double-checked on IMDb.
- **Disc labels of initials are read too**: `JD_MTM_EURO` becomes *Jeff Dunham: Minding the Monsters* (2012),
  found by a title with those initials whose length fits. IMDb's TV specials and videos are searched as well,
  so most stand-up and concert DVDs are found.
- **Wrong film?** If a film got the wrong name, search TMDB/IMDb, paste an IMDb number, or type the name
  yourself. The file and folder change to it, even while the disc rips, and the disc is remembered, so it is
  named right the next time.
- **Tells movies from TV** by the disc and its name, and asks when it isn't sure. A film you put in during a
  series session is ripped as a film, not as the next episode.
- **Double features and box-set films**: two films in one playlist come out as two properly named films.
- **Bonus short films**: the short on many Disney, Pixar and DC discs (Paperman on *Wreck-It Ralph*, The
  Phantom Stranger on *Superman: Red Son*) is found by itself and ripped as a film of its own,
  `Movies/Paperman (2012)/Paperman (2012).mkv`. A disc of shorts only (Pixar Short Films Collection) gives
  every short its own name, gathered in one folder.
- **Checks the length against TMDB**: a main title much shorter than the film is the wrong playlist (another
  title is taken) or gets flagged.
- **Films on two discs** (old DVDs of long films) become part1 and part2, and are joined into one file when
  both are encoded.
- **The IMDb and TMDB ids in the folder name** (`[imdbid-tt0078748] [tmdbid-348]`), next to the year, so Jellyfin or Plex never mix up namesakes or remakes.
- **Several cuts of one film become one film in Jellyfin**: click what each version is (Standard,
  Theatrical, Cinematic, Director's, Extended or Alternative Cut, or type a name) and its place in the list.
  Jellyfin then shows one film with a version menu, in your order, and plays number 1.
- **Posters** of the movie or show while it rips and encodes.
- **An XXX warning before adult films**: choose a short warning video in Settings, and a film TMDB marks
  "adult" gets it joined onto its start after the encode. The **Add XXX warning** button adds it to any film,
  also one that's already finished. The file becomes `Name (Year) - XXX.mkv`, so Jellyfin shows it too. The
  warning's picture is held still while **a red ring burns down like a fuse with the seconds counting down**
  (20 seconds by default, `xxx_warning_seconds`), then it fades out and the film starts. Only the warning
  is encoded; the film isn't encoded again.

### TV series
- **The right show, not a namesake**: the show's name and year are checked against the disc, and a show is
  never newer than its disc (*Firefly*, 2002, is never mistaken for *Firefly Wedding*, 2025). If the poster
  still shows the wrong one, click **Wrong poster?** and pick the right show.
- **A disc label of the show's initials gets the real name**: `HIMYM_S1_D1` files its episodes under
  `TV/How I Met Your Mother/`, not `TV/Himym/`, and the next `HIMYM_S1_D2` carries on the same season
  without asking, even when its scan finds only a few titles.
- **Episodes are checked against the season's real episode list** on TMDB (DVD order when there is one):
  a title within 4 minutes of the episode at that place is that episode, two in a row within 5 minutes
  become a double episode (`S01E01-E02`), and anything else is an extra, noted as a *possible episode*
  when it might be one. Extras never become episodes, and a double episode is never taken for a film.
- **Which episode is it really? The subtitles are read and checked.** Right after a disc is ripped, each
  episode's Danish and English subtitles are read as text and held up against TMDB's summary of every episode
  (*Halloween* said seven times is *The Slutty Pumpkin*), together with the files' lengths, for the whole
  season at once. Titles that surely hold each other's episodes swap names by themselves (the *How I Met Your
  Mother* DVDs have *The Duel* before *Matchmaker*), the disc remembers it, and right-click → **Undo name
  swap** takes it back. DiscRip asks you only when the evidence leans one way without being solid.
  Right-click finished episodes → **Check episodes…** checks the files you already have and lists what to
  fix, with a **Fix the names** button; three or more episodes in a ring are put right too. A swap is only
  trusted when it fits the disc order (episode 10 isn't on disc 1) and TMDB's lengths. Needs Tesseract,
  which Subtitle Edit brings.
- **Episodes MakeMKV cuts short are ripped whole.** Some DVDs (*How I Met Your Mother* season 4) hold an
  episode in two parts that MakeMKV reads only the first of: 5 minutes of a 20-minute episode. DiscRip reads
  the disc's own index, sees it, and rips the whole episode from a copy of the disc whose index it mends.
  It only does this when the index shows a part is missing; on a normal disc nothing is copied.
- **The episode count you type is kept**: say a disc has 8 episodes and DiscRip won't rip 7. When only a
  "play all" title is on the disc, it is cut into that many episodes at its chapters, also when the
  episodes are of uneven length (*Murder Drones*); a disc named for a show with one long title is taken as
  a series.
- **One episode?** in the review: select two titles you think are one episode between them, and DiscRip
  tells you by their lengths and where they are on the disc.
- **Split into episodes** in the review: a title the disc plays as one episode but IMDb or TMDB count as two
  or more (up to 10) is ripped once and cut into that many episode files at the chapter marks nearest the
  even cuts; the episodes after it move up. **Undo split** puts it back.
- **A DVD's episodes come off the disc in one go**: one MakeMKV run for the whole disc instead of one per
  episode, so MakeMKV checks the disc once (minutes saved on some DVDs). Each episode is still checked on
  its own, and one that doesn't check out is ripped again by itself.
- **The show's films** (Serenity on a Firefly box, The End of Evangelion on an Evangelion box) are found
  through the films linked to the show on Wikidata and named as films, even when a double episode on the
  same disc is just as long.
- **Episode numbers carry on from disc to disc** in a season session; you check and edit the list before
  anything is ripped. Box sets show which discs are still to go.
- **The season ends by itself**: once every episode of the season is in your library or waiting to be
  encoded, the series session ends and the next disc is looked at afresh (when TMDB or IMDb knows how many
  episodes the season has).
- **A warning on a box set's last disc** when the season comes out short of the episodes TMDB/IMDb list, or
  one over: a bonus feature or a double episode taken for an episode?
- **Play-all titles are cut into episodes**, and titles holding two episodes become `S01E01-E02`.
- **Type any episode number** in the review list (`11`, or `1-2` for two in one file) and only that row
  changes. An episode more than 20% longer or shorter than the disc's others gets a note to check it.
- **Episode titles from TheDiscDB, TMDB or IMDb**, including IMDb's original titles:
  `S1.E1 ∙ Shito, Shuurai (Angel Attack).mkv`. The file name pattern is yours to choose.
- **One folder per show**: every episode goes straight into `TV/<Show>/`, no `Season 01` folders
  (`[series] season_folders = true` brings them back).
- **The show's folder has its year and TMDB id** (`TV/Matador (1978) [tmdbid-1234]/`), so Jellyfin never
  mixes up a show with a remake. A show you already have keeps its folder.
- **Tells you when you already have a film or episode**: DiscRip can ask Jellyfin what you have, and asks before one is
  ripped again. A Blu-ray of a film you only have from DVD goes straight on. Your films and shows there are never changed;
  the guide says how to set it up.
- **Rename what you already have**: `discrip retitle` gives the episodes in your TV folder the same names
  (preview first, undo afterwards).

### Audio and subtitles
- **Keeps only the languages you want** (one extra language for a single disc is a click away), and asks
  when a film was made in a language you don't keep (*Akira*: "sure you don't want Japanese too?").
- **Subtitles are never burned into the picture**; every one stays a track you can switch on and off.
- **Two tracks in the same language?** Keep all, the first, the best, the one with the most lines, or the
  one written for the dub, or pick them yourself.
- **Checks subtitles for you**: reads DVD subtitles as text with Tesseract, which Subtitle Edit brings (several tracks at once) and
  fixes tracks tagged with the wrong language,
  drops empty ones, and lets you look at every subtitle track side by side (and play them in VLC) before
  you choose.
- **Translate subtitles, only when you click**: English to Danish or Danish to English, added to the
  finished file as a new track (Google Translate, a better translator that runs on your own PC, or DeepL).
- **Find Danish subtitles, for the films you pick**: press it on the disc or right-click an encode, and once the
  file is done DiscRip looks on OpenSubtitles.com for Danish subtitles, sets them to the disc's own timing and
  puts them beside the film. When none fits, the English ones are translated instead.
- **Forced subtitles** (signs and foreign lines only) are kept or dropped as you like.
- **Black-and-white films are encoded in grayscale**, found by looking at a few frames with VLC.
- **Correct audio track names** in the finished file ("English AAC 2.0", not the disc's "Surround 5.1").

### Works unattended, safely
- **Watch mode**: insert a disc, it rips, ejects and encodes in the background while you put in the next.
- **Pause and Resume** ripping and encoding at any moment, or start a rip or Watch **later** at a time you
  choose.
- **Only finished, checked files go into your library**: each encode is written and checked on your PC's own
  drive first, then copied in under a name Jellyfin ignores and renamed once it is whole. If the library
  (a NAS) is away for a moment, DiscRip tries again; if it stays away, **Retry** puts the finished file in
  without encoding it again.
- **Checks every file**: the raw rip is deleted only once the encode has the right length and tracks; a
  suspect encode is kept in the rip folder as `CHECK-ME` (never in your library), and the bars turn red.
  Every finished file is also played at its start, middle and end with VLC, so a file with no picture is
  caught. The checks run while the next encode is already going.
- **A disc that goes in again isn't scanned again**: MakeMKV's scan (minutes for some DVDs) is kept per disc,
  so the same disc is ready in a second the next time.
- **TMDB's answers are kept for a few days**, so looking a disc up again is quicker, and names still work
  when TMDB is down.
- **Free space is checked before each title**: a title that won't fit stops with "it needs 7.6 GB and W: has
  2.1 GB free" before MakeMKV starts.
- **Carries on after a crash or power cut**: Watch asks "Carry on watching?" when DiscRip starts again, and
  says yes by itself after a minute.
- **A disc going in is noticed at once** (Windows tells DiscRip), instead of the drive being checked every
  few seconds.
- **Scratched discs**: a few quick re-reads first, many more only if needed; heavy read errors are flagged.
- **A scan the drive broke off is caught**: when the drive can't read a spot while the disc is scanned and
  MakeMKV hands over only part of it (8 episodes found, 3 left), DiscRip asks before ripping anything and
  tells you to clean the disc and scan it again.
- **Skip for now**: stuck on a bad spot? Skip that title and go on; put the disc in again later and only the
  skipped titles are ripped.
- **Cleans up after itself**: a cancelled or interrupted rip leaves no half files behind.
- **Tells you when it's done**: a sound (as loud as you choose), a notification, an e-mail, or shutting the PC down.
- **Keeps the PC awake** while it works, and **puts your MakeMKV settings back** afterwards.

---

## Quick start

### 1. Install the tools

DiscRip uses these free programs. Install them first; DiscRip finds them by itself.

| Tool | Needed? | Where to get it |
|---|---|---|
| **MakeMKV** | yes | [makemkv.com](https://www.makemkv.com/) |
| **HandBrakeCLI** | yes | [handbrake.fr](https://handbrake.fr/) → Downloads → *Command Line Version* (a separate download from the HandBrake app) |
| **MKVToolNix** or **FFmpeg** | recommended | [mkvtoolnix.download](https://mkvtoolnix.download/): lets DiscRip check every rip and encode, cut play-all titles and fix track names |
| **Subtitle Edit** | optional | [nikse.dk/subtitleedit](https://www.nikse.dk/subtitleedit): reads DVD subtitles as text, so a track tagged with the wrong language is found and fixed |
| **VLC** | optional | [videolan.org](https://www.videolan.org/): plays subtitle samples, and finds the subtitle written for a dub |

On Linux: `makemkv-bin` + `makemkv-oss`, `handbrake-cli` (or the HandBrake Flatpak) and `mkvtoolnix` from
your package manager. Nothing needs admin rights on Windows.

### 2. Get DiscRip

- **Ready-made:** download `DiscRip-X.Y.Z-windows.zip` from
  [**Releases**](https://github.com/mikk720h/dshbn/releases/latest), unzip it and run `discrip-gui`
  (desktop app) or `discrip` (command line). HandBrakeCLI isn't included: get it as in step 1.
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
| Encode everything waiting, then shut down | `discrip queue --run --shutdown` |
| See what's in a file's subtitle tracks | `discrip subs <file.mkv>` (`--keep 4` keeps only track 4) |
| Translate a file's English subtitles to Danish (or back) | `discrip translate <file.mkv>` (lists them), then `--track N` |
| Fix the audio track names of finished files | `discrip names <file or folder>` |
| Rename the episodes already in your TV folder | `discrip retitle` (preview), then `discrip retitle --apply` |
| Use the desktop app | `discrip-gui` (or `discrip gui`) |

### Ripping a TV series

```
discrip series start "Matador" --season 1
discrip rip        # disc 1 → S01E01–E04 (you check the list first)
discrip rip        # disc 2 carries on at E05
discrip series end # or let it end by itself once the season is complete
```

When TheDiscDB knows the box set, DiscRip finds the show and season by itself. If a disc in `watch` mode can't
be named, run `discrip series review` afterwards to name its episodes.

### The desktop app

`discrip-gui` does everything the commands do, and a bit more:

- **Update and restart**: when a newer DiscRip is on GitHub, closing DiscRip offers to update it and open
  it again (only DiscRip's own files change; your own files and changes are left alone).
- **Rip disc**, **Watch**, **Pause/Resume** and **Cancel**, with progress, time left and the poster.
- **Rip later… / Watch later…** to start at a time you choose.
- **Extra language…** keeps one more language on the next disc only.
- **Check subtitles on disc…** rips a 4-minute sample so you can compare every subtitle track (and play
  them in VLC) and pick the one to keep.
- **The encode queue**: drag to reorder, retry, rename, remove, double-click to play, or drop files on the
  window to encode them. Right-click an entry to check its subtitles, or to translate a finished file's
  subtitles (also **File → Translate subtitles in a file…**). Its **Length**, **Size** and **Encoded**
  columns tell you what each file is, also after the disc is out: Size is the rip's size (remembered after
  the raw file is deleted), Encoded counts up while the file is written.
- **Check episodes…** (right-click finished episodes): which episode each file really is, by its
  subtitles, with a **Fix the names** button.
- **Forget this disc…** (right-click an encode): DiscRip forgets it ripped that disc, so you can rip it
  again with other choices.
- **Wrong film?** and **Add XXX warning** by the film's name on the disc card (the XXX button is also in the
  encode queue and its right-click menu).
- **Notes…**: a little notepad for mistakes you spot, to fix later; **Note the disc** starts a line with the
  time and the disc in the drive, and **Copy all** copies everything, to paste to Claude. **Cut** copies it and
  empties the notes (**Put back** undoes that), and a question mark keeps popping up while something is written.
  **DiscRip's notes** have the same.
- **Make things bigger to read**: drag a column's edge, drag the gaps between the panes, or hold Ctrl and
  scroll (Ctrl + / Ctrl − / Ctrl 0) for bigger text. It goes back to normal when you change tab, unless
  **Settings → Behaviour → Keep my column widths, pane sizes and text size** is on (`keep_sizes`, off by
  default); then it's kept, also after a restart.
- **Shut down when done** and **e-mail me when done** tick boxes, a tray icon and notifications.
- When it can't decide, a title picker or an episode list you can reorder and edit, with notes such as
  which film names were found, **One episode?** and **Split into** for a title holding several episodes.
- **File → Settings** edits your config, light or dark look included.

**The Studio window** (from v0.7.0): the buttons along the top, your drives, the encode queue, recent
encodes and free space in the library on the left; the disc in the middle; on the right the files it will
make, your encode settings (the preset the disc in the drive is encoded with: your DVD preset for a DVD,
the series preset for a series), the season's episodes and the Shut down / E-mail me tick boxes. Beside the
show's name the disc spins while the drive reads it, with a **ring around it that fills blue as the disc
gets done** (ripping a title is the first half, encoding it the second) and a glowing spark at the head of
the arc; it turns green when everything is in your library. **File → About DiscRip…** shows the version,
who made it, links to the project page, and where your settings and data are.

The **Progress** box shows ripping on the left and encoding on the right, each with its own poster, and a
row of steps (Scan › Identify › Review › Rip › Encode › Done) for the disc in the drive. The **This disc**
tab lists every title on the disc with its own status, its size on the disc and, in **Encoded**, the
finished file's size (`8.21 GB → 1.42 GB` once it's in your library), plus the box-set squares for a series. The **Library**
tab shows the films and shows in your folders and which episodes are missing. Colours: green is only for
finished things, blue is working, grey is waiting, red is failed or missing; the window takes a soft tint of
the poster.

**Wrong poster?** (or click the poster): if it shows the wrong show, pick the right one from five shows of
that name, each with poster, year and original title, or paste its IMDb number (`tt0303461`). The names,
episode titles, the files and the titles inside them change to it while the rip goes on. It is safe:
DiscRip asks before renaming files already in your library, checks every move first and changes nothing if
a new name is taken or the drive can't be reached, puts everything back if the drive drops partway, and
**File → Undo last show change…** puts the old names back. Saved posters are fetched again after a day, so
a wrong one never sticks.

**One window from v0.10.0**: the older v0.6 and classic windows are gone. A `window =` line left in your
settings, or `--classic` on an old shortcut, is simply ignored.

---

## When something goes wrong

- **A file ends in `.CHECK-ME.mkv`** (in your rip folder): the encode didn't pass the length, track or
  playback check. The raw rip is kept, so nothing is lost. Look at the file, then retry with
  `discrip queue --retry`.
- **An encode failed with "could not put … in the library":** the library (Z:, a NAS) couldn't be reached.
  The finished file is kept; press **Retry** once the library is back and it goes in without a new encode.
- **DiscRip won't rip a disc again** ("already ripped"): right-click one of its encodes → **Forget this
  disc…**, then rip it.
- **An episode is missing from a disc:** type the disc's episode count next to the mode before ripping.
  DiscRip then keeps that many and tells you if it can't find them all.
- **"The drive couldn't read part of … while it was scanned":** a dirty or scratched spot made the drive
  give up partway, and episodes went missing. Take the disc out, wipe it with a soft cloth from the middle
  outwards, put it back in and press **Rip** to scan it again. If all its titles show up, rip as usual.
- **One title is two or more episodes on IMDb:** select it in the episode review, set the number and press
  **Split into**, or
  type `23-24` as its number to keep it one file holding both.
- **"'lazy_import' object is not callable" when a title is split or subtitles are read:** fixed in
  v0.12.2.1 (Python 3.15 only). Update DiscRip and restart it.
- **Wrong name or no name:** run `discrip scan` to see where the name came from, then rip with
  `--name "Title (Year)"`, or use **Rename…** in the desktop app afterwards.
- **The wrong show (another show of the same name):** click **Wrong poster?** and pick the right one; if
  you picked wrong, **File → Undo last show change…**.
- **A tool isn't found:** `discrip check` shows what's missing. Set its path in `config.toml` under `[paths]`.
- **The scan takes minutes:** on some DVDs MakeMKV checks every episode's audio while scanning, about a
  minute each. The log line "Disc scanned in …" lists MakeMKV's steps and how long each took; a disc that
  went in before isn't scanned again, and the episodes are then ripped in one MakeMKV run, so MakeMKV doesn't
  check the disc again before each one.
- **The log:** `discrip.log` in `%APPDATA%\discrip\` (Windows) or `~/.config/discrip/` (Linux).

## Learn more

- [**Full guide**](docs/GUIDE.md): every setting, how titles and names are chosen, languages, series,
  where files are kept, and development.
- [`config.example.toml`](config.example.toml): every setting, explained.
- [**Changelog**](CHANGELOG.md): what's new in each version.
