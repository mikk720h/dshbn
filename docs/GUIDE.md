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
| Subtitle Edit *(optional)* | [Subtitle Edit](https://www.nikse.dk/subtitleedit) installer (found in `C:\Program Files\Subtitle Edit\`) | `SubtitleEdit` on the PATH, or set `[paths] subtitleedit` |
| VLC *(optional)* | [videolan.org](https://www.videolan.org/) installer (found by itself) | `vlc` package |

mkvmerge or ffprobe lets DiscRip **check every rip and encode**: the length must match the title, and
Danish/English audio must be present. Without them those checks are skipped, so install one. mkvmerge is
also needed to cut play-all titles into episodes and to fix audio track names.

**Subtitle Edit** brings Tesseract, which reads DVD subtitle pictures as text, so DiscRip can tell what language a subtitle track
really is and fix a track tagged with the wrong language (see *Subtitles* below). Without it, the tags on
the disc are trusted. **VLC** plays subtitle samples in the subtitle check, and lets `duplicate_subtitles =
"dub"` find the subtitle written for the dub.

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

### Black-and-white films
Before a film or episode is encoded, DiscRip looks at five small frames of it with VLC (20%, 35%, 50%, 65% and
80% into it). When none of them has any colour, the film is black and white and HandBrake encodes it in
grayscale (`--grayscale`): no bits are spent on colour that isn't there, and no faint colour noise creeps in. One
coloured frame (*The Wizard of Oz*, *Schindler's List*) and it's encoded in colour as usual. For a series it's
checked once per disc; extras are never checked. It takes about 10 seconds; without VLC it's skipped.
`[handbrake] grayscale_for_bw = false` (Settings → HandBrake) turns it off.

### Several tracks in the same language
Many discs have two English audio tracks (the movie and a commentary) or two subtitle tracks in one language.
`duplicate_audio` and `duplicate_subtitles` in `[languages]` (also in **Settings → Languages**) decide what
happens:

* `all` (default): keep them all.
* `first`: keep only the first track of each language. That is normally the main track.
* `best`: audio: the main track in the best format with the most channels, never a commentary;
  subtitles: the first that isn't a commentary. Anime (made in Japanese) gets an extra check: it often has two
  English subtitles: one with only the signs or the few lines spoken in English in the Japanese audio, and
  one with every line. DiscRip counts the lines after the rip and passes over a track with less than half
  the lines of the fullest one.
* `most` (subtitles): the track with the most lines, counted after the rip. On anime that is usually the
  English-dub captions rather than the translation of the Japanese audio.
* `dub` (subtitles): the track whose timing follows that language's audio, i.e. the subtitle written for the
  dub. Needs VLC; without it, it counts lines like `most`.
* `ask`: before ripping, DiscRip lists the tracks (codec, channels, *commentary*, ...) and you tick the ones
  to keep. On a series disc you're asked once, not for every episode. In `watch` mode nobody is asked, so the
  first one is kept.

With `[series] remember_tracks = true` a choice made by counting or by asking is reused on the show's later
discs with the same track layout. `keep_commentary = false` leaves commentary audio out altogether.

Forced subtitles are counted separately from the full subtitles in the same language, so `first` never
throws the full ones away. The choice is applied at the HandBrake step with exact track numbers, and your
preset's audio settings (encoder, bitrate, mixdown) are passed along for each track. If the ripped file
doesn't contain the tracks the scan predicted, DiscRip keeps all of them and logs a warning instead of
guessing.

### Subtitles
* **Never burned in.** Every subtitle stays a track you can switch on and off (see the preset section above).
* **Forced subtitles** only translate signs and foreign-language lines. `keep_forced_subtitles = false` drops
  them when that language has a full track; a language with only a forced track keeps it.
* **Wrong language tags (DVDs).** With Tesseract and [Subtitle Edit](https://www.nikse.dk/subtitleedit) (which brings it) installed (or set in
  `[paths] subtitleedit`), DiscRip reads a few minutes of every DVD subtitle track as text and re-tags a track
  whose text is in another language than its tag. One Piece, for example, has its English subtitles on a
  track tagged Japanese. Up to 8 tracks are read at the same time (about 40 seconds a track one by one), and the
  rip bar counts them: *"Checking subtitle languages: 3 of 8 tracks read"*. `check_subtitle_text = false`
  trusts the tags.
* **Empty tracks.** DVD subtitle tracks with nothing in them are found and left out.
* **Look before you choose.** In the desktop app, **Check subtitles on disc…** rips a 4-minute sample and
  shows every subtitle track side by side, with line counts and the same moments as pictures (and plays them
  in VLC). The track you tick is the one the next rip keeps. Right-click a waiting encode → **Check
  subtitles…** does the same for a disc already ripped, and the pick is used for every encode of that disc
  and remembered for the show.
* **Translate, only when you ask.** Right-click a finished encode → **Translate subtitles…** (or **File →
  Translate subtitles in a file…**, or `discrip translate <file.mkv> --track N`) translates an English
  subtitle track to Danish, or a Danish one to English. The translation is added to the same file as a new
  track, "Danish (computer translated)", not switched on by itself; the other tracks and the picture are left
  as they are. DVD and Blu-ray subtitles are pictures, so DiscRip reads them as text first, with Tesseract. Only the subtitle text is sent to the translator: `[translate] engine = "google"` (no key) or
  `"deepl"` with a free `deepl_key` from [deepl.com/pro-api](https://www.deepl.com/pro-api) (better Danish).
  A machine translation is a help, not a perfect one.
  **A better translator, on your own PC:** tick *Translate subtitles on this PC* in **Set up this PC**. It downloads
  about 11 GB into a folder you choose (TranslateGemma, run by Ollama) and needs a graphics card with 12 GB of memory or
  more. It is free, needs no key, and works without internet once it is there. It knows what was said just before, and
  a line that is missing or still in English is done again. In a test of 200 lines from three films it got 9 wrong and
  Google 25. A film takes about 5 minutes, and it and the encodes take turns on the graphics card. When it can't,
  Google translates. Delete the folder to remove it.
* **Danish subtitles for the films you pick.** Press **Find Danish subtitles** on the disc, or right-click an
  encode (several at once, or a whole season), before, during or after the encode; or pick a file in the
  Library tab. Once the file is in the library, DiscRip looks on OpenSubtitles.com for Danish subtitles made by
  people and holds up to 3 of them against the subtitles that came with the disc: people speak at the same
  moments in every language. One that is a few seconds off or runs at another speed is put right, and its
  lines get the moments of the disc's lines; one made for another cut, film or episode isn't used. The best of them
  is taken. Where people talk for most of a minute or more and it has no Danish, those lines are translated from
  the English (songs aren't); a line that would flash by stays long enough to read. When none
  fits, the file's English subtitles are translated instead, with the translator above: always in time, but a
  machine's Danish. Picture subtitles need Tesseract for that (Subtitle Edit brings it). The result is a small file beside the film,
  `Alien (1979).da.srt` or `Alien (1979).Danish (computer translated).da.srt`, which Jellyfin shows as Danish, for MKV and
  MP4 alike. The film isn't changed; delete the file to undo it. The Info column says how it went.
  OpenSubtitles.com needs a key (without one everything is translated): make a free account on
  [opensubtitles.com](https://www.opensubtitles.com), make an API consumer called DiscRip in your profile, and
  paste its key in **Settings → Identify & series**. There is a limit per day; with your username and password it
  is higher. When it is used up, DiscRip goes on by itself later.
* **On the command line:** `discrip subs <file.mkv>` lists every subtitle track's lines and sample pictures;
  `discrip subs <file.mkv> --keep 4` keeps only track 4 in that file (nothing is re-encoded).
* **A one-time extra language.** **Extra language…** in the desktop app keeps one more language, audio and
  subtitles, on the next disc only. A disc with no audio in your languages offers to keep the language it
  does have.
* **Made in another language?** When the film or show was made in a language you don't keep (*Akira*:
  Japanese) and the disc has that audio, you're asked right after the scan: "Are you sure you don't want
  Japanese too?", with its audio and subtitles ticked. Untick either (or both) before OK; it's for this disc
  only. The language comes from TMDB and is double-checked against the country the film is from (or the
  languages spoken in it), never from the disc's first audio track, which is often a dub. When TMDB can't find
  the name, IMDb finds the film and TMDB is asked by its IMDb id. When TMDB can't tell the language (or its
  answer doesn't fit the country), the disc's other audio languages are offered instead, nothing ticked.
  Without a TMDB key nothing is asked, and in `watch` mode nobody is asked: the disc is ripped with your
  languages. **A TV series is asked once:** your answer (no, or what you ticked) is kept with the show's
  session and used for the rest of its discs, also in `watch` mode. The Series tab says what you answered;
  **Ask again** there makes the next disc ask again. **Extra language…** still adds a language to one disc.

### Audio track names
HandBrake keeps the disc's track names ("Surround 5.1") even when your preset turns the track into stereo AAC.
After each encode DiscRip names the audio tracks after what is really in them ("English AAC 2.0"), without
re-encoding. `discrip names <file or folder>` does the same for files you already have (MKV only).

### TMDB and IMDb (optional)
For names TheDiscDB doesn't have (episode titles, and films it doesn't know), get a free API key or
API Read Access Token at [themoviedb.org](https://www.themoviedb.org/settings/api) and set `[tmdb] api_key`.
TMDB's answers are kept for 3 days (in DiscRip's data folder, `cache/tmdb`), so a disc looked up again asks
TMDB nothing; when TMDB can't be reached, an older answer (up to 60 days) is used instead.

`[imdb] enabled = true` (the default) also uses IMDb's own data files (films, shows and episode titles). They
are about 300 MB, downloaded once
in the background and refreshed weekly; until they are in, IMDb simply has no answer.

## 3. Use it

| Command | What it does |
|---|---|
| `discrip check` | Validate config, list the tools found, check the preset |
| `discrip scan` | Dry run: show the title table and what would be ripped |
| `discrip rip [--name "Jagten (2012)"] [--title 3] [--mode movie\|series] [--no-encode] [--episodes N] [--no-eject] [--shutdown] [--at HH:MM \| --in HOURS]` | One disc (`--episodes`: how many episodes a play-all title holds; `--at`/`--in`: start later) |
| `discrip watch [--at HH:MM \| --in HOURS]` | Unattended: rip, eject, and encode in the background; Ctrl+C stops (encodes resume next time) |
| `discrip encode <file or folder> [--name ...] [--delete]` | Encode existing MKVs (sources are kept unless `--delete`) |
| `discrip queue [--retry] [--clear] [--clear-failed] [--run] [--shutdown]` | Show/retry the encode queue; `--run --shutdown` encodes everything, then shuts down |
| `discrip series start "Show" --season 1 [--episode 5]` / `status` / `rename "New name" [--season N]` / `end` / `review` | TV seasons across discs |
| `discrip retitle [--show NAME] [--apply] [--undo FILE]` | Rename episodes already in the TV folder to your naming and titles (see below) |
| `discrip subs <file.mkv> [--keep 4]` | Show what is in a file's subtitle tracks; `--keep` keeps only those tracks |
| `discrip names <file or folder>` | Name the audio tracks of finished files after what is in them |
| `discrip init` | Create a `config.toml` from the example |
| `discrip gui` | Desktop GUI |

Results: `D:/Movies/Alien (1979)/Alien (1979).mkv`, `D:/TV/Matador/Matador - S01E03 - Title.mkv`.
A movie's folder also gets its IMDb and TMDB ids next to the year, `Alien (1979) [imdbid-tt0078748] [tmdbid-348]`
(Jellyfin's style; `[behavior] folder_ids = "plex"` writes `{imdb-tt0078748} {tmdb-348}`, `"none"` leaves them out),
so the media server can't mix it up with a remake or a film of the same name. The IMDb number comes from TMDB, or
from IMDb's own data files (same name and year) when there is no TMDB key. Renaming a film (**Rename…**) drops the old id with the old name.
**Several versions of one film** (a theatrical cut and a director's cut on one disc, or titles you picked
yourself): DiscRip asks which version is which. Click *Standard Cut*, *Theatrical Cut*, *Cinematic Cut*,
*Director's Cut*, *Extended Cut* or *Alternative Cut*, or **Another name…** to type one; TheDiscDB's names are
picked to begin with when it knows them. **Place** is the order Jellyfin lists them in: 1 is first and is the
one that plays when you press Play. The place goes into the name, because Jellyfin sorts a film's versions by
name. Every file starts with the folder's whole name, ids included, which is how Jellyfin shows them as one
film with a choice of version instead of two films:
`Alien (1979) [imdbid-tt0078748] [tmdbid-348]/Alien (1979) [imdbid-tt0078748] [tmdbid-348] - 1. Director's Cut.mkv`
and `… [tmdbid-348] - 2. Theatrical Cut.mkv`. In Watch mode nobody is asked: TheDiscDB's names are used, or the
first title is the standard version and the others are named *title N*.
The raw MKV is deleted only after the encode is **verified** (it exists, has the right length and the right
tracks). If verification fails, the encode is kept as `*.CHECK-ME.mkv` and the raw file stays.

### Desktop GUI
`discrip-gui` (or `discrip gui`) does everything the commands do:
* **Main window:** drive status, a *Detect / Movie / Series* switch, **Rip disc**, rip and encode
  progress with ETA, and the encode queue: retry failed, clear failed, clear finished, and **Rename…** /
  **Remove** for the selected entry (also on right-click), and **Undo rename** for one you renamed. Renaming a finished movie renames its file and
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

More in the window:
* **Pause** opens three choices: **Pause ripping** (and cutting), **Pause encoding** and **Pause both**. Each
  freezes exactly where it is, and its **Resume** in the same menu carries on from the same spot. Anything of that
  kind that would start while it's paused waits too. A pause is not counted as a stall, a hard-to-read spot or in
  the time left. **Ctrl+P** pauses or resumes both. Encoding that waits for the disc goes on while only the
  rip is paused.
* **Cancel** has the same three choices. **Cancel ripping** stops the disc at once; what is ripped already is kept.
  **Cancel encoding** asks first: only the encode that runs, or the waiting ones too. The ripped files are kept, the
  encodes stay in the list as *cancelled* (grey), and **Retry failed** starts them from the beginning.
* **Need disc drive** takes the place of the buttons along the top when DiscRip can't see a disc drive. Plug one
  in and it is found by itself, or press the bar to look again. An ISO file or disc folder dropped on the window
  still rips.
* **Start a series** (beside **Rip disc**, also in the **Disc** menu): press it once, then only swap the discs.
  Each disc you put in starts by itself, just as if you had pressed **Rip disc**: the same questions, names and
  episode review. The first guess is always the next disc of the series: its episodes go on from the last disc,
  and after a season's last disc comes the next season (unless the disc's own data, like TheDiscDB, says
  otherwise). Put a film or another series in and DiscRip asks first: **Start something new** (after a film
  the series goes on; another series takes over, and the first one keeps its place for **Continue a show…**),
  or **Back to …**: nothing is ripped and the disc comes out. Only a disc without a readable name (*DISC_2*) also
  gets **It is …**, for when it is a disc of your series after all. Every question stays in front of all your other
  windows until you answer it or press **Cancel**. **Cancel** stops the series, and the disc isn't ripped (if a part
  of it is ripped already, it is finished first). The series ends by itself when every episode of every season
  (TMDB's list, without the specials) is in your library and nothing of it is left to encode. The button reads
  **Stop the series** while it is on; without it, a new disc is only scanned.
* **Update when everything is done** (a tick box under **Stay on top of other windows**): as soon as a newer DiscRip is
  ready and everything is ripped and encoded, DiscRip updates and opens again by itself. While **Start a series** is
  on, a disc you put in meanwhile is only scanned, and starts by itself after the update; untick the box, or press
  **Rip disc**, to rip it now. It counts for one update. With **Shut down the PC when done** ticked, the PC shuts down
  instead.
* **Rip later…** starts the rip at a clock time or after a wait (`--at` / `--in` on the command line).
* **Add files…** (or drop files and folders on the window) encodes video files you already have. Drag
  entries in the queue to change the order; double-click a finished one to play it.
  Which sound and subtitles an added `.mkv` keeps follows your settings, like a disc's (the best of each language,
  commentary or not). An added episode's file is named like the episodes from your discs.
* **A movie in a show.** Some movies belong in a show: The Clone Wars' movie is the third thing to watch, and Trouble in
  Tokyo ends Teen Titans. Add the movie with **Add files…**, pick **Movie in a show** as its type, and choose the show and
  when you want to watch it: first, after an episode, or last in a season. For a movie that is in the queue already (also
  one from a disc, or an encoded one), right-click it and choose **It belongs in a show…**. **Where in the show…** moves it
  later, and **Take it out of the show** makes it only a movie again.
  DiscRip only remembers the place at first, for as long as it takes. Nothing is linked or copied in your own TV folder.
* **Movies in shows** (Disc → Movies in shows…) is for movies that carry a show on or add something to it, in the show's
  own time, like Serenity for Firefly. Choose for each where you want to watch it: where it's supposed to be, last in a season,
  another place, or not in the show. Each
  has a suggestion. A movie you have answered leaves the list and isn't asked about again; tick **Show the movies I've answered**
  to change one. When DiscRip has a login to your Jellyfin, your answers are kept there too, out of sight among the settings of DiscRip's
  own user, so every PC with that login has them. Another Jellyfin has its own answers. **Add a movie…** is for one that isn't in the list, also
  one you don't have yet.
  When a movie is done, or the last waiting episode of a show, DiscRip looks whether they belong together:
  - **On DiscRip's own short list of story movies:** it gets its place without a question.
  - **The same people, but DiscRip can't tell whether it is the show's story:** you are asked.
  - **Other actors, but something else says it is the show's** (the same characters and makers, or TMDB's word): you are asked,
    and it says so.
  - **Its own thing** is left out and not asked about: another story with the same name, one that doesn't fit in the show's time
    (the grown-up Aang after Avatar: The Last Airbender), a show with many movies
    (Justice League), or a movie from more than five years after the show ended. DiscRip tells you when it
    leaves one out, and why. Tick **Show the movies that were left out** to see them all and put one in.
  - **Anime is different:** its movies are a fun pause even with a story of their own, so you are asked about them, with the
    place where they came out. Only a version with real people is left out.

  A movie that is already in the show as an episode isn't offered, like Daria's *Is It Fall Yet?* when your discs have it in
  season 4, in one piece or in parts. DiscRip goes by the episode's title and length, and asks when a season has more episodes than
  it should. When only one of them fits, it asks and says which episode it may be.

  Nothing waits for your answer: rip as many as you like, and one window asks about them one
  by one when you come back, each with a suggested place (or the reason to leave it out). **Ask me one by one** in
  **Movies in shows…** does the same for the movies you already have.
  A question you leave is asked again the next time DiscRip opens. A movie you don't have yet gets its place or a question
  when you rip it; tick **Also movies I don't have yet** to see those now.
  After you have moved both the movie and the show to your server, press **Make the links on my server**. Choose your
  server's Movies folder and TV folder in Settings → Behaviour first (`server_movies_folder`, `server_tv_folder`; both on
  the same shared folder). They are only opened when you press the button.
  DiscRip first shows what it will link, and which places it chose itself: untick what you don't want, then press OK. The show's folder there gets the movie's file under
  a second name, as `S0.E101 ∙ Serenity`, which takes no extra space, and a small `.nfo` file that tells Jellyfin its place.
  When a link can't be made DiscRip says so; it never makes a copy. Movies you put in a show as a file of their own, the
  same byte for byte, become links too, with the name they have. A show with "chronological" in its name is never touched.
  Then let Jellyfin scan its library. The episodes keep their numbers; Jellyfin also lists the movie under *Specials*, and
  has a watched mark for each of the two. In Jellyfin, *Display specials within their series they aired in* must be on
  (Dashboard → Library → Display; it is from the start). Moving a linked show to another drive makes real copies.
* **Posters** of the movie or show while it rips and encodes. The bars turn **green** when everything is done
  and **red** when something looks wrong (a failed or flagged encode, or no progress for a long time).
* **Shut down the PC when everything is done** (60-second warning you can cancel) and
  **E-mail me when the encodes are done**.
* **XXX warning**: pick a short warning video in Settings → Behaviour (`xxx_warning_video`). A film
  TMDB marks "adult" gets it joined onto its start by itself; **Add XXX warning** (by the film's name on the
  disc card, in the Encode queue and its right-click menu) adds it to any film. The file becomes
  `Name (Year) - XXX.mkv`; the warning is encoded to match the film, the film itself isn't encoded again.
  Your video's card is held still for `xxx_warning_seconds` (20; at least 5) with a red ring burning down
  under it and the seconds counting down, then fades out; 0 uses your video exactly as it is.
* **Too small to read?** Drag a column's edge in its header, drag the gaps between the panes, or hold
  Ctrl and scroll (Ctrl + / Ctrl − / Ctrl 0) for bigger text on a tab. It goes back to normal when you
  switch tab, unless Settings → Behaviour "Keep my column widths, pane sizes and text size"
  (`keep_sizes`) is on: then it's kept, also after a restart.
* **File → Check for tool updates…** (also weekly by itself, `check_updates`) looks for new versions of
  MakeMKV, HandBrake and MKVToolNix.
* **A new DiscRip is offered when you close it.** DiscRip looks at its own folder on this PC every minute while
  nothing is going on, without using the internet. When that was updated, DiscRip only opens again. GitHub is asked only when
  you click the version beside DiscRip's name, choose Help → Close and install new things or tick **Update when everything is done**. **A
  newer DiscRip is installed by itself**: after two quiet minutes DiscRip closes, updates and
  opens again as it was (minimized if it was minimized). It waits as long as something is ripped, encoded, checked or
  scanned, a disc waits for **Rip disc**, a rip needs a look, a window or question is open, a rip or shutdown is planned,
  or you are using DiscRip. If an update doesn't work, **DiscRip's notes** says why, and the same one is tried again
  after a day. Settings → Behaviour "Update DiscRip by itself when nothing is going on" (`auto_update`) turns it off.
  You can also get it sooner. When there is one, closing DiscRip asks: **Update and restart**
  (DiscRip closes, updates its folder and opens again), **Just close** or **Keep open**. While a rip or an
  encode runs, the pop-up also offers **Update and restart when everything is done** (DiscRip carries on,
  and once the rip and every encode in the queue are finished it closes, updates and opens again by itself)
  and **Cancel jobs, update and restart**. A click on the version beside the name (under it in a narrow window) asks too: while DiscRip works,
  the update can wait **When the rip is done** or **When everything is done**; the version then says what it waits
  for, and a click there changes it or calls it off. **Start a series** stays on over
  the update: put the next disc in and it goes on where it was. Only DiscRip's own files are updated: your own files in the folder (`my-preset.json`) stay, and
  if you changed one of DiscRip's files it isn't updated at all, so nothing of yours is lost. This works when
  DiscRip runs from its git folder; the built Windows program is updated by downloading the new zip.

#### The Studio window (default from v0.7.0)

Three panes, with the buttons along the top (**Rip disc**, **Pause**, **Cancel**, **Rip later…**):
* **Left:** your drives as cards (*E: BD-RE drive*, the disc's name and type, and in blue *Reading at
  6.1×* while it rips; an empty drive shows a dashed circle and *No disc*), the encode queue (the one encoding
  now with its percentage, then what waits), the last encodes that finished (✓ or ✗ with the time), and at
  the bottom the free space in your Movies and TV folders (looked up once a minute).
* **Middle:** the disc card. Beside the show's name is the live disc: it turns while the drive reads it.
  **The ring around it shows how much of the disc is done**: it fills blue clockwise from the top, with a
  glowing spark at the head of the arc (20% done = a fifth of the ring). Ripping a title counts as the first
  half of it and encoding it as the second, so the ring is only full, and then green, when every title is
  in your library. The line under it says it in words ("35% of the disc done"). Next to it: **Found by**
  (TheDiscDB, TMDB or the disc's name), **On the disc** (*E5 – E8 + 1 extra*), **Original language**,
  **Format** (*DVD · PAL 576*), a **Wrong show?** button for a series, and **Becomes:** the name and folder
  the files get. Under the card: the step strip, then *Ripping* and *Encoding* side by side with their
  posters (as below), each with a row of figures under its bar: for the rip **Speed** (*8.2 MB/s · 6.1×*,
  1× being the disc's normal playing speed), **Time left**, **Re-reads** (episodes where the drive had to
  re-read a bad spot) and **Started**; for the encode **Speed** (frames per second), **Time left**,
  **Size** (*312 → ~820 MB*: written so far and the size it is heading for) and **Started**. Both bars also say
  how long is left, when it is done and what is happening now. When an encode is finished, its bar starts
  again from nothing: it names each check with the time it has taken so far, and then fills up while the file
  is copied into your library (how far, speed, time left). If nothing is copied for 10 seconds it says so, and
  after 2 minutes it turns red. It is only full, and green, when the file is there. The status chip at the top
  also shows the rip speed. Then the tabs. **Skip for now** and **Stop ripping** only show when the rip bar
  turns red.
* **This disc** tab: a table of the disc's titles: **Rip** (ticked = ripped), **Title** (*t01*), **Becomes**
  (*S01E05 Safe*), **Length**, **Size**, **Chapters**, **Audio** (the tracks kept, *EN 5.1 · DA 2.0*) and the
  **Status** as a coloured pill (*Ripping 62%*, *Encoding 38%*, *In library*, *Waiting*). Above it: "5 of 11
  picked · short clips and duplicates left out" and **Show all 11**, which also lists the titles left out
  (grey, with why: *Same as t03*, *Play all*, *Short clip*). While the disc rips you can still get one of those:
  press **Show all**, right-click the title and pick **Add to the queue**. It is ripped after the disc's other
  titles. On a series disc you say whether it is an extra of this season, an extra of the whole show or an episode (and its number); on a film disc it
  becomes an extra in the film's **Extras** folder. Right-click it again to take it out. Under it, **Audio kept** and **Subtitles kept**:
  every track of the main title, ticked when the file keeps it, with the film's *original* language marked.
  What is kept comes from Settings → Languages. The **Encode queue** tab shows how many encodes are left.
* **At the bottom:** the log's last three lines (warnings and errors in red). Click them for the Log tab.
* **Right:** the files this disc will make (green = in your library, blue = encoding, grey = waiting, red =
  failed), your encode settings (preset, DVD and series presets, file type), the season's episodes as
  squares, **Notes…** and the **Shut down** and **E-mail me** tick boxes.

**Notes…** (also File → Notes…) opens a little notepad for mistakes you spot while DiscRip works, to fix
later. It saves as you type (`notes.txt` in DiscRip's data folder) and **Note the disc** starts a line with
the time and the disc in the drive ("2026-11-30 21:14 · Firefly: "). **Copy all** copies everything in it,
however long, so you can paste it to Claude. **Cut** copies everything too and empties the notes, so the same
things aren't handed over twice; **Put back** brings the newest cut back, also after DiscRip was closed (the
last 100 cuts are kept in `notes_cut.json`). As long as something is written there, a yellow question mark keeps
popping in and out in the top bar, on every tab; click it to open the notes. **DiscRip's notes** have the same
question mark, **Cut** and **Put back** (kept in `discrip_notes_cut.json`).

**File → About DiscRip…:** DiscRip's version, who made it, links to the project page, new versions and
reporting a problem, what it is built on, where your settings and data are kept, **Open the data folder**
and **Copy version info**.

#### Progress, This disc and Library

* **Progress**: *Ripping* on one side and *Encoding* on the other, each with the poster, the name, the
  episode and its bar. Above them a row of steps for the disc in the drive: **Scan › Identify › Review › Rip ›
  Encode 1 of 4 › Done**, and the time everything should be done.
* **This disc** tab (first): one row per title on the disc: episode number, title, length and its own status
  (*Ripping 42%*, *Next to rip*, *Waiting*, *Encoding 61%*, *In library*). A length that looks wrong is marked
  *check length*; skipped titles are grey. For a series, squares show the whole box set (which episodes are
  done, being worked on, or not ripped) and which disc comes next.
* **Library** tab: every film and show in your Movies and TV folders with its poster; search, or filter to
  *Shows*, *Films* or *Something missing* (a show with episode gaps, e.g. "E04 missing"). Pick a file to
  translate or check its subtitles, play it, or open its folder.
* Colours mean one thing each: **green** = done, **blue** = ripping or encoding, **grey** = waiting,
  **red** = failed or missing. The window itself takes on a soft tint of the rip poster's colour.
* **Poster size**: File → Settings → Behaviour → *Poster size* slider, 80–400 px wide (150 by default;
  `[behavior] poster_size = 150`). It changes as soon as you save.
* **Wrong poster?** (under the rip poster, or click the poster): when the poster shows another show than
  your disc, a list of five shows of that name opens, each with poster, year and original title (search
  for another name if none is right). Pick one and DiscRip, in the background and without stopping the
  rip: gives the season session that show's name, year and episode titles; renames every episode of the
  season in the queue and in your TV folder (one being encoded is moved the moment it's done); and names
  the titles still to rip after it. If that show already has a session, this disc joins it.
  The list starts with DiscRip's current guess (picking it takes back a pick that is still waiting) and
  shows newer than your disc in grey. Paste the show's IMDb number or IMDb link (`tt0303461`) in the search
  box to find it directly. Enter only searches; nothing is used until you click a show and **Use this show**.
  If episodes of the season are already in your library, DiscRip first asks ("This renames 4 file(s) in
  Z:\TV\Firefly Wedding to Firefly (2002)…"). It is all or nothing: every move is checked first, and
  nothing changes if a new name is taken (never renamed onto another file), a file is missing or the drive
  can't be reached; if the drive drops partway, the files already moved go back. Each finished file also
  gets the new title inside it. **File → Undo last show change…** puts the last change back.
* Saved posters are kept for one day, then fetched again.

How the show is guessed in the first place: the name (from TheDiscDB, the disc label or you) is looked up
on TMDB by name **and year**. The year the disc was made comes from the dates of its own files; a show newer
than its disc is never taken, so a 2003 Firefly DVD is *Firefly* (2002), never *Firefly Wedding* (2025).

**Checking the episodes against the season.** When DiscRip guesses the episodes itself (no TheDiscDB
match), it walks the disc's titles alongside the season's episode list from TMDB, in order (in DVD order
when the episode names are), using each episode's length:
* the title in episode *n*'s place is episode *n* when its length is within **4 minutes** of it;
* otherwise it is episodes *n* and *n+1* together (a double, `1-2`) when it is within **5 minutes** of
  those two together, and the next title is checked against episode *n+2*. Only two together are tried;
* a title that is neither, and not of an ordinary episode's length, or that would come after the
  season's last episode, is **not counted**: it becomes an extra noted *possible episode*. Tick it in the
  review and it becomes an episode, numbered in its place.

Firefly (Serenity is 88 minutes on TMDB, the others 43-44): disc 1's 86-minute Serenity is episode 1, not
1-2; disc 2's 24-minute title is a possible episode and the next title is episode 7; the 44- and 45-minute
documentaries after episode 14 are extras. Without TMDB lengths, only a title more than 35% shorter than
the others is not counted. Titles that were extras already (short ones, play-all, duplicates) stay extras,
and numbers you type in the review are never changed.

**Films on a series disc.** DiscRip looks up the show's own films: the films Wikidata links to the show
(based on it, part of its series, or of its franchise; TMDB gives the show's Wikidata entry), each with
its length on TMDB. Firefly has Serenity; Neon Genesis Evangelion has The End of Evangelion, Death
(True)², Death and Rebirth and the Rebuild films. The list is kept for 30 days per show. Films TMDB finds
only by the show's name come after them, and a title named after one of those is noted "check it". When
Wikidata doesn't answer, only the name search is used and the list is looked up again next time.
A feature-length title (an hour or more) that is not counted as an episode is ripped as the film of that
length. Extra material is never taken for a film. A
film as long as a double episode (both 88 minutes): when two titles fit as double episodes, the last one on
the disc is taken for the film (only a film from the show's own list does this) (the episodes come first); when only one does, it stays two episodes. Both
are noted in the review ("or the film …? check it"), so you can swap them.

**The older windows** (the v0.6 window and the classic one of v0.5.0) are gone from v0.10: there is one
window. A `window = ...` line left in `config.toml`, or `--classic` on an old shortcut, is ignored. The
complete v0.5.0 program is still the git tag `ui-classic-backup` and the v0.5.0 release zip.

### Working unattended
* **Rip first, encode after** (`encode_while_ripping = false`, the default): the disc rips at full speed and
  comes out sooner. An encode already running is frozen while the disc rips and carries on afterwards.
* **A disc that goes in again isn't scanned again.** MakeMKV's scan takes from 15 seconds (a Blu-ray) to
  several minutes (some DVDs, which MakeMKV checks title by title). DiscRip keeps each disc's scan, by the
  disc's ContentHash, for 60 days: put the same disc in again (after Cancel or Skip for now, or to rip what is
  missing) and it is ready in a second. **Forget this disc…** forgets its scan too. MakeMKV still reads the
  disc as usual when it rips.
* **Scratched discs:** MakeMKV re-reads a bad spot only a few times at first (`[makemkv] read_retries`), so a
  scratch doesn't stall the rip for minutes. If the rip fails with read errors, it is tried once more with many
  more re-reads. While the drive struggles the progress bar says so, and a disc with many read errors is
  flagged ("clean the disc and check the files").
* **A scan the drive broke off:** when the drive can't read a spot while the disc is scanned, it can stop
  answering, and MakeMKV hands over only part of the disc (8 episodes found, 3 left). DiscRip notices
  (MakeMKV's "Title #… was added" lines against what it handed over) and asks before ripping anything:
  *"The drive couldn't read part of 'HIMYM_S7_D2' … Rip only what was found anyway?"*. **No** rips nothing:
  clean the disc and press **Rip** to scan it again (such a scan isn't kept, so it really is read again).
* **Skip for now**: when the drive has been stuck on one bad spot for a minute, the rip bar turns
  red and two buttons appear under it. **Skip for now** leaves that title and goes on with the next one;
  **Stop ripping** stops the disc (what is ripped is still encoded). Put the disc in again later (cleaned, or
  in another drive) and DiscRip rips only the titles you skipped, with the same episode numbers.
* **A rip that stops early** (Cancel, an error, Ctrl+C, a crash, a power cut) leaves no half files behind:
  titles that finished ripping stay for their encode, everything else in the raw folder is deleted. A rip that
  was killed is cleaned up by the next one. Put the disc back in and DiscRip offers to rip only the missing
  titles.
* **Free space:** before each title is ripped, DiscRip checks the rip folder's drive has room for it (plus
  1 GB). If not, that disc stops with "not enough space to rip title 3: it needs 7.6 GB and W:\ has 2.1 GB
  free", before MakeMKV starts, and `discrip watch` goes on to the next disc.
* **Only finished, checked files go into your library.** HandBrake writes each encode in a `.encoding`
  folder in the rip folder (your PC's own drive), and it is checked there; only then is it moved into the
  library, so Jellyfin never sees a file that is half made. To a library on another drive (a NAS) it is
  copied as `<name>.mkv.part`, which Jellyfin ignores, and gets its real name when the copy is whole. If the
  library can't be reached for a moment, DiscRip tries again after 30 s, 1 and 2 minutes; after that the
  encode is marked failed, the finished file is kept, and **Retry** puts it in the library without encoding
  it again. Its checks run while the next encode is already going, so they cost no time.
* **Every encode is played:** when an encode is done, VLC looks at a frame near the start, in the middle and
  near the end (`check_playback`, Settings → *Check each encode plays*; about 6 seconds a file). A file with
  no picture at one of them is kept in the rip folder as `<name>.CHECK-ME.mkv` (never in the library), the
  encode is marked failed and the ripped file is kept, so you can encode it again.
* **Which episode is it really?** Right after a series disc is ripped (while the encodes run), the ripped
  episodes' subtitles are read as text (DVD and Blu-ray subtitles are pictures: Tesseract reads them; Subtitle Edit brings one) and held up
  against TMDB's summary of every episode of the season (`check_episodes`, Settings → *Check which episode
  each file is*; about half a minute a file). Three things are held together: the **Danish and English
  subtitles** (*Halloween* for *The Slutty Pumpkin*, *Philadelphia* for *Sweet Taste of Liberty*), each
  file's **length** against the episodes' lengths (TheDiscDB's to the second when it has them, else TMDB's
  minutes; that European DVDs play 4% fast is reckoned with), and that **no two files hold the same episode**.
  All files of the season are matched at once, so each new disc makes the earlier ones surer too.
  - **Files that surely hold each other's episodes get each other's names by themselves** (the DVD of *How I
    Met Your Mother* has *The Duel* before *Matchmaker*): one still to be encoded comes out with the right
    name, one already encoded is renamed (one being encoded: when it's done), and the disc remembers it for
    next time. DiscRip says so. Right-click one of them → **Undo name swap** takes it back, and the check
    then leaves those names alone. Names you gave with Rename… are never changed.
  - **It asks only when the evidence leans towards a mix-up without being solid**: a small window with the
    telling words, the lengths and a button to play one. Your answer is remembered.
  - A file that clearly is an episode no other file is named as gets "Its subtitles look like E8 The Duel" in
    the queue's Info. A warning goes away by itself when a later check finds the name right.
  - Right-click finished episodes → **Check episodes…** checks files you already have (the whole season in
    that folder when you pick one) and offers to fix the names.
* **The time left of encodes still waiting** is learned: DiscRip remembers how fast each preset encoded the
  last few times and uses that for the queue's finish time.
* **When it's done:** a sound (`sound_when_done`; your own `.wav` in `done_sound`, blank for
  DiscRip's, `windows` for Windows' own; `done_volume`, 0-100, is how loud it is, whatever the file's own
  volume, and **Play** under it in Settings lets you hear it), a notification, an e-mail
  (`[email]`, sent from your address to itself; for Gmail an app password, saved encrypted for your Windows
  user, never in the config file), or shutting the PC down.
* **The PC stays awake** while ripping or encoding (`keep_awake`).
* **The PC can't be shut down by accident** while DiscRip rips, encodes, checks or moves something, or has encodes
  waiting. Windows then shows that DiscRip is working: press **Cancel** there and DiscRip carries on. It remembers
  that you wanted to shut down (**Shut down the PC when done** is now ticked; untick it to keep the PC on) and shuts
  the PC down itself when everything is done, after the 60-second warning. A restart you ask for becomes a shutdown
  too; a restart Windows wants for an update, with nobody at the PC, is only refused. What no program can stop:
  **Shut down anyway** on that screen, holding the power button, and a restart Windows forces. Then nothing half made
  gets into your library: DiscRip opens again when you sign in, and the encode starts over.
* **Portable mode:** an empty `portable.txt` next to DiscRip (or tick it in Settings) keeps the settings,
  queue and sessions in a `data` folder beside it.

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

### A bonus feature longer than the film, and films with two angles
The film is usually the longest title, but not always: the American *Ernest & Celestine* Blu-ray has an
84-minute extra with French stereo only, next to the 79-minute film in English and French 5.1.
A longest title with none of your languages is left out when another film-length title (at least 75% as long, with
other video) has one of them, sound at least as good and a richer picture. If that title turns out to be too short
for the film, the longest one is taken after all (see below).

When a film is on the disc in two angles (often the same film with its opening and end titles in another language),
angle 1 is taken, as a player does. `discrip rip --title N` takes the other one.

### A film put in while a series is being ripped
When the disc's name is a film on TMDB or IMDb, and one of its long titles is as long as that film, it is ripped as a
film without asking, whatever series is on. The series' own discs, and discs that name a season or a disc number,
stay the series.

A code at the end of the disc's name isn't part of the title (`THE_WORLDS_END_G55` is *The World's End*). When no film
is found and the disc has a title as long as a film, you are asked instead of its extras being taken for episodes.
When you cancel in the episode review, the series you were ripping before stays on.

### The film's length, and films on two discs
Before a film is ripped, its main title is compared with the film's runtime on TMDB (IMDb when TMDB doesn't
know it):
* **About right** (a PAL disc runs 4% short, that's fine): nothing happens.
* **Much shorter** (more than 6 minutes and 10% short): when DiscRip picked the title itself and another title
  on the disc has the film's length, that one is taken instead. When TheDiscDB or you picked it, the disc is
  flagged ("the main title is 95 min but … runs 222 min: wrong cut or playlist?").
* **About half the film** (or a short title on a disc labelled disc 1): part 1 of a film on two discs. It is
  filed as `Gone with the Wind (1939) - part1.mkv`; the next disc of the same film (labelled disc 2, or holding
  about the rest) becomes `- part2`. Jellyfin and Plex play part1 + part2 as one film already. As soon as both
  are encoded, DiscRip joins them into one `Gone with the Wind (1939).mkv` with mkvmerge (nothing is
  re-encoded, the length is checked) and deletes the parts. If joining isn't possible (an MP4 preset, no
  MKVToolNix) the parts simply stay.

A disc whose own film is short (*Batman: Death in the Family*, 31 minutes) works too: when no title is
film-length but TMDB knows the disc's name as a film as long as its longest title, that title is the film.

### Films and episodes you already have (Jellyfin)
DiscRip can ask Jellyfin which films and shows you have, and then asks you before one is ripped again. An MKV counts as
Blu-ray and an MP4 as DVD, so a Blu-ray of a film you only have from DVD is ripped without a question.
**Disc → Films and shows on my server…** shows the whole list. DiscRip never opens the folders on the server.

For a disc of a show you're asked once, after the episode review. When you have all its episodes: rip them again? No
leaves the disc, and the next disc's numbers go on after it. When you have some: rip only the others? Episodes are
compared by the season and episode numbers in your own file names.

A film or episode that is in Jellyfin twice gets a note under **DiscRip's notes**, with the files that can be deleted:
the MP4 when you have the same one as MKV. Different cuts and the parts of a long film aren't counted as twice. DiscRip
can't delete anything there; do it in Jellyfin or on the server, and the note goes away within an hour (or at once with
**Look again** in the list). A note you tick doesn't come back.

1. In Jellyfin, open **Dashboard → Users → + (Add User)**. Call it `DiscRip`, give it a password, untick **Enable
   access to all libraries**, tick only your film and TV libraries, and press **Save**.
2. A new user isn't an administrator and can't delete anything. Leave **Allow this user to manage the server** and
   everything under **Allow media deletion from** unticked. **Hide this user from login screens** keeps it out of sight.
3. In DiscRip, open **File → Settings → Behaviour** and fill in Jellyfin's address (what you open in the browser,
   for example `http://192.168.1.10:8096`), `DiscRip`, and the password. Press **Try it**, then **Save**.
   An `https` address of your own works too. If something in front of Jellyfin (Cloudflare, a login page) stops
   DiscRip, **Try it** says so.

Don't use one of Jellyfin's API keys: they give full control. The password is saved encrypted for your Windows user.
The list is fetched again once an hour, and the last one is used while the server is off. Films that are neither MKV
nor MP4 aren't in it. Without Jellyfin, choose the folder the films are in instead.

### Bonus short films
Many Disney, Pixar and DC discs carry a short film that has nothing to do with the film: *Paperman* on
*Wreck-It Ralph*, a Pixar short on each Pixar film, a *DC Showcase* short on the DC animated films
(*The Phantom Stranger* on *Superman: Red Son*, *Adam Strange* on *Justice League Dark: Apokolips War*). DiscRip rips it as a film of its
own, in its own folder: `Movies/Paperman (2012)/Paperman (2012).mkv`. It is found in two ways (both need
`[tmdb] api_key`):

1. **TheDiscDB names the title**, and TMDB knows that name as a short film (40 minutes or less) of that
   length. Trailers, featurettes and making-ofs never count.
2. **TheDiscDB doesn't know the title:** TMDB's short films from all of the film's studios (Walt Disney
   Animation Studios; Warner Bros. Animation *and* DC, so no Looney Tunes on a Batman disc), released the year
   before to the year after the film, whose length fits a short title on the disc (2½ to 40 minutes, not a
   piece of the film itself, not a play-all). When only one of the film's studios made the short, a title in
   stereo on a disc whose film has surround sound isn't taken: that is more likely a making-of. When several shorts are about as long (DC's Showcase shorts all
   run 14 to 16 minutes), the one released closest to the film wins: a disc's short comes out with it
   (*Superman: Red Son* 2020-02-24, *The Phantom Stranger* 2020-02-25). A short released more than two
   months after the film is never picked.

**Discs of short films only** (*Pixar Short Films Collection: Volume 1*, *DC Showcase Original Shorts
Collection*): when the disc's name says it's a collection, or no title on it is film-length, every short is
named and ripped as a film of its own, gathered in a folder named after the collection:
`Movies/Pixar Short Films Collection - Volume 1/Luxo Jr. (1986) [tmdbid-13060]/Luxo Jr. (1986).mkv`. The
candidates are TMDB's short films from the collection's studio and the films TMDB finds for its name ("DC
Showcase"), released before it. Collections are mostly in release order, so the disc's titles are lined up
with them in that order, each on a short whose length fits; a title that fits nowhere in the line-up (a
documentary) stays unnamed and is flagged, so you name it with **Rename…**. Shorts under 1½ minutes count
here (Luxo Jr. runs 2).

Nothing is asked; the log says which short was picked and why. Check the name afterwards on discs that
collect older shorts, and fix it with **Rename…** if needed. `[behavior] find_short_films = false`
(Settings → Behaviour) turns it off.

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
`<Show>/Season 06/Extras/`, where Jellyfin shows them under that season only). A short bonus film that TheDiscDB counts as
season 0 (*New Man in Charge* on Lost season 6) becomes such an extra by itself. In `watch` mode, a disc without a TheDiscDB match is ripped completely, but its final
names wait until you run `discrip series review`. Inserting the same disc twice in a session is detected.

**Missed an episode?** **File → Continue a show…** (also in the Series tab) lists the shows you have ripped,
with how many episodes of each season are in your library (it looks at the files in the show's folder:
`S01E04`, `S1.E4` and `1x04` names all count). Pick one and it becomes the current session again, and you
are told which episodes are missing and which disc each was on: *"E04 Shindig — on FIREFLYUS_D1"*. Put that
disc in and press **Rip**: for a disc you ripped before, DiscRip asks *"E04 Shindig is missing from your
library and on 'FIREFLYUS_D1'. Rip only that?"*, and the review has only that episode ticked, with its own
number. Episodes still waiting in the encode queue don't count as missing. The Season squares also go by
the files in your library, so a missing episode shows as an empty square.

More about series discs:
* **Your own numbers.** Double-click an episode number in the review and type it: `11` makes the title one
  episode 11, `1-2` makes it a file holding two. Only that row changes, nothing is renumbered. Firefly's
  86-minute pilot *Serenity* looks like two episodes (it's twice as long); type `1` and it is one episode,
  so *The Train Job* can be 2 (the DVD order, see *Episode names and titles*). **Renumber in list order**
  numbers every ticked row from **First episode** when you want that instead.
* **Double check.** Not sure that the ticked titles are the real episodes? The button holds every length against
  the season's list (a PAL disc plays 4% faster, that is counted in), tries each long title that was left out in
  an episode's place, and compares their sound and subtitle tracks. It says *Everything fits*, which one to look
  at, or that the disc can't tell. It changes nothing.
* **Split into episodes.** A title the disc plays as one episode but IMDb or TMDB count as two or more (a
  double episode, or four episodes in one): select it, set how many episodes next to **Split into** (2 to start
  with, up to 10, and no more than the title has chapters) and press it. It becomes that many rows with the
  title's number and the ones after, and the episodes after it move up. It is ripped once and cut into that
  many files at the chapter marks nearest the even cuts (however uneven the parts). **Undo split** on any row
  puts it back. To keep it one file holding both instead, type `23-24` as its number.
* **It's an extra.** A title in the list that is a bonus feature, not an episode: select it (several with Ctrl+click)
  and press **Extra of this season** or **Extra of the whole show**. An extra of the season goes in `Season 09/Extras` in
  the show's folder (also when your episodes have no season folders), and Jellyfin shows it with that season only. One of
  the whole show goes in the show's own `Extras`, and Jellyfin shows it with the show itself. The episodes after it move
  down a number. It is called *Season 9 extra 1* (or *Extra 1*) until you type a better name over it. Pressed the wrong
  one? Press the other. **Undo** makes it what it was.
* **Another cut of an episode.** An alternative ending, or a longer version: select it, press the button, and say which
  episode and which version. DiscRip guesses the episode: the one that plays the same pieces of the disc, else the one
  before it. It becomes `S9.E23 ∙ Last Forever - Alternative Cut`, beside the episode itself. Jellyfin 12 and newer show
  the two as one episode with two versions; an older Jellyfin shows two episodes with the same number.
* **Found out after the rip?** Right-click the episode in the queue: **It's an extra of this season…**, **It's an extra of
  the whole show…** and **It's another cut of an
  episode…** do the same, also when it is encoded already. **Undo rename** takes it back. The other episodes keep
  their numbers there.
* **Length check.** An episode more than 20% longer or shorter than the disc's usual episode gets a note
  ("check: 52 min, 21% longer than the others"), so you look at it before ripping. A file holding two
  episodes is compared against twice the usual length, so a double-length pilot doesn't make the others look
  wrong. It's only a note: nothing is unticked.
* **Nothing of an episode's length is left out quietly.** A title is only a duplicate when it plays the
  same pieces of the disc *and* is as long *and* as big, to the byte (a DVD numbers each title's own pieces,
  so four different episodes can look alike; two episodes of the same length still differ in size). As a safety net, every title left out (as a duplicate or an extra) is checked
  against the show's episode lengths on TMDB: one as long as an episode gets a *"check: 41 min is an
  episode's length"* note in the review, a warning in the log, and in Watch mode the disc is flagged.
* **Disc names with the region stuck on.** `FIREFLYUS_D1` is read as *Firefly* when TMDB or IMDb knows
  *Firefly* and not *Fireflyus* (any show or film: `…US`, `…UK`, `…DK`, `…NORDIC`, `…EU` and so on).
* **Box sets:** when TheDiscDB knows the box, DiscRip knows which disc this is, where its episodes start, and
  which discs are still to rip. When TheDiscDB doesn't know your disc (another region, another box) but
  knows the show, DiscRip compares the lengths of the disc's episodes, in order, with the show's episodes on
  TheDiscDB (a PAL disc plays 4% fast, which is allowed for) and starts the numbering where they fit, only
  when exactly one place fits. The review then says "numbers: episode lengths on TheDiscDB".
* **Play-all titles** (one long title holding every episode) are ripped once and cut into episodes. If you
  know how many episodes the disc has, set **Episodes on disc** (or `--episodes N`). A title holding two
  episodes becomes one file, `S01E01-E02`.
* **A DVD is read in one go.** MakeMKV checks the whole disc before every rip it starts (on some DVDs that
  takes minutes, the "Audio stream … looks empty" lines in the log). So a series DVD is ripped in one
  MakeMKV run: the progress says *"All 4 titles in one go"*, every title comes off the disc together, the
  ones you didn't tick (play-all titles, extras) are deleted at once, and each episode is then checked as
  before. An episode whose file doesn't check out, or that the run didn't finish, is ripped again by itself.
  It needs room for the whole disc on the rip drive; without it, or on a Blu-ray (where each run is quick),
  episodes are ripped one at a time. `[makemkv] dvd_one_run = false` turns it off.
* **One folder per show.** Every episode, of every season, goes straight into the show's folder
  (`TV/Matador/Matador - S02E01 - ….mkv`); Plex and Jellyfin read the season from the `S02E01` in the name.
  `[series] season_folders = true` (Settings → Identify & series) puts each season in its own `Season 01`
  folder instead. Episodes you ripped earlier stay where they are.
* **The show's folder has its year and its IMDb and TMDB ids**, `TV/Lost (2004) [imdbid-tt0411008] [tmdbid-4607]/`,
  so Jellyfin can't mix the show up with a remake or another show of the same name (`[behavior] folder_ids`, as for films; `"none"`
  leaves them out). A show you already have a folder for keeps that folder, with or without the ids.
* **Films in a series box** are filed as movies under their own names (see *How the film's name is found*).
  The episode review notes for each film which name was found (you confirm it after **Rip these**) or that
  none was, so you type it.

### Episode names and titles
The file name comes from `[series] naming`. The default is `{show} - S{season:02}E{episode:02} - {episode_title}`
→ `Matador - S01E03 - Title.mkv`. IMDb's style, which Jellyfin also reads, is
`S{season}.E{episode} ∙ {episode_title}` → `S1.E1 ∙ Shito, Shuurai.mkv`. Double episodes and missing titles
work in either style.

Where the titles come from is `[series] episode_titles` (also in **Settings**):

| Value | Episode 1 of Neon Genesis Evangelion |
|---|---|
| `thediscdb` (default): TheDiscDB, then TMDB | Angel Attack |
| `imdb`: IMDb's original title | Shito, Shuurai |
| `imdb-english`: IMDb's main (mostly English) title | Angel Attack |
| `imdb-both`: both | Shito, Shuurai (Angel Attack) |

**DVD order or TV order.** Some shows were shown on TV in another order than they are on the discs: Firefly's
pilot *Serenity* is episode 1 on the DVD but was shown as episode 11. `[series] episode_order = "dvd"` (the
default, also in **Settings**) names the episodes in the order on the discs, from TMDB's DVD order:
`S01E01 Serenity`, `S01E02 The Train Job`, `S01E03 Bushwhacked`. For a show TMDB has no DVD order for, the TV
order is used (`episode_titles` as below). `"aired"` always uses the TV order.

IMDb's titles replace TheDiscDB's, never one you typed. When IMDb doesn't know a show (or a title), TMDB's or
TheDiscDB's is used. IMDb's episode titles are kept for shows with at least 100 votes on IMDb.

**Renaming episodes you already have:** `discrip retitle` shows how every episode in your TV folder would be
named with your current naming and titles, and changes nothing. `discrip retitle --apply` renames them
(subtitles, `.nfo` files and thumbnails next to an episode move with it) and writes an undo list;
`discrip retitle --undo <file>` puts the old names back. `--show "Name"` limits it to one show. Jellyfin sees
renamed files as new files, so their watched status may reset.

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
