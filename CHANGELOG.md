# Changelog

Every version is a GitHub release (`vX.Y.Z`, under **Releases**) with the Windows program as a zip.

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
