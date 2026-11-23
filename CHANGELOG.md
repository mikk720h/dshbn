# Changelog

Every version is tagged on GitHub (`vX.Y.Z`, under **Tags**).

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
