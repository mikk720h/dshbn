"""One disc, start to finish: scan -> decide -> rip -> verify -> queue encodes.

UI-independent. Everything that needs a human goes through a `UI` object: the CLI passes a
terminal implementation, `watch` passes NonInteractiveUI, the GUI passes dialogs.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from discrip import handbrake, identify, makemkv, playlist, series, tracks
from discrip.config import Config
from discrip.jobqueue import HELD, EncodeQueue, Job, move_output
from discrip.logsetup import log
from discrip.naming import clean_label, edition_label, long_path, movie_name, plan_movie_outputs, safe_name
from discrip.thediscdb import TheDiscDB
from discrip.titlepick import KnownDiscs, find_by_source, match_db_titles, remember
from discrip.tools import Toolset
from discrip.verify import verify_probe


class UI:
    """Questions the pipeline may ask. Returning None means 'nobody to ask' (watch mode)."""

    def ask_titles(self, candidates, why: str) -> list[int] | None:
        return None

    def confirm(self, question: str, default: bool = True) -> bool | None:
        return None

    def ask_text(self, question: str, default: str = "") -> str | None:
        return None

    def review_episodes(self, plans, show: str, naming: str, first_episode: int, session) -> bool | None:
        return None

    def ask_tracks(self, title, groups) -> dict[int, list[int]] | None:
        """groups: tracks.TrackGroup list. Return {group index: track numbers to keep}."""
        return None

    def rip_progress(self, fraction: float, status: str) -> None:
        pass

    def rip_started(self, label: str, index: int, total: int) -> None:
        pass


NonInteractiveUI = UI


@dataclass
class RipOptions:
    source: str = ""
    name: str = ""
    year: int | None = None
    titles: list[int] | None = None
    mode: str = "auto"              # auto | movie | series
    encode: bool = True
    extra_languages: list[str] = field(default_factory=list)   # this disc only, on top of [languages]


@dataclass
class RipResult:
    label: str = ""
    mode: str = "movie"
    ripped: list[Path] = field(default_factory=list)
    jobs: list[Job] = field(default_factory=list)
    flagged: str = ""
    skipped: str = ""               # reason the disc was not ripped


def _raw_dir(cfg: Config, label: str) -> Path:
    """A new, empty folder per disc: rip_title spots its output as 'the new .mkv in the folder'."""
    base = safe_name(f"{label or 'disc'} {time.strftime('%Y%m%d-%H%M%S')}")
    cfg.paths.rip_dir.mkdir(parents=True, exist_ok=True)
    for n in range(1, 1000):
        path = cfg.paths.rip_dir / (base if n == 1 else f"{base} {n}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue
    raise FileExistsError(base)


def _rip_and_verify(cfg: Config, tools: Toolset, sc, title, raw_dir: Path, extra: list[str], ui: UI,
                    choice: tracks.TrackChoice | None = None) -> tuple[Path, tracks.TrackChoice | None]:
    makemkv.log_track_plan(title, cfg)
    raw = makemkv.rip_title(tools.makemkvcon, sc.source, title, raw_dir, 0, extra, on_progress=ui.rip_progress)
    # stop before encoding if the rip is wrong (VerifyError propagates)
    p = verify_probe(raw, cfg.languages, tools.mkvmerge, tools.ffprobe, f"rip of title {title.id}", title.duration)
    return raw, tracks.check_against_file(choice, p.tracks if p else None)


def _rip_piece(cfg: Config, tools: Toolset, sc, part, todo, raw_dir: Path, extra: list[str], ui: UI,
               choice: tracks.TrackChoice | None, cut: dict) -> tuple[Path, tracks.TrackChoice | None]:
    """A piece of a title that holds several episodes: the first piece rips the whole title once and
    cuts out every wanted piece; later pieces just pick up their file."""
    if part.parent_id not in cut:
        parent = sc.info.title(part.parent_id)
        wanted = [p.title for p in todo
                  if isinstance(p.title, playlist.TitlePart) and p.title.parent_id == part.parent_id]
        log.info("Title %d holds %d wanted piece(s); ripping it once (%s), then cutting it apart", parent.id,
                 len(wanted), parent.source_file)
        makemkv.log_track_plan(parent, cfg)
        whole = makemkv.rip_title(tools.makemkvcon, sc.source, parent, raw_dir, 0, extra, on_progress=ui.rip_progress)
        verify_probe(whole, cfg.languages, tools.mkvmerge, tools.ffprobe, f"rip of title {parent.id}", parent.duration)
        cut[part.parent_id] = playlist.split_title(tools.mkvmerge, whole, wanted)
        whole.unlink(missing_ok=True)       # every wanted piece is its own file now
    piece = cut[part.parent_id][part.id]
    p = verify_probe(piece, cfg.languages, tools.mkvmerge, tools.ffprobe,
                     f"piece {part.index + 1} of title {part.parent_id}", part.duration)
    return piece, tracks.check_against_file(choice, p.tracks if p else None)


def _track_fields(choice: tracks.TrackChoice | None) -> dict:
    if choice is None:
        return {}
    log.info("Encode will keep %s", choice.summary())
    return {"audio_tracks": choice.audio, "subtitle_tracks": choice.subtitles}


def rip_disc(cfg: Config, tools: Toolset, queue: EncodeQueue | None, opts: RipOptions, ui: UI,
             db_client: TheDiscDB | None = None) -> RipResult:
    tools.require("makemkvcon")
    source = opts.source or cfg.makemkv.drive
    if opts.extra_languages:
        cfg = replace(cfg, languages=cfg.languages.with_extra(opts.extra_languages))
        log.info("This disc also keeps: %s (one time)", ", ".join(opts.extra_languages))
        if cfg.makemkv.selection_rule:
            log.warning("[makemkv] selection_rule is set by hand, so MakeMKV won't pick up %s; only the encode "
                        "will. Clear selection_rule to rip them too.", ", ".join(opts.extra_languages))
    with makemkv.language_rule(cfg, tools.makemkvcon) as extra:
        sc = identify.scan(cfg, tools.makemkvcon, source, extra, db_client)
        store = series.SessionStore(cfg.state_dir)
        session = store.active()
        guess = series.detect_mode(sc.info, sc.db, cfg.series, opts.mode, session_active=session is not None)
        mode = guess.mode
        if guess.confirm:
            other = "movie" if mode == "series" else "series"
            answer = ui.confirm(f"This disc looks like a {mode} ({guess.reason}). Rip it as a {mode}? "
                                f"(no = {other})")
            if answer is False:
                mode = other
        log.info("Ripping '%s' as a %s (%s)", sc.label, mode, guess.reason)
        if mode == "series":
            return _rip_series(cfg, tools, queue, opts, ui, sc, extra, store, session)
        return _rip_movie(cfg, tools, queue, opts, ui, sc, extra)


# --------------------------------------------------------------------------- movie

def _rip_movie(cfg, tools, queue, opts, ui, sc, extra) -> RipResult:
    pick = identify.choose(cfg, sc, override=opts.titles, ask=ui.ask_titles)
    db = sc.db
    display, title_name, year = movie_name(cfg.behavior.naming, override=opts.name, year_override=opts.year,
                                           db_name=pick.name or (db.media_title if db else ""),
                                           db_year=pick.year or (db.year if db else None), label=sc.label)
    editions = {}
    if db:
        for tid, dt in match_db_titles(sc.info, db).items():
            editions[tid] = edition_label(dt.item_title, db.media_title, db.year)
    preset_file, preset_name = cfg.handbrake.movie_preset(sc.kind)
    ext = handbrake.output_ext_for(cfg.handbrake.output_ext, preset_file, preset_name)
    outputs = plan_movie_outputs(cfg.paths.output_dir, display, ext, pick.titles, editions)
    result = RipResult(sc.label, "movie", flagged=pick.flagged)
    chooser = tracks.TrackChooser(cfg.languages, ui.ask_tracks)
    choices = {title.id: chooser.choose(title) for title, _ in outputs}   # ask before ripping starts
    raw_dir = _raw_dir(cfg, sc.label)
    log.info("Name: %s", display)
    log.info("HandBrake preset for this %s: %r (.%s)", {"dvd": "DVD", "bluray": "Blu-ray"}.get(sc.kind, "disc"),
             preset_name, ext)
    for i, (title, dst) in enumerate(outputs, 1):
        ui.rip_started(f"{display} (title {title.id})", i, len(outputs))
        raw, choice = _rip_and_verify(cfg, tools, sc, title, raw_dir, extra, ui, choices[title.id])
        result.ripped.append(raw)
        job = Job(src=str(raw), dst=str(dst), preset_file=str(preset_file),
                  preset_name=preset_name, expected_duration=title.duration,
                  delete_raw=cfg.behavior.delete_raw_after_encode, label=dst.stem, kind="movie",
                  flag=pick.flagged, extra_languages=list(opts.extra_languages), **_track_fields(choice))
        if queue is not None and opts.encode:
            result.jobs.append(queue.add(job))
    if pick.source in ("ask", "thediscdb", "score", "override"):
        remember(KnownDiscs(cfg.state_dir / "known_discs.json"), sc.content_hash, sc.label, pick, title_name, year)
    if pick.flagged:
        log.warning("FLAGGED disc '%s': %s. Ripped %d titles; check them and delete the wrong one(s).",
                    sc.label, pick.flagged, len(pick.titles))
    return result


# --------------------------------------------------------------------------- series

def _disc_key(sc) -> str:
    return sc.content_hash or f"label:{sc.label}"


def _series_session(cfg, ui, sc, store, session):
    """Active session, or one started from TheDiscDB / by asking. Returns (session, provisional)."""
    if session:
        keep = ui.confirm(f"Continue the series session '{session.show}' season {session.season} "
                          f"(next episode {session.next_episode})? No = start a new session")
        if keep is not False:          # yes, or nobody to ask (watch mode)
            return session, False
        store.end()
        log.info("Ended the session '%s' season %d; starting a new one.", session.show, session.season)
    db = sc.db
    if db and db.media_type.lower() == "series":
        seasons = Counter(t.season for t in db.titles if t.item_type.lower() == "episode" and t.season)
        season = seasons.most_common(1)[0][0] if seasons else 1
        log.info("Starting series session from TheDiscDB: %s season %d", db.media_title, season)
        return store.start(db.media_title, season, year=db.year), False
    show = ui.ask_text("Show name", clean_label(sc.label))
    if show is None:  # nobody to ask
        s = store.start(clean_label(sc.label) or "Unknown Show", 1)
        log.warning("No series session and nobody to ask: using '%s' season 1 — naming held for review", s.show)
        return s, True
    season_txt = ui.ask_text("Season number", "1") or "1"
    try:
        season = int(season_txt)
    except ValueError:
        season = 1
    first = ui.ask_text("First episode on this disc", "1") or "1"
    return store.start(show, season, int(first) if first.isdigit() else 1), False


def episode_parts(cfg: Config, sc) -> dict:
    """{title id: [playlist.TitlePart]} for Blu-ray titles that hold several episodes in one playlist."""
    if sc.kind not in (None, "bluray") or sc.mount is None:
        return {}
    return playlist.splittable(sc.info, playlist.disc_clips(sc.mount, sc.info),
                               cfg.series.min_episode_seconds, cfg.series.max_episode_seconds)


def _find_piece(parts: dict, source_file: str):
    return next((x for pieces in parts.values() for x in pieces
                 if x.source_file.lower() == (source_file or "").lower()), None)


def _known_episode_plans(cfg, sc, parts: dict | None = None) -> list | None:
    entry = KnownDiscs(cfg.state_dir / "known_discs.json").get(sc.content_hash, sc.label)
    if not entry or "episodes" not in entry:
        return None
    plans = []
    for e in entry["episodes"]:
        t = find_by_source(sc.info, e["source_file"], e.get("duration")) or _find_piece(parts or {}, e["source_file"])
        if t is None:
            return None
        plans.append(series.EpisodePlan(t, True, e["season"], e.get("episode"), e.get("episode_title", ""),
                                        e.get("kind", "episode"), "known disc", "user" if e.get("episode_title") else ""))
    return plans


def _rip_series(cfg, tools, queue, opts, ui, sc, extra, store, session) -> RipResult:
    session, provisional = _series_session(cfg, ui, sc, store, session)
    key = _disc_key(sc)
    result = RipResult(sc.label, "series")
    if session.has_disc(key):
        done = session.discs[key].get("episodes", [])
        again = ui.confirm(f"'{sc.label}' was already ripped in this session "
                           f"({', '.join(f'E{e:02d}' for e in done) or 'no episodes'}). Rip it again?", default=False)
        if not again:
            result.skipped = "already ripped in this session"
            log.warning("Skipping '%s': %s.", sc.label, result.skipped)
            return result

    parts = episode_parts(cfg, sc)
    known = _known_episode_plans(cfg, sc, parts)
    if known:
        plans, source = known, "known"
    else:
        plans, source = series.plan_episodes(sc.info, cfg.series, session.season, session.next_episode, sc.db,
                                             parts=parts)
    if cfg.tmdb.api_key:
        series.tmdb_fill_titles(session, cfg.tmdb.api_key)
    series.apply_known_titles(plans, session)
    if opts.titles:  # --title: rip exactly these, in this order
        by_id = {p.title.id: p for p in plans}
        for p in plans:
            p.include = False
        for tid in opts.titles:
            if tid in by_id:
                by_id[tid].include, by_id[tid].kind = True, "episode"
        series.renumber(plans, series.first_number(plans, session.next_episode))

    accepted = ui.review_episodes(plans, session.show, cfg.series.naming, session.next_episode, session)
    if accepted is False:
        result.skipped = "cancelled in review"
        log.info("Cancelled.")
        return result
    hold = accepted is None and (source == "heuristic" or provisional)
    problems = series.validate_plan(plans)
    if problems and not hold:
        raise series_error(problems)
    if hold:
        log.warning("Episode numbers for '%s' are a guess (%s); ripping everything, final names wait for "
                    "'discrip series review'.", sc.label, "no TheDiscDB match" if source == "heuristic" else source)

    store.save(session)
    raw_dir = _raw_dir(cfg, sc.label)
    preset_file, preset_name = cfg.handbrake.series_preset(sc.kind)
    ext = handbrake.output_ext_for(cfg.handbrake.output_ext, preset_file, preset_name)
    log.info("HandBrake preset for this %s series: %r (.%s)", {"dvd": "DVD", "bluray": "Blu-ray"}.get(sc.kind, "disc"),
             preset_name, ext)
    todo = [p for p in plans if p.include]
    chooser = tracks.TrackChooser(cfg.languages, ui.ask_tracks)
    choices = {p.title.id: chooser.choose(p.title) for p in todo}   # same layout on every episode: asks once
    pending_entry = {"disc_key": key, "label": sc.label, "plans": []}
    staging = Path(cfg.paths.series_dir) / safe_name(session.show) / f"Season {session.season:02d}" / \
        ".pending-review" / safe_name(sc.label or key)
    if tools.mkvmerge is None and any(isinstance(p.title, playlist.TitlePart) for p in todo):
        # say so now, not after a 40-minute rip
        raise playlist.SplitError("This disc has its episodes in one long title; cutting them apart needs mkvmerge "
                                  "(install MKVToolNix).")
    cut: dict[int, dict[int, Path]] = {}            # parent title id -> {piece id: file}
    for i, plan in enumerate(todo, 1):
        final = series.episode_path(cfg, session.show, plan, ext)
        dst = staging / final.name if hold else final
        ui.rip_started(f"{session.show} {plan.code}", i, len(todo))
        if isinstance(plan.title, playlist.TitlePart):
            raw, choice = _rip_piece(cfg, tools, sc, plan.title, todo, raw_dir, extra, ui, choices[plan.title.id], cut)
        else:
            raw, choice = _rip_and_verify(cfg, tools, sc, plan.title, raw_dir, extra, ui, choices[plan.title.id])
        result.ripped.append(raw)
        job = Job(src=str(raw), dst=str(dst), preset_file=str(preset_file), preset_name=preset_name,
                  expected_duration=plan.title.duration, delete_raw=cfg.behavior.delete_raw_after_encode,
                  label=f"{session.show} {plan.code}" + (f" {plan.episode_title}" if plan.episode_title else ""),
                  kind=plan.kind, review=key if hold else "", extra_languages=list(opts.extra_languages),
                  **_track_fields(choice))
        if queue is not None and opts.encode:
            queue.add(job)
            result.jobs.append(job)
        pending_entry["plans"].append({"title_id": plan.title.id, "source_file": plan.title.source_file,
                                       "duration": plan.title.duration, "season": plan.season,
                                       "episode": plan.episode, "episode_title": plan.episode_title,
                                       "kind": plan.kind, "job_id": job.id, "raw": str(raw)})

    session.record_disc(key, sc.label, [p.episode for p in todo if p.kind == "episode" and p.episode])
    if hold:
        session.pending_review.append(pending_entry)
        result.flagged = "episode naming waits for review"
    else:
        KnownDiscs(cfg.state_dir / "known_discs.json").put(sc.content_hash, sc.label, {
            "name": session.show, "season": session.season,
            "episodes": [{k: e[k] for k in ("source_file", "duration", "season", "episode", "episode_title", "kind")}
                         for e in pending_entry["plans"]],
        })
    store.save(session)
    log.info("%s season %d: next disc starts at episode %d", session.show, session.season, session.next_episode)
    return result


def series_error(problems):
    return makemkv.MakeMKVError("Episode plan has problems:\n    " + "\n    ".join(problems))


# --------------------------------------------------------------------------- review held series discs

def apply_review(cfg: Config, queue: EncodeQueue, session: series.Session, entry: dict, plans: list) -> list[str]:
    """Give a held disc its final names. Done encodes are moved; pending ones get a new target."""
    import os
    messages = []
    by_title = {e["title_id"]: e for e in entry["plans"]}
    for plan in plans:
        e = by_title.get(plan.title.id)
        if not e:
            continue
        job = queue.get(e["job_id"])
        # keep the file type the encode was planned with (with "auto" it depends on the preset)
        ext = Path(job.dst).suffix.lstrip(".") if job and Path(job.dst).suffix else \
            handbrake.output_ext_for(cfg.handbrake.output_ext, *cfg.handbrake.series_preset(None))
        final = series.episode_path(cfg, session.show, plan, ext)
        if not plan.include:
            messages.append(f"{plan.title.source_file}: unticked, left in place ({job.dst if job else e['raw']})")
            continue
        if job is None:
            messages.append(f"{plan.title.source_file}: no queue job found")
            continue
        if job.status == "running":
            messages.append(f"{plan.title.source_file}: still encoding; review again when it's done")
            continue
        if job.status == "done" and Path(job.dst).is_file():
            final = long_path(final)
            final.parent.mkdir(parents=True, exist_ok=True)
            os.replace(job.dst, final)
        queue.update(job, dst=str(final), review="",
                     label=f"{session.show} {plan.code}" + (f" {plan.episode_title}" if plan.episode_title else ""))
        messages.append(f"{plan.code}: {final.name}")
    session.pending_review = [p for p in session.pending_review if p["disc_key"] != entry["disc_key"]]
    session.discs.setdefault(entry["disc_key"], {"label": entry.get("label", "")})["episodes"] = sorted(
        p.episode for p in plans if p.include and p.kind == "episode" and p.episode)
    all_eps = [e for d in session.discs.values() for e in d.get("episodes", [])]
    if all_eps:
        session.next_episode = max(all_eps) + 1
    key = entry["disc_key"]
    KnownDiscs(cfg.state_dir / "known_discs.json").put(
        None if key.startswith("label:") else key, entry.get("label", ""), {
            "name": session.show, "season": session.season,
            "episodes": [{"source_file": p.title.source_file, "duration": p.title.duration, "season": p.season,
                          "episode": p.episode, "episode_title": p.episode_title, "kind": p.kind}
                         for p in plans if p.include]})
    staging = Path(cfg.paths.series_dir) / safe_name(session.show) / f"Season {session.season:02d}" / ".pending-review"
    for d in sorted(staging.glob("**/*"), reverse=True) + [staging]:
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    return messages


# --------------------------------------------------------------------------- rename a session

def _renamed(text: str, old_show: str, old_season: int, new_show: str, new_season: int) -> str:
    if text.startswith(old_show):
        text = new_show + text[len(old_show):]
    return re.sub(rf"\bS{old_season:02d}E", f"S{new_season:02d}E", text, count=1)


def rename_session(cfg: Config, queue: EncodeQueue | None, store: series.SessionStore, session: series.Session,
                   show: str, season: int) -> list[str]:
    """New show name and/or season for a session, and for its queued/encoded episodes."""
    old_show, old_season = session.show, session.season
    show = show.strip()
    if not show:
        raise ValueError("The show name can't be empty")
    if (show, season) == (old_show, old_season):
        return []
    store.rename(session, show, season)
    messages = [f"Session is now '{show}' season {season}"]
    root = Path(cfg.paths.series_dir) / safe_name(old_show)
    old_season_dir = f"Season {old_season:02d}"
    for job in list(queue.jobs if queue else []):
        try:
            rel = Path(job.dst).relative_to(root)
        except ValueError:
            continue
        parts = list(rel.parts)
        if len(parts) < 2 or parts[0] != old_season_dir:
            continue
        parts[0] = f"Season {season:02d}"
        parts[-1] = _renamed(parts[-1], safe_name(old_show), old_season, safe_name(show), season)
        new_dst = Path(cfg.paths.series_dir) / safe_name(show) / Path(*parts)
        label = _renamed(job.label, old_show, old_season, show, season)
        # .pending-review/<disc>/ sits two levels deeper than Season NN/
        depth = len(parts) - 1
        messages.append(move_output(queue, job, new_dst, label, cleanup_levels=depth + 1))
    for entry in session.pending_review:
        for e in entry.get("plans", []):
            if e.get("season") == old_season:
                e["season"] = season
    store.save(session)
    return messages


__all__ = ["UI", "NonInteractiveUI", "RipOptions", "RipResult", "rip_disc", "apply_review", "rename_session",
           "HELD"]
