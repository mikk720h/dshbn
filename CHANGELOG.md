# Changelog

Every version is a GitHub release (`vX.Y.Z`, under **Releases**) with the Windows program as a zip.

## Unreleased

### Fixed
- **On Linux a rip could wait until MakeMKV's helper program quit.** MakeMKV can leave a helper running
  (its Java helper for BD+ and BD-J discs) that holds MakeMKV's output open, and only Windows stopped it;
  on Linux DiscRip waited until it ended. The helpers a finished program leaves behind are now found on
  Linux too (its process group, read from /proc) and stopped, so the rip goes on a few seconds after
  MakeMKV ends, as on Windows.
- A setup test failed on every machine because the test setup hides HandBrake's own presets; it now
  uses the test preset, as the config tests do.

## v0.12.2.1 — 2026-12-13

### Fixed
- **Splitting a title in the episode review (and any DVD rip that reads subtitle pictures) stopped with "'lazy_import' object is not
  callable".** On Python 3.15 the tool v0.12.1 uses to read several subtitle tracks at once sometimes came
  back as a stand-in, so the rip stopped just before the subtitle language check. DiscRip now loads it
  directly, and the split title is cut and encoded as usual.

## v0.12.2 — 2026-12-13

### Added
- **Update and restart when you close DiscRip.** DiscRip looks on GitHub for a newer version when it starts
  and every 3 hours after. When there is one, closing it asks: **Update and restart** (it closes, updates
  its folder and opens again), **Just close** or **Keep open**; while a rip or encode runs, also **Update
  and restart when everything is done** (it finishes the rip and every encode in the queue first) and
  **Cancel jobs, update and restart**. Only DiscRip's own files are
  updated: your own files (`my-preset.json`) stay, and a DiscRip file you changed stops the update, so
  nothing is lost. (For DiscRip run from its git folder; the built program is updated from the zip.)

## v0.12.1 — 2026-12-13

### Fixed
- **The rip bar looked stuck at 100% before a title was cut into episodes.** The steps between the rip and
  the cut now show on the bar: checking the rip, reading the subtitles and chapter marks, and *"Checking
  subtitle languages: 3 of 8 tracks read"*, then *"Cutting into 2 episodes"*.
- **The subtitle language check is much faster.** Subtitle Edit now reads up to 8 tracks at the same time
  instead of one after another (about 40 seconds a track): a DVD with 8 subtitle tracks waited about
  4 minutes before each cut. A track that comes back without text is read again on its own.

## v0.12.0 — 2026-12-13

### Added
- **Pick which version is which.** When a film is ripped as more than one version (a theatrical cut and a
  director's cut), a window asks what each one is: click *Standard Cut*, *Theatrical Cut*, *Cinematic Cut*,
  *Director's Cut*, *Extended Cut* or *Alternative Cut*, or **Another name…** to type one. **Place** sets the
  order Jellyfin lists them in; number 1 is the one that plays. The terminal asks the same.
- **Split a title into up to 10 episodes.** **Split in two** in the episode review is now **Split into**
  with a number next to it: 2 to start with, up to 10 (and no more than the title has chapters), for a title
  that holds four episodes in one. It is cut at the chapter marks nearest the even cuts.
- **Show folders get their year and TMDB id**, `TV/Matador (1978) [tmdbid-1234]/`, like film folders, so
  Jellyfin can't mix a show up with a remake or a namesake. A show you already have a folder for keeps it.

### Fixed
- **Versions of one film showed up as separate films in Jellyfin.** With the ids in the folder name, the
  files of a film's versions now start with the folder's whole name too (`Alien (1979) [imdbid-…]
  [tmdbid-348] - 1. Director's Cut.mkv`), which is what Jellyfin needs to show them as one film.
- **No stray `Season 01` folder while episodes wait for review.** The files waiting for their names were put
  in `Show/Season 01/.pending-review/`, even with season folders off; they now wait in
  `Show/.pending-review/S01/`. This also lets **Rename** move episodes that are still waiting for review.

## v0.11.0 — 2026-12-12

### Added
- **A DVD's episodes come off the disc in one MakeMKV run.** MakeMKV checks the whole disc before every rip
  it starts (on some DVDs about a minute per episode on the disc, so up to 9 minutes before each episode).
  A series DVD is now ripped in one run: the progress says *"All 8 titles in one go"*, titles you didn't
  tick are deleted straight away, and each episode is then checked as before; one whose file doesn't check
  out, or that the run didn't finish, is ripped again by itself. Blu-rays, a single title, or too little
  room for the whole disc keep one run per title. `[makemkv] dvd_one_run = false` turns it off.
- **A scan the drive broke off is caught.** When the drive can't read a spot while the disc is scanned, it
  can stop answering, and MakeMKV hands over only part of the disc (*How I Met Your Mother* season 7: all 8
  episodes found, 3 left). DiscRip now compares what MakeMKV found with what it handed over and asks before
  ripping anything: clean the disc with a soft cloth from the middle outwards, scan again, and if all its
  titles show up, rip as usual. Such a scan isn't kept, so the next one really reads the disc.
- **Split in two** in the episode review: a title the disc plays as one episode but IMDb or TMDB count as
  two (a double episode) becomes two rows with its number and the next, is ripped once and cut into two
  files at the chapter mark nearest the middle. The episodes after it move up by one; **Undo split** puts
  it back.
- **A slow scan says where its time went.** The log line after a scan lists MakeMKV's own steps and how
  long each took (`Disc scanned in 08:39; MakeMKV's steps: Opening DVD disc 00:03 · Scanning contents …`),
  and every MakeMKV message says when in the scan it came. (This was to be v0.10.1, which was never
  published on its own.)

## v0.10.0 — 2026-12-12

### Added
- **Only finished, checked files go into your library.** Each encode is now written in a `.encoding` folder
  in the rip folder (your PC's own drive) and checked there: its length and tracks, that it plays, its
  audio track names. Only then is it moved into the library; to another drive (a NAS) it is copied as
  `<name>.mkv.part`, which Jellyfin ignores, and renamed when the copy is whole. Jellyfin never sees a
  half-made file, and a moment without the NAS no longer spoils an encode that took an hour: DiscRip tries
  again after 30 s, 1 and 2 minutes, and after that **Retry** puts the finished file in without encoding it
  again.
- **The next encode starts at once.** The checks of a finished encode run while the next one is already
  encoding, instead of before it (about 5 minutes saved over a 22-episode season).
- **A disc that goes in again isn't scanned again.** MakeMKV's scan takes up to several minutes on some DVDs
  (*How I Met Your Mother* season 5: 4 to 5 minutes a disc). DiscRip keeps each disc's scan by its
  ContentHash for 60 days, so the same disc is ready in a second the next time (after Cancel or Skip for
  now, or to rip what is missing). **Forget this disc…** forgets its scan too.
- **TMDB's answers are kept for 3 days**, so a disc looked up again asks TMDB nothing; when TMDB can't be
  reached, an older answer (up to 60 days) is used.

### Changed
- **A file that fails its checks is kept in the rip folder** as `<name>.CHECK-ME.mkv`, not in the library.
- **One window.** The v0.6 window and the classic one are gone, with Settings → *Window layout*. A `window =`
  line left in `config.toml`, or `--classic` on an old shortcut, is ignored.

## v0.9.2.1 — 2026-12-12

The program is the same as v0.9.2.

### Added
- **CLAUDE.md**: the working rules for Claude when it works on DiscRip (also in the cloud project):
  every push is a release with the Windows zip, README and CHANGELOG are written at each push, green means
  done in the app, and what a cloud session can't reach (the discs, the drive, the library).

## v0.9.2 — 2026-12-12

### Added
- **Episodes MakeMKV cuts short are ripped whole.** Some DVDs hold an episode in two parts that MakeMKV
  reads only the first of (*How I Met Your Mother* season 4: 5 minutes of a 20-minute episode, twice).
  DiscRip reads the disc's own index while scanning and sees it. When such an episode is to be ripped, it
  makes a copy of the disc, joins the episode's parts into one in the copy's index, rips the whole episode
  from the copy, and deletes the copy. Only then: a normal disc is never copied. Without room (~10 GB) or
  when the parts aren't one after the other on the disc, the part MakeMKV reads is ripped and marked.
- **The episode count you type is kept.** Say a disc has 8 episodes and the length check would leave 7:
  the titles it dropped that come closest to an episode go back in, and when no title can be the missing
  one, the log says so.
- **A "play all" title is cut at every chapter** when it has one chapter an episode, also when the
  episodes are of uneven length (*Murder Drones*: 17 to 27 minutes). TMDB's episode lengths help count
  them, and a disc named for a show with one long title of chapters is taken as a series.
- **One episode?** in the episode review: select two titles (Ctrl+click) and DiscRip says whether they are
  one episode between them, by their lengths against the disc's other episodes and TMDB's, and where they
  are on the disc.
- **Forget this disc…** (right-click an encode): DiscRip forgets it ripped that disc, also in the season's
  session, so it can be ripped again with other choices.
- **Check episodes… lists what to fix and has a Fix the names button**; three or more episodes in a ring
  are put right too, also by themselves after a rip.
- **Wrong film? takes a TV series' IMDb number** and says it is a series, not a film (*Murder Drones*).

### Fixed
- **An episode was left out as "too short"** when MakeMKV read only its first part: the length checks now go
  by the episode's full length on the disc.
- **The episode check swapped names across discs**: a swap is now only trusted when the episode belongs
  near that disc's episodes and its length fits TMDB's.

### Earlier, not released as v0.9.1

### Added
- **Which episode is it really? DiscRip reads the subtitles and checks.** Right after a series disc is
  ripped (while the encodes run), the episodes' subtitles are read as text and held up against TMDB's
  summary of every episode of the season, in Danish and English. A word counts when an episode says it at
  least twice and clearly more than the show's other episodes: *Halloween* for *The Slutty Pumpkin*,
  *Philadelphia* for *Sweet Taste of Liberty*. To be sure it needs two such words, or one said three times
  or more, and a clear lead over every other episode; otherwise it says "can't tell" and the name stays.
- **Two titles holding each other's episodes swap names by themselves.** The *How I Met Your Mother* DVDs
  have *The Duel* before *Matchmaker* and *The Pineapple Incident* before *Belly Full of Turkey*; DiscRip
  now names them right. One still to be encoded comes out with the right name, one already encoded is
  renamed, and the disc remembers it for next time. An episode that fits another one better without a
  partner gets a note in the Encode queue's Info.
- **Right-click finished episodes → Check episodes…** checks files you already have (the whole season in
  that folder when you pick one) and offers to swap names.
- Settings → Behaviour → **Check which episode each file is** (`check_episodes`, on). DVD and Blu-ray
  subtitles are pictures: DiscRip decodes them itself and reads them with Tesseract, which Subtitle Edit
  brings (Subtitle Edit itself can hang when run from a command line). About 10 seconds an episode.

### Fixed
- **A show named in initials on the disc kept the initials as its name**: `HIMYM_S1_D1` was filed under
  `TV/Himym/`. The show now gets TMDB's name (*How I Met Your Mother*) when the label is its initials, and a
  later disc with the initials carries on the same season.
- **The next disc of a box set was asked about** ("rip it as a series? no = movie") when its scan found only
  a few titles, e.g. after DiscRip was closed in the middle of a scan. A disc labelled like the season's
  other discs (`HIMYM_S1_D3` after `D1` and `D2`) with nothing of film length is now the series, not asked.

## v0.9.0.2 — 2026-12-06

### Changed
- **The README describes everything up to now**: the XXX warning with its burning countdown, Wrong film?,
  film names from disc labels of initials, a series session that ends by itself, the last-disc warning, the
  Encode queue's Length/Size/Encoded columns, making things bigger to read, Notes…, the free-space and
  playback checks, and carrying on after a crash. The project page on GitHub has a real description too.

## v0.9.0.1 — 2026-12-06

Everything in v0.9.0, with the Windows program fixed.

### Fixed
- **The XXX countdown in the Windows program.** The build left out Qt's multimedia, which draws and records the
  countdown, so the downloaded program would have used the plain warning video. It's included now
  (the download is a little bigger).

## v0.9.0 — 2026-12-06

### Added
- **An XXX warning before adult films.** Pick a short warning video in Settings → Behaviour
  (`xxx_warning_video`). A film TMDB marks "adult" gets it joined onto its start by itself after the encode;
  **Add XXX warning** (by the film's name on the disc card, in the Encode queue and its right-click menu) adds
  it to any film, also one that's already finished. The file becomes `Name (Year) - XXX.mkv`, with " - XXX" in
  its own title too. Only the warning is encoded, to match the film's picture and sound; the film itself isn't
  encoded again, and its other audio tracks and subtitles move later by the warning's length.
- **A burning countdown on the warning.** Your video's card is held still for `xxx_warning_seconds`
  (20 by default, at least 5) while a red ring under it burns down like a fuse, the seconds counting down in
  its middle, then it fades out and the film starts. 0 uses your video exactly as it is. The countdown is built
  once and kept in DiscRip's cache.

## v0.8.6 — 2026-12-06

### Added
- **A series session ends by itself** once every episode of the season is in your library or waiting to be
  encoded; the window goes back to *Detect*, so the next disc is looked at afresh. Only when TMDB or IMDb
  knows how many episodes the season has, and not while titles were skipped for now or names wait for review.
- **A small warning on a box set's last disc** (TheDiscDB's disc 6 of 6) when the season ends short of the
  episodes TMDB/IMDb list, or runs one (or more) over: a bonus feature or a double episode taken for one?
- **Make things bigger to read**: drag a column's edge in its header, drag the gaps between the studio window's
  panes, or hold Ctrl and scroll (Ctrl + / Ctrl − / Ctrl 0) for bigger text on a tab. It goes back to normal
  on another tab, unless Settings → Behaviour "Keep my column widths, pane sizes and text size"
  (`keep_sizes`, off by default) is on: then it's kept, also after a restart.
- **Encode queue: Length, Size and Encoded columns.** Size is the rip's size, remembered after the raw file is
  deleted; Encoded counts up while the file is written (hover: how much of the rip it came to).

### Fixed
- **A film during a series session was taken for the series.** A feature-length title on a disc whose label
  isn't one of the show's discs is now ripped as a movie.
- **Encode settings showed the Blu-ray preset for a DVD.** The card now shows the preset the disc in the drive
  is encoded with (your DVD preset for a DVD, the series preset for a series), and names the others under it.
- **A bonus feature of an episode's length was taken for an episode** when no episode of the season has its
  length.
- **Films TMDB marks "adult" weren't found** (*I Jomfruens tegn* became *Danish Pastries*): they are searched
  too, and a film in one of your languages keeps its own title.

## v0.8.5 — 2026-12-05

### Added
- **Films named from a disc label of initials**: `JD_MTM_EURO` is now *Jeff Dunham: Minding the Monsters* (2012).
  When the label reads as initials, DiscRip looks for a title with those initials whose length fits the main
  title. IMDb's TV specials and videos are now in its data too (most stand-up and concert DVDs); the IMDb data
  is downloaded again once for that.
- **Wrong film?** by the poster for film discs: search TMDB/IMDb, paste an IMDb number, or use the name just as
  you typed it. The file and folder get the new name (with its ids), also when you pick it while the disc rips,
  and the disc remembers it, so it is named right the next time it goes in.
- **Encoded column** in the This disc table: the file's size while it encodes and when it's done (hover for how
  much of the disc's size that is). Size shows the size on the disc again.
- **A disc going in is noticed at once** (Windows device events) instead of the drive being checked every few
  seconds.

### Fixed
- **A season showed one episode too many** (Heroes season 1: 24 instead of 23), with the extra one always
  "missing". IMDb lists an unaired pilot as episode 0; episodes are now counted by their numbers.
- A disc named only after its label ("Jd Mtm Euro") was remembered with that name, so it was never looked up
  again. Such a name is no longer kept, and an old one is looked up again.
- `SCN`, `EUR`, `EURO` and `EUROPE` in a disc label count as region words (`STORMVARSEL_SCN` reads *Stormvarsel*).
- Looking a film up could crash when a label with a region code glued to it (`ALIENUS`) found nothing.

## v0.8.4 — 2026-12-05

### Added
- **The IMDb number in the movie folder name**, next to the year and the TMDB id:
  `Alien (1979) [imdbid-tt0078748] [tmdbid-348]` (Plex: `{imdb-tt0078748} {tmdb-348}`), so Jellyfin can't
  mistake a film for a remake or another film with the same title. The number comes from TMDB, or from
  IMDb's own data files (same name and same year) when there is no TMDB key; when neither is sure, it is
  left out. `[behavior] folder_ids = "none"` still leaves all ids out.
- **Size before and after encode in the This disc table**: once a title is in the library, its Size shows
  both, e.g. `8.21 GB → 1.42 GB` (on the disc → the finished file).

## v0.8.3 — 2026-11-30

### Fixed
- **The window made itself too big** (wider than the screen) once a disc was done, so you had to resize it.
  A long log line, file path or episode name asked for room for all of its text, and the window grew to
  give it. Long text is now cut at the edge instead, and the window keeps the size you give it.

## v0.8.2 — 2026-11-30

### Fixed
- **Every DVD episode was flagged "subtitle 1, 2 is empty in the finished file"**, which turned both bars
  red even after *Done*. The check after an encode only reads Blu-ray (PGS) subtitles; DVD (VobSub)
  subtitles were not read but counted as 0 lines. Only tracks that were actually read are counted now, so
  a DVD's subtitles are no longer called empty. An empty Blu-ray subtitle is still flagged.
- The same mistake could make "keep the subtitle with the most lines" (two subtitles in one language) see a
  DVD's subtitles as empty. Fixed with it.

## v0.8.1 — 2026-11-30

### Fixed
- **This disc**: in a low window the **Audio kept** and **Subtitles kept** cards were drawn over the titles
  table. The tab now scrolls instead.
- A disc with many languages no longer makes the cards long: the tracks that are not kept are one grey line
  ("12 more not kept: Italian, Spanish, French, …").
- A left-out title's reason is short in the **Becomes** column ("Possible episode: 42 min"); point at it for
  all of it.
- The rip **Speed** said *stalled* while the disc was ripping: Windows often gives a file that is still being
  written its old size. The speed now comes from MakeMKV's own progress and the title's size.
- The log lines along the bottom showed the time twice.

## v0.8.0 — 2026-11-30

### New
- **Notes…** (beside *Shut down*, and File → Notes…): a little notepad for mistakes you spot, to fix later.
  It saves as you type; **Note the disc** starts a line with the time and the disc in the drive.
- **Free space is checked before each title is ripped**: a title that doesn't fit stops the disc with
  "it needs 7.6 GB and W: has 2.1 GB free" before MakeMKV starts (Watch goes on to the next disc).
- **Every encode is played**: VLC looks at the start, middle and end of each finished file. A file with no
  picture is renamed `.CHECK-ME` and the ripped file is kept (`check_playback`, on by default).
- **Watch carries on after a crash or power cut**: DiscRip asks "Carry on watching?" when it starts again
  and says yes by itself after a minute.
- **Learned encode speed**: the time left of waiting encodes comes from how fast your preset encoded before.
- **Episode numbers from TheDiscDB lengths**: when TheDiscDB doesn't know your disc but knows the show, the
  disc's episode lengths are matched against the show's (PAL speed allowed for); used only when exactly one
  place fits.
- **Studio window, closer to the design**:
  - the disc card shows **Found by**, **On the disc**, **Original language**, **Format**, a **Wrong show?**
    button and **Becomes:** where the files go;
  - rows of figures under the bars: rip **Speed** (*8.2 MB/s · 6.1×*), **Time left**, **Re-reads**,
    **Started**; encode **Speed** (fps), **Time left**, **Size** (*312 → ~820 MB*); the rip speed is also in
    the status chip;
  - **drive cards**: the disc in each drive, *Reading at 6.1×* while it rips, *No disc* for an empty drive;
  - **This disc** is a table: Rip, Title, Becomes, Length, Size, Chapters, Audio and a coloured Status pill,
    with "5 of 11 picked" and **Show all 11** for the titles left out (and why). Under it **Audio kept** and
    **Subtitles kept** for the main title;
  - **Encode queue · 3** on its tab, and the log's **last three lines** along the bottom (click: the Log tab).

### Fixed
- After a disc was done and ejected in Watch mode, the bar turned **red** ("looks stuck") while Watch
  waited for the next disc. It stays as it is now, and the next disc starts a fresh card.

## v0.7.5 — 2026-11-30

### Fixed
- **DVD episodes marked as duplicates**: a DVD numbers each title's own pieces, so different episodes can
  have the same piece list ("1-9,10") and every episode after the first was left out as a "duplicate". A
  title is now a duplicate only when it plays the same pieces *and* is as long (within 2 seconds) *and* as
  big, to the byte, as the title it copies. Two episodes of the same length are both ripped.

### New
- **A safety check against the show's episode lengths** (TMDB): every title left out, as a duplicate or an
  extra, that is as long as one of the season's episodes gets a "check: 41 min is an episode's length on
  TMDB" note in the review and a warning in the log; in Watch mode the disc is flagged.

## v0.7.4 — 2026-11-30

### Changed
- **A TV series asks about other languages once**: your answer to "Are you sure you don't want Japanese
  too?" (no, or what you ticked) is kept with the show's session and used for the rest of its discs, found by
  the disc's name (FIREFLYUS_D2 is Firefly), also in Watch mode, where nobody can be asked. Films are still
  asked each time.
- The Series tab says what you answered, with **Ask again** to be asked on the next disc. **Extra language…**
  still adds a language to one disc.

## v0.7.3 — 2026-11-30

### New
- **Last disc** for Watch: while watching, press **Last disc** (beside Watch, or Disc → This is the last
  disc). Watch stops once that disc is ripped (or the next one you put in, if the drive is empty) instead of
  waiting for another, the encodes carry on, and with **Shut down the PC when done** ticked the PC shuts
  down when they are finished. Press it again if it wasn't the last disc after all. The Watch button and the
  status chip say "last disc" while it's on.

### Changed
- **Shut down the PC when done** now works with Watch (via Last disc); before, Watch never ended, so the PC
  never shut down.

## v0.7.2 — 2026-11-30

### New
- **Continue a show** (File → Continue a show…, also in the Disc menu and the Series tab): lists the shows
  you have ripped with how many episodes of each season are in your library, makes the one you pick the
  current session again, and says which episodes are missing and which disc each was on
  ("E04 Shindig — on FIREFLYUS_D1").
- **A disc you ripped before rips only what's missing**: put it in again while an episode of the season is
  missing from your library, and DiscRip asks "E04 Shindig is missing from your library and on
  'FIREFLYUS_D1'. Rip only that?". The review has only that episode ticked, with its own number. Episodes
  still waiting in the encode queue don't count as missing.

### Changed
- **The Season squares go by the files in your library** (`S01E04`, `S1.E4` and `1x04` names), so a missing
  episode shows as an empty square even when an old queue entry says otherwise.
- The Series tab lists the episodes missing from your library.

## v0.7.1 — 2026-11-29

### New
- **Storage like Explorer**: each drive your rips, films and shows are on gets one row with its icon, name
  ("M1 (\\\\NAS) (Z:)", "Work (W:)"), a blue bar (red when over 90% full) and "19.0 TB free of 52.3 TB",
  counted the way Explorer counts. Films and shows on the same drive show once.
- **The right pane as cards**, like the design: *Encode settings* (Video, Size, Audio, Container read from
  your HandBrake preset, with the preset's name as a chip), *Files it will make* (scrolls sideways for long
  names), *Tonight* (the rip and the encodes on one clock, "all done ~ 22:40") and *Season* ("5 / 14" with
  big squares, seven to a row, and what's next).
- **Menus in the top bar**: File, Disc, Queue, Settings and Help sit beside the show's name, with status and
  CPU chips, like the design.

### Changed
- **About DiscRip** moved from Settings to **File → About DiscRip…**.

## v0.7.0 — 2026-11-29

### New
- **The Studio window**, now the default: the buttons along the top; drives, encode queue, recent encodes and
  free library space on the left; the disc in the middle; the files it will make, encode settings, the
  season's episodes and the Shut down / E-mail me tick boxes on the right.
- **A progress ring around the spinning disc**, beside the show's name: it fills blue as the disc gets done
  (ripping a title is the first half, encoding it the second), with a glowing spark at the head of the arc,
  and turns green when everything is in your library. "35% of the disc done" under it.
- **File → Settings → About**: version, who made it, links to the project page, new versions and reporting a
  problem, what DiscRip is built on, where your settings and data are, Open the data folder, Copy version info.

### Changed
- **Window layout** in Settings: *studio* (default), *new* (the v0.6 window) or *classic*
  (`[behavior] window`). Skip for now / Stop ripping still only show when the rip bar turns red.

## v0.6.4 — 2026-11-29

### New
- **A live spinning disc** beside the Disc box (Drive, Disc is a, Languages): it turns while the drive
  reads the disc (scan and rip), stops when you pause, stands still when a disc is in but not being read,
  and is a faint outline when the drive is empty.

## v0.6.3 — 2026-11-29

### New
- **Skip for now** on a bad disc: when the drive has been stuck on one bad spot for a minute, the rip bar turns
  red (only the rip bar) and **Skip for now** and **Stop ripping** appear under it. Skip for now leaves that
  title (no slower second try) and goes on with the next one; the disc is noted with what was skipped. Put
  the disc in again later and only the skipped titles are ripped, with the same episode numbers, without
  asking "already ripped, rip it again?". Works in Watch mode too.

## v0.6.2 — 2026-11-29

### New
- **Poster size slider**: File → Settings → Behaviour → *Poster size* (80–400 px wide, 150 by default;
  `[behavior] poster_size`). The posters change size as soon as you save, and their boxes make room.

### Changed
- Bigger, sharper posters in the new window (150 px wide, fetched at 500 px). **Wrong poster?** sits by the
  *Ripping* heading, and each bar beside its poster, so nothing is drawn over the poster.

## v0.6.1 — 2026-11-29

### Changed
- The README describes 0.6.0: the year check, episodes checked against TMDB's episode list, the show's
  films, Wrong poster? with its safeguards and undo, and where to download the Windows zip.

## v0.6.0 — 2026-11-29

### New
- **A new window**: the Progress box shows **ripping on the left and encoding on the right**, each with its
  own poster, and a row of steps (Scan › Identify › Review › Rip › Encode n of m › Done). The Disc box keeps
  every button it had.
- **This disc** tab: every title on the disc with its own status from *Ripping* to *In library*, *check
  length* marks, and box-set squares for a series. The Shut down / E-mail me boxes moved here.
- **Library** tab: your films and shows with posters, search, and *Something missing* (episode gaps). Pick a
  file to translate or check its subtitles, play it or open its folder.
- Colours: green only for done; blue for ripping and encoding; grey waiting; red failed or missing.
- **Wrong poster?** under the rip poster (or click the poster): when the poster shows another show than
  the disc, pick the right one from a list of five shows of that name, each with poster, year and
  original title. The show's name, year and episode titles change, and so does every episode of the
  season: waiting, being encoded (moved as soon as it is done) or already in your library. The rip goes on;
  the titles still to come get the right names. Picking a show that already has a session joins it.
  The list starts with DiscRip's guess (pick it to take back a pick that is still waiting) and greys out
  shows newer than your disc. Paste an IMDb number or link (`tt0303461`) to find a show directly. Enter
  only searches: a show is used only when you click it and **Use this show**.
- Show changes are safe: DiscRip asks before renaming files already in your library ("This renames 4
  file(s) in Z:\TV\Firefly Wedding to Firefly (2002)…"); checks every move first and changes nothing if a
  new name is taken (it never renames onto another file), a file is missing or the library drive can't be
  reached; puts every file back if the drive drops partway; and sets the new title inside each file.
  **File → Undo last show change…** gives every file its old name and the season its old notes back.
- The Wrong show list shows each poster as soon as it is here (a grey card where TMDB has none), and
  says so plainly when every other show of that name is newer than your disc.
- Saved posters are thrown away after a day, so a wrong one never sticks; a TV folder without a year
  ("Z:\TV\Firefly") gets the poster of the show your season is for, not a namesake's.
- The poster tint follows a light/dark switch; "Becomes X after this title" stays on screen while ripping.
- **Episodes are checked against the season's real episode list**, in order (TMDB's lengths, in DVD
  order when the names are): the title in episode n's place is episode n when it is within 4 minutes of
  it, or episodes n and n+1 together (a double, `1-2`) when it is within 5 minutes of those two; the next
  title is then checked against the next episode. A title that is neither (and not of an ordinary episode's
  length), or that would come after the season's last episode, is not counted: it becomes an extra noted
  **possible episode** (tick it in the review and it is numbered in its place). Firefly: Serenity (88 min
  on TMDB) is episode 1, not 1-2; disc 2's 24-minute title is no longer episode 6; the documentaries after
  episode 14 are extras.
- **Films on a series disc come from the show's own list of films**: the films based on the show, of its
  series or of its franchise, as Wikidata links them (TMDB gives the show's Wikidata entry), each with
  its TMDB length: Firefly → Serenity; Neon Genesis Evangelion → The End of Evangelion, Death (True)²,
  Death and Rebirth, the Rebuild films. The list is kept 30 days per show. Films found only by the show's
  name come after them and are noted "check it". A feature-length title that is no episode and fits one
  is ripped as that film; extra material is never taken for one. A film as long as a double episode:
  when two titles fit as double episodes, the last one is the film (only a film of the show's own list
  does this); when only one does, it stays two episodes. Either way the review notes it so you can check.
- **The window takes the poster's colour**: a soft tint of the rip poster's main colour. Bars and steps keep
  their own colours.
- **The old window stays available**: `discrip-gui --classic`, `discrip gui --classic`, or
  `[behavior] window = "classic"` (**Settings → Window layout**).

### Fixed
- **A show is never newer than its disc**: the disc's own file dates give the year it was made, and the
  TMDB match is fixed by name *and* year before the poster is shown. Firefly (2002) can no longer become
  Firefly Wedding (2025) just because the newer one has more votes.

## v0.5.0 — 2026-11-27

### New
- **Translate subtitles, only when you click**: right-click a finished encode → **Translate subtitles…**,
  **File → Translate subtitles in a file…**, or `discrip translate <file.mkv> --track N`. An English track
  becomes Danish (or a Danish one English) and is added to the same file as a new track, "Danish (machine
  translated)", not switched on by itself. Picture subtitles are read as text by Subtitle Edit first. Only the
  subtitle text is sent: Google Translate (no key) or DeepL (`[translate] engine = "deepl"`, free key).
- **Type any episode number in the review**: `11` for one episode, `1-2` for a file holding two. Only that
  row changes. A title DiscRip guessed as two episodes (Firefly's 86-minute pilot) becomes one when you type
  one number, so the next episode can be 2 instead of 3. The list shows doubles as `1-2`.
- **Episodes in DVD order**: `[series] episode_order = "dvd"` (the default) names episodes in the order
  on the discs, from TMDB's DVD order: Firefly is `S01E01 Serenity`, `S01E02 The Train Job`,
  `S01E03 Bushwhacked`, not IMDb's TV order (*Serenity* as episode 11). Shows TMDB has no DVD order for keep
  the TV order; `"aired"` always uses it.
- **Length check for episodes**: an episode more than 20% longer or shorter than the disc's usual episode
  gets a note in the review; a double episode is compared against twice the usual length.

### Fixed
- **Discs where MakeMKV gives every title the same file name** (Firefly's Blu-ray: `FIREFLY- DISC 1.mkv`):
  each title now gets a file of its own. Before, the second title failed on the first one's file while it was
  being encoded, DiscRip took the older file for it ("length is 5202 s but the title is 2563 s"), and once the
  first episode was encoded and its raw file deleted, the next one's encode found "raw file is gone".
  MakeMKV's "0 titles saved" now always counts as a failed rip, and the encode queue never deletes a raw file
  another waiting encode still uses.
- **Disc names with the region stuck on**: `FIREFLYUS_D1` is found as *Firefly* (any show or film, `…US`,
  `…UK`, `…DK`, `…NORDIC` …) when TMDB or IMDb knows the name without it.
- **Posters**: only a TMDB result with that very name (and year, when known) is shown; no poster rather than
  another film's or show's.
- **Japanese letters in VLC on Firefly**: TMDB's search for "Firefly" also finds this year's Japanese show
  *Firefly Wedding* (ホタルの嫁入り), and DiscRip took it, so the files' title read `Firefly (ホタルの嫁入り) …`
  and Firefly counted as a Japanese show. Only a show or film with exactly that name (the most voted-for when
  there are several) is taken now, for the original language, title, episode titles and poster. The file's
  title (which VLC shows when a video starts) also never includes an original title in non-Latin letters.

## v0.4.1 — 2026-11-24

### New
- **Black-and-white films are encoded in grayscale** (HandBrake `--grayscale`): five small frames are looked at
  with VLC before the encode, and only a film without colour in any of them counts (one coloured scene and
  it's a colour film). Once per disc for a series; extras are never checked. `[handbrake] grayscale_for_bw`.

## v0.4.0 — 2026-11-24

### New
- **"Are you sure you don't want Japanese too?"**: a film or show made in a language you don't keep, with that
  audio on the disc, asks right after the scan whether to keep its audio, its subtitles or both for this
  disc. The language is TMDB's, double-checked against the country it's from (a dub listed first on the disc
  never triggers it); IMDb finds the film when TMDB's name search doesn't. When TMDB can't tell, the disc's
  other audio languages are offered, nothing ticked.

## v0.3.0 — 2026-11-24

### New
- **One folder per show**: episodes go straight into `TV/<Show>/` (no `Season 01` folders); specials
  (`S00Exx`) sit with them, extras in `<Show>/Extras/`. `[series] season_folders = true` keeps the old layout.
- **Bonus short films on movie discs** (Paperman on *Wreck-It Ralph*, the Pixar and DC Showcase shorts) are
  ripped as films of their own, `Movies/Paperman (2012)/…`, without asking. Several shorts on one disc
  (the DC Showcase shorts on Batman: Death in the Family) are matched closest length first. Found from TheDiscDB's names, or
  TMDB's shorts from the same studios whose length fits, released closest to the film.
  `[behavior] find_short_films = false` turns it off.

- **Discs of short films only** (Pixar Short Films Collection, DC Showcase Original Shorts Collection): every
  short is named from TMDB by lining the disc up with the studio's shorts in release order, and filed as its
  own film in a folder named after the collection.
- **Length check against TMDB**: a main title much shorter than the film's runtime is swapped for the title
  that has the film's length (when DiscRip picked it), or flagged.
- **Films on two discs** are ripped as part1/part2 (Jellyfin and Plex play them as one) and joined into one
  file when both are encoded.
- **TMDB id in movie folder names**: `Alien (1979) [tmdbid-348]` (or Plex's `{tmdb-348}`;
  `[behavior] folder_ids`).
- A disc whose own film is short (Batman: Death in the Family, 31 min) is ripped as that film when TMDB knows it.

### Better
- `discrip retitle` also renames episodes that sit straight in a show's folder.

## v0.2.0 — 2026-11-24

### New
- **Pause / Resume** button: freezes ripping, cutting and encoding exactly where they are. A pause is not
  counted as a stall or as a hard-to-read spot, and the automatic pause while a disc rips never undoes it.
- **IMDb episode titles** (`[series] episode_titles`): IMDb's original titles (`imdb`: "Shito, Shuurai"),
  its main titles (`imdb-english`: "Angel Attack") or both (`imdb-both`: "Shito, Shuurai (Angel Attack)").
- **IMDb-style episode names**: `S{season}.E{episode} ∙ {episode_title}` → `S1.E1 ∙ Shito, Shuurai.mkv`.
  Double episodes and missing titles work in any naming style.
- **`discrip retitle`**: renames the episodes already in your TV folder to your naming and titles
  (preview first, `--apply`, `--undo`).
- **Film names for series boxes**: films on a series disc (The End of Evangelion) are found on TMDB by
  length and double-checked on IMDb; the episode review notes which names were found or missing.
- **Films are named from TMDB/IMDb** when TheDiscDB doesn't know the disc, checked against the length.

### Better
- A rip that stops early (Cancel, error, Ctrl+C, crash) deletes its half files and empty raw folder; the next
  rip cleans up after a killed one. Finished titles stay for their encode.
- Cutting a double feature says "films", with their names, instead of "episodes".
- README rewritten as a quick-start page with every feature; the full reference is in `docs/GUIDE.md`.

## v0.1.0

The first version: MakeMKV ripping with a language rule, HandBrake encoding with your preset, TheDiscDB
identification, TV series sessions, watch mode, the desktop app, subtitle checks, DVD splitting, double
features, posters, e-mail and shutdown when done.
