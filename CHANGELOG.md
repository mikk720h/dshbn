# Changelog

Every version is a GitHub release (`vX.Y.Z`, under **Releases**) with the Windows program as a zip.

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
