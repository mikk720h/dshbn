"""Command-line interface."""

from __future__ import annotations

import argparse
import re
import shutil
import signal
import sys
import threading
import time
from pathlib import Path

from discrip import __version__, proc
from discrip.config import CONFIG_NAME, ConfigError, load_config, program_dir, user_config_dir
from discrip.handbrake import HandBrakeError
from discrip.logsetup import log, setup_logging
from discrip.makemkv import MakeMKVError
from discrip.pipeline import UI
from discrip.proc import ProcessError
from discrip.progress import ProgressBar, fmt_duration
from discrip.titlepick import TitlePickError
from discrip.tools import ToolNotFound, detect_tools
from discrip.verify import VerifyError

USER_ERRORS = (MakeMKVError, VerifyError, TitlePickError, ProcessError, HandBrakeError)


# --------------------------------------------------------------------------- argument parsing

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="discrip", description="Rip discs with MakeMKV and compress them with HandBrake.")
    p.add_argument("--version", action="version", version=f"discrip {__version__}")
    p.add_argument("-c", "--config", help="path to config.toml")
    p.add_argument("-v", "--verbose", action="store_true", help="show debug output")
    sub = p.add_subparsers(dest="command", metavar="command")

    sub.add_parser("check", help="validate config and show which tools were found")

    def disc_args(s):
        s.add_argument("--drive", help="MakeMKV source: disc:1, dev:/dev/sr1, iso:<file> or file:<folder>")
        s.add_argument("--mode", choices=("auto", "movie", "series"), default="auto")

    s = sub.add_parser("scan", help="scan the disc and show which title(s) would be ripped (dry run)")
    disc_args(s)
    s.add_argument("--title", type=int, action="append", help="force a title id (repeatable)")

    s = sub.add_parser("rip", help="rip -> encode -> organize one disc")
    disc_args(s)
    s.add_argument("--name", help='movie name, e.g. "Jagten" or "Jagten (2012)"')
    s.add_argument("--year", type=int)
    s.add_argument("--title", type=int, action="append", help="rip this title id (repeatable); overrides everything")
    s.add_argument("--no-encode", action="store_true", help="only rip; queue nothing")
    s.add_argument("--episodes", type=int, default=0, metavar="N",
                   help="series: the disc has N episodes; the play-all title is cut into N if they aren't separate")
    s.add_argument("--no-eject", action="store_true")
    s.add_argument("--shutdown", action="store_true", help="shut the PC down when done (60-second warning; cancel with shutdown /a)")
    s.add_argument("--at", metavar="HH:MM", help="start the rip at this time (the next one: tomorrow if it has passed)")
    s.add_argument("--in", dest="wait", metavar="HOURS", help="start the rip after this many hours (1-24)")

    s = sub.add_parser("watch", help="keep ripping: wait for a disc, rip, eject, encode in the background")
    disc_args(s)
    s.add_argument("--at", metavar="HH:MM", help="start at this time (the next one: tomorrow if it has passed)")
    s.add_argument("--in", dest="wait", metavar="HOURS", help="start after this many hours (1-24)")

    s = sub.add_parser("encode", help="encode existing MKV file(s) with your preset")
    s.add_argument("path", help="an .mkv file or a folder of them")
    s.add_argument("--name", help="movie name (only with a single file)")
    s.add_argument("--year", type=int)
    s.add_argument("--delete", action="store_true", help="delete the source file(s) after a verified encode")
    s.add_argument("--shutdown", action="store_true", help="shut the PC down when done (60-second warning; cancel with shutdown /a)")

    s = sub.add_parser("subs", help="show what is in a file's subtitle tracks (lines + sample pictures)")
    s.add_argument("path", help="an .mkv file (a rip or a finished encode)")
    s.add_argument("--keep", help="keep only these subtitle tracks in the file, e.g. 4 or 2,4 (nothing re-encoded)")

    s = sub.add_parser("translate", help="translate a file's English subtitles to Danish (or Danish to English), "
                                         "added as a new track")
    s.add_argument("path", help="a finished .mkv file")
    s.add_argument("--track", type=int, help="the subtitle track to translate (1-based); without it: list them")

    s = sub.add_parser("names", help="name the audio tracks of finished .mkv files after what is in them")
    s.add_argument("path", help="an .mkv file or a folder (searched with its subfolders)")

    s = sub.add_parser("retitle", help="rename episodes already in the TV folder to your episode naming "
                                       "(with IMDb's titles when [series] episode_titles = \"imdb\")")
    s.add_argument("--apply", action="store_true", help="rename them (without it: only show what would change)")
    s.add_argument("--show", default="", help="only this show (part of its folder name)")
    s.add_argument("--undo", metavar="TSV", help="put back the names of an earlier run (its retitle-*.tsv file)")

    s = sub.add_parser("queue", help="show the encode queue")
    s.add_argument("--retry", action="store_true", help="re-queue failed jobs")
    s.add_argument("--clear", action="store_true", help="remove finished jobs from the list")
    s.add_argument("--clear-failed", action="store_true",
                   help="remove failed jobs from the list (their raw files are kept)")
    s.add_argument("--run", action="store_true", help="encode everything pending now")
    s.add_argument("--shutdown", action="store_true", help="shut the PC down when done (60-second warning; cancel with shutdown /a) (with --run)")

    s = sub.add_parser("series", help="TV series season sessions (episode numbering across discs)")
    ssub = s.add_subparsers(dest="series_cmd", required=True)
    st = ssub.add_parser("start", help="start or resume a season session")
    st.add_argument("show", help='show name, e.g. "Matador"')
    st.add_argument("--season", type=int, required=True)
    st.add_argument("--episode", type=int, help="episode number the next disc starts at (default: continue)")
    st.add_argument("--year", type=int, help="first-air year (helps the TMDB lookup)")
    ssub.add_parser("status", help="show the active session")
    ssub.add_parser("end", help="end the active session")
    rn = ssub.add_parser("rename", help="change the show name (and/or season) of the active session")
    rn.add_argument("show", help="new show name")
    rn.add_argument("--season", type=int, help="new season number (default: keep)")
    ssub.add_parser("review", help="name the episodes of discs ripped unattended")

    s = sub.add_parser("gui", help="start the desktop GUI")
    s.add_argument("--classic", action="store_true", help=argparse.SUPPRESS)   # gone in v0.10: ignored

    s = sub.add_parser("init", help="create a config.toml from the example")
    s.add_argument("--here", action="store_true", help="write to the current folder instead of the user config folder")
    return p


# --------------------------------------------------------------------------- terminal UI

class TerminalUI(UI):
    def __init__(self):
        self.bar: ProgressBar | None = None

    def ask_titles(self, candidates, why):
        from discrip import cliui
        self.finish()
        return cliui.ask_titles(candidates, why)

    def confirm(self, question, default=True):
        from discrip import cliui
        self.finish()
        return cliui.confirm(question, default)

    def ask_text(self, question, default=""):
        from discrip import cliui
        self.finish()
        return cliui.ask_text(question, default)

    def ask_film(self, label, duration, why, guesses):
        from discrip import cliui
        self.finish()
        return cliui.ask_film(label, duration, why, guesses)

    def ask_editions(self, display, titles, suggested):
        from discrip import cliui
        self.finish()
        return cliui.ask_editions(display, titles, suggested)

    def review_episodes(self, plans, show, naming, first_episode, session):
        from discrip import cliui
        self.finish()
        return cliui.review_episodes(plans, show, naming, first_episode, session)

    def ask_tracks(self, title, groups):
        from discrip import cliui
        self.finish()
        return cliui.ask_tracks(title, groups)

    def ask_languages(self, question, offered, suggested):
        return cliui.ask_languages(question, offered, suggested)

    def ask_subtitle_language(self, lang, path, candidates):
        from discrip import cliui
        self.finish()
        return cliui.ask_subtitle_language(lang, path, candidates)

    def rip_started(self, label, index, total):
        self.finish()
        self.bar = ProgressBar(f"Ripping {index}/{total}" if total > 1 else "Ripping")
        self._eta = None

    def rip_eta(self, seconds):
        self._eta = seconds

    def rip_progress(self, fraction, status):
        from discrip.makemkv import is_pause_status
        if self.bar:
            paused = is_pause_status(status)
            self.bar.update(fraction, status if paused or status.startswith("Cutting") else status[:30], eta=getattr(self, "_eta", None),
                            pulse=paused)

    def rip_step(self, status):
        if self.bar:
            self.bar.update(1.0, status, pulse=True)

    def finish(self):
        if self.bar:
            self.bar.done()
            self.bar = None


class QuietUI(UI):
    """watch mode: nobody to ask; progress as occasional log lines."""

    def __init__(self):
        self._last = -1

    def rip_started(self, label, index, total):
        self._last = -1
        log.info("Ripping %s (%d/%d)", label, index, total)

    def rip_progress(self, fraction, status):
        step = int(fraction * 10)
        if step > self._last:
            self._last = step
            if 0 < step < 10:
                log.info("  rip %d%%", step * 10)


class BarEncodeProgress:
    def __init__(self):
        self.bars: dict[str, ProgressBar] = {}

    def __call__(self, job, fraction, status, eta):
        bar = self.bars.get(job.id)
        if bar is None:
            bar = self.bars[job.id] = ProgressBar(f"Encoding {job.label[:28]}")
        bar.update(fraction, status, eta)
        if fraction >= 1.0:
            bar.done()


class LogEncodeProgress:
    def __init__(self):
        self.last: dict[str, int] = {}

    def __call__(self, job, fraction, status, eta):
        step = int(fraction * 10)
        if step > self.last.get(job.id, 0):
            self.last[job.id] = step
            if step < 10:
                log.info("Encoding %s: %d%% (ETA %s)", job.label, step * 10, fmt_duration(eta))


# --------------------------------------------------------------------------- helpers

def _queue(cfg):
    from discrip.jobqueue import EncodeQueue
    q = EncodeQueue(cfg.state_dir / "queue.json")
    q.recover()
    return q


def _check_preset(cfg):
    """Fail before ripping if the preset can't be used (also prints its language warnings)."""
    from discrip import handbrake
    handbrake.prepare(cfg.handbrake.preset_file, cfg.handbrake.preset_name, cfg.languages,
                      cfg.handbrake.output_ext, cfg.handbrake.force_language_override)
    if cfg.handbrake.series_preset_file:
        handbrake.load_preset(cfg.handbrake.series_preset_file, cfg.handbrake.series_preset_name)
    if cfg.handbrake.dvd_preset_file:
        handbrake.prepare(cfg.handbrake.dvd_preset_file, cfg.handbrake.dvd_preset_name, cfg.languages,
                          cfg.handbrake.output_ext, cfg.handbrake.force_language_override)


def _then_shutdown(args, rc: int) -> int:
    """--shutdown: everything is done (finished or failed), so the PC may go off."""
    if getattr(args, "shutdown", False):
        from discrip import power
        power.schedule_shutdown()
    return rc


def _run_queue_foreground(cfg, tools, queue) -> int:
    """Encode everything pending; Ctrl+C stops cleanly and leaves the job queued."""
    from discrip.jobqueue import DONE, FAILED, EncodeWorker
    if not queue.next_pending():
        return 0
    tools.require("handbrake")
    worker = EncodeWorker(queue, cfg, tools, on_progress=BarEncodeProgress(), exit_when_idle=True)
    worker.start()
    try:
        while worker.is_alive():
            worker.join(0.5)
    except KeyboardInterrupt:
        log.warning("Stopping encode (it will resume next time) ...")
        worker.stop()
        proc.kill_all()
        worker.join(30)
        raise
    c = queue.counts()
    log.info("Queue: %d done, %d failed, %d pending", c.get(DONE, 0), c.get(FAILED, 0), c.get("pending", 0))
    return 1 if c.get(FAILED) else 0


# --------------------------------------------------------------------------- commands

def cmd_init(args) -> int:
    target_dir = Path.cwd() if args.here else user_config_dir()
    target = target_dir / CONFIG_NAME
    if target.exists():
        log.error("%s already exists; not overwriting.", target)
        return 1
    candidates = [program_dir() / "config.example.toml"]
    if getattr(sys, "_MEIPASS", None):  # bundled inside a PyInstaller build
        candidates.append(Path(sys._MEIPASS) / "config.example.toml")
    example = next((c for c in candidates if c.is_file()), candidates[0])
    if not example.is_file():
        log.error("config.example.toml not found next to the program (%s).", program_dir())
        return 1
    target_dir.mkdir(parents=True, exist_ok=True)
    text = example.read_text(encoding="utf-8")
    if sys.platform != "win32":
        # The example uses Windows drives; give Linux/macOS users folders that work as-is.
        from discrip.tomledit import update_toml
        text = update_toml(text, {"paths": {"rip_dir": "~/Videos/DiscRip/rips", "output_dir": "~/Videos/Movies",
                                            "series_dir": "~/Videos/TV"}})
    target.write_text(text, encoding="utf-8")
    log.info("Wrote %s — set your HandBrake preset (and folders, if you want others).", target)
    return 0


def cmd_check(cfg, args) -> int:
    ok = True
    log.info("Config: %s", cfg.source)
    log.info("  rip_dir    = %s", cfg.paths.rip_dir)
    log.info("  output_dir = %s", cfg.paths.output_dir)
    log.info("  series_dir = %s", cfg.paths.series_dir)
    tools = detect_tools(cfg)
    for name, required in (("makemkvcon", True), ("handbrake", True), ("mkvmerge", False), ("ffprobe", False)):
        tool = getattr(tools, name)
        label = "HandBrakeCLI" if name == "handbrake" else name
        if tool:
            log.info("  %-12s %s", label, tool)
        elif required:
            ok = False
            log.error("  %-12s NOT FOUND", label)
        else:
            log.info("  %-12s not found (optional)", label)
    if not (tools.mkvmerge or tools.ffprobe):
        log.warning("Neither mkvmerge nor ffprobe found: ripped tracks can't be verified.")
    try:
        tools.require("makemkvcon", "handbrake")
    except ToolNotFound as exc:
        log.error("%s", exc)
    try:
        _check_preset(cfg)
        log.info("  Blu-ray preset %r in %s", cfg.handbrake.preset_name, cfg.handbrake.preset_file)
        if cfg.handbrake.dvd_preset_file:
            log.info("  DVD preset     %r in %s", cfg.handbrake.dvd_preset_name, cfg.handbrake.dvd_preset_file)
        else:
            log.info("  DVD preset     (same as Blu-ray)")
    except HandBrakeError as exc:
        ok = False
        log.error("%s", exc)
    return 0 if ok else 1


def cmd_scan(cfg, args) -> int:
    from discrip import cliui, identify, makemkv, series
    tools = detect_tools(cfg)
    tools.require("makemkvcon")
    source = args.drive or cfg.makemkv.drive
    with makemkv.language_rule(cfg, tools.makemkvcon) as extra:
        sc = identify.scan(cfg, tools.makemkvcon, source, extra)
    session = series.SessionStore(cfg.state_dir).active()
    guess = series.detect_mode(sc.info, sc.db, cfg.series, args.mode, session is not None)
    log.info("Looks like a %s (%s)%s", guess.mode, guess.reason, " — would ask to confirm" if guess.confirm else "")
    if guess.mode == "series":
        s = session or series.Session(sc.db.media_title if sc.db else "Show", sc.db.season if sc.db else 1,
                                      year=sc.db.year if sc.db else None)
        from discrip.pipeline import episode_parts
        first = identify.first_episode_from_db(cfg, sc) or s.next_episode
        plans, source_name = series.plan_episodes(sc.info, cfg.series, s.season, first, sc.db,
                                                  parts=episode_parts(cfg, sc))
        series.fill_titles(s, cfg)                       # a scan's own session isn't saved
        series.apply_known_titles(plans, s)
        from discrip.pipeline import note_film_names
        note_film_names(cfg, s.show, plans, s.tmdb_id)           # the same notes as in the episode review
        print(cliui.episode_table(plans, s.show, cfg.series.naming), flush=True)
        log.info("Episode numbers from: %s", source_name)
        return 0
    pick = identify.choose(cfg, sc, override=args.title, ask=None)
    print(flush=True)
    print(cliui.candidate_table(pick.candidates), flush=True)
    print(flush=True)
    for t in pick.titles:
        makemkv.log_track_plan(t, cfg)
    name, year = pick.name, pick.year
    if not name and not sc.db:
        from discrip.pipeline import backup_name
        found = backup_name(cfg, sc, pick)
        if found:
            name, year = f"{found.name} [{found.source}]", found.year
    log.info("Would rip: %s  [decided by: %s]  name: %s%s", ", ".join(f"{t.id} ({t.source_file})" for t in pick.titles),
             pick.source, name or "(from disc label)", f" ({year})" if year else "")
    if pick.flagged:
        log.warning("Undecided: %s — 'discrip rip' will ask you (or rip all of them in watch mode).", pick.flagged)
    return 0


def cmd_rip(cfg, args) -> int:
    from discrip import discplatform, pipeline
    if not _delayed_start(args, "The rip"):
        return 2
    tools = detect_tools(cfg)
    tools.require("makemkvcon")
    if not args.no_encode:
        tools.require("handbrake")
        _check_preset(cfg)
    queue = _queue(cfg)
    ui = TerminalUI()
    source = args.drive or cfg.makemkv.drive
    opts = pipeline.RipOptions(source=source, name=args.name or "", year=args.year, titles=args.title,
                               mode=args.mode, encode=not args.no_encode, episodes=args.episodes)
    try:
        result = pipeline.rip_disc(cfg, tools, queue, opts, ui)
    finally:
        ui.finish()
    if result.ripped and cfg.behavior.eject_when_done and not args.no_eject and not source.startswith(("iso:", "file:")):
        discplatform.eject(discplatform._drive_for(tools.makemkvcon, source), source)
    if result.ripped:
        from discrip import sounds
        sounds.disc_done(cfg)                    # time for the next disc; encoding follows
    if args.no_encode:
        for p in result.ripped:
            log.info("Ripped: %s", p)
        return _then_shutdown(args, 0)
    return _then_shutdown(args, _run_queue_foreground(cfg, tools, queue))


def _delayed_start(args, what: str) -> bool:
    """--at / --in: wait for the start time. False when the time can't be read (logged)."""
    from datetime import datetime, timedelta
    from discrip.delay import DelayError, at_time, wait_hours
    if not (getattr(args, "at", None) or getattr(args, "wait", None)):
        return True
    try:
        target = at_time(args.at) if args.at else datetime.now() + timedelta(hours=wait_hours(args.wait))
    except DelayError as exc:
        log.error("%s", exc)
        return False
    _wait_until(target, what)
    return True


def _wait_until(target, what: str = "Watch") -> None:
    """Sleep until `target` (Ctrl+C stops), with a line every 10 minutes."""
    from datetime import datetime
    from discrip.delay import left_text
    log.info("%s starts at %s (in %s). Ctrl+C to cancel.", what, target.strftime("%H:%M"), left_text(target))
    last_note = time.monotonic()
    while datetime.now() < target:
        time.sleep(min(5.0, max(0.1, (target - datetime.now()).total_seconds())))
        if time.monotonic() - last_note >= 600:
            log.info("%s starts in %s", what, left_text(target))
            last_note = time.monotonic()


def cmd_watch(cfg, args) -> int:
    from discrip.jobqueue import EncodeWorker
    from discrip.watcher import watch_loop
    if not _delayed_start(args, "Watch"):
        return 2
    tools = detect_tools(cfg)
    tools.require("makemkvcon", "handbrake")
    _check_preset(cfg)
    if args.drive and not re.fullmatch(r"(disc:\d+|dev:.+)", args.drive):
        log.error("watch needs a drive (disc:N or dev:...), not %s", args.drive)
        return 2
    source = args.drive or cfg.makemkv.drive
    queue = _queue(cfg)
    worker = EncodeWorker(queue, cfg, tools, on_progress=LogEncodeProgress())
    worker.start()
    stop = threading.Event()
    log.info("Watching %s. Ctrl+C to stop (running encodes resume next time).", source)
    try:
        watch_loop(cfg, tools, queue, source, stop, ui=QuietUI(), mode=args.mode)
    except KeyboardInterrupt:
        log.warning("Stopping ...")
        stop.set()
        worker.stop()
        proc.kill_all()
        worker.join(30)
        raise
    return 0


def _clean_file_title(stem: str) -> str:
    from discrip.naming import clean_label
    stem = re.sub(r"[_ ]t\d{2,3}$", "", stem)          # MakeMKV's _t00 suffix
    return clean_label(stem)


def cmd_encode(cfg, args) -> int:
    from discrip import handbrake, verify
    from discrip.addfiles import track_fields
    from discrip.jobqueue import Job
    from discrip.naming import movie_name, movie_path
    tools = detect_tools(cfg)
    tools.require("handbrake")
    _check_preset(cfg)
    path = Path(args.path).expanduser()
    files = [path] if path.is_file() else sorted(p for p in path.glob("*.mkv") if ".incomplete." not in p.name)
    if not files:
        log.error("No .mkv files in %s", path)
        return 1
    if args.name and len(files) > 1:
        log.error("--name only works with a single file (%d found)", len(files))
        return 2
    queue = _queue(cfg)
    for f in files:
        display = movie_name(cfg.behavior.naming, override=args.name or _clean_file_title(f.stem),
                             year_override=args.year)[0]
        probe = verify.probe(f, tools.mkvmerge, tools.ffprobe)
        ext = handbrake.output_ext_for(cfg.handbrake.output_ext, cfg.handbrake.preset_file, cfg.handbrake.preset_name)
        queue.add(Job(src=str(f), dst=str(movie_path(cfg.paths.output_dir, display, ext)),
                      preset_file=str(cfg.handbrake.preset_file), preset_name=cfg.handbrake.preset_name,
                      expected_duration=int(probe.duration) if probe and probe.duration else None,
                      delete_raw=args.delete, label=display, **track_fields(cfg, tools.mkvmerge, f, ext)))
    return _then_shutdown(args, _run_queue_foreground(cfg, tools, queue))


def cmd_queue(cfg, args) -> int:
    queue = _queue(cfg)
    if args.retry:
        log.info("Re-queued %d failed job(s).", queue.retry_failed())
    if args.clear:
        log.info("Removed %d finished job(s).", queue.clear_done())
    if args.clear_failed:
        log.info("Removed %d failed job(s).", queue.clear_failed())
    if not queue.jobs:
        log.info("The encode queue is empty.")
    for j in queue.jobs:
        extra = f"  ! {j.error}" if j.status == "failed" else (f"  ({j.flag})" if j.flag else "")
        if j.review:
            extra += "  (naming waits for 'discrip series review')"
        log.info("%-8s %-8s %s -> %s%s", j.id, j.status, j.label, j.dst, extra)
    if args.run:
        return _then_shutdown(args, _run_queue_foreground(cfg, detect_tools(cfg), queue))
    return 0


def cmd_series(cfg, args) -> int:
    from discrip.series import SessionStore, fill_titles
    store = SessionStore(cfg.state_dir)
    if args.series_cmd == "start":
        if args.season < 0 or (args.episode is not None and args.episode < 1):
            log.error("Season must be >= 0 and episode >= 1")
            return 2
        sess = store.start(args.show, args.season, args.episode, args.year)
        if fill_titles(sess, cfg):
            store.save(sess)
        log.info("Session: %s season %d — next disc starts at episode %d (%d disc(s) done).",
                 sess.show, sess.season, sess.next_episode, len(sess.discs))
        log.info("Insert a disc and run 'discrip rip' (or 'discrip watch').")
        return 0
    if args.series_cmd == "status":
        sess = store.active()
        if not sess:
            log.info('No active series session. Start one with: discrip series start "Show" --season 1')
            others = store.all()
            if others:
                log.info("Earlier sessions: %s", ", ".join(f"{o.show} S{o.season:02d}" for o in others))
            return 0
        log.info("%s season %d: next episode %d", sess.show, sess.season, sess.next_episode)
        for key, d in sess.discs.items():
            eps = ", ".join(f"E{e:02d}" for e in d.get("episodes", [])) or "no episodes"
            log.info("  %s  %-24s %s", d.get("when", ""), d.get("label", key)[:24], eps)
        if sess.pending_review:
            log.warning("%d disc(s) waiting for review: run 'discrip series review'", len(sess.pending_review))
        return 0
    if args.series_cmd == "end":
        sess = store.end()
        log.info("Ended session %s.", f"{sess.show} season {sess.season}" if sess else "(none was active)")
        return 0
    if args.series_cmd == "review":
        return _series_review(cfg, store)
    if args.series_cmd == "rename":
        from discrip import pipeline
        sess = store.active()
        if not sess:
            log.error("No active series session to rename.")
            return 1
        try:
            msgs = pipeline.rename_session(cfg, _queue(cfg), store, sess, args.show,
                                           sess.season if args.season is None else args.season)
        except ValueError as exc:
            log.error("%s", exc)
            return 1
        for m in msgs or ["Nothing to change."]:
            log.info("%s", m)
        return 0
    return 2


def _series_review(cfg, store) -> int:
    from discrip import cliui, pipeline, series
    from discrip.robot import AP_DURATION, AP_SOURCE_FILE, Title
    sess = store.active()
    if not sess or not sess.pending_review:
        log.info("Nothing waiting for review.")
        return 0
    queue = _queue(cfg)
    for entry in list(sess.pending_review):
        plans = []
        for e in entry["plans"]:
            d = int(e["duration"])
            t = Title(e["title_id"], {AP_DURATION: f"{d // 3600}:{d % 3600 // 60:02d}:{d % 60:02d}",
                                      AP_SOURCE_FILE: e["source_file"]})
            plans.append(series.EpisodePlan(t, True, e["season"], e["episode"], e.get("episode_title", ""),
                                            e.get("kind", "episode"), "unattended rip",
                                            whole_show=bool(e.get("whole_show"))))
        log.info("Disc '%s'", entry.get("label", entry["disc_key"]))
        first = series.first_number(plans, sess.next_episode)
        ok = cliui.review_episodes(plans, sess.show, cfg.series.naming, first, sess)
        if ok is None:
            log.error("Review needs an interactive terminal.")
            return 2
        if not ok:
            continue
        for m in pipeline.apply_review(cfg, queue, sess, entry, plans):
            log.info("  %s", m)
        store.save(sess)
    return 0


def cmd_gui(cfg, args) -> int:
    try:
        from discrip.gui.app import run
    except ImportError as exc:
        log.error("The GUI needs PySide6 (pip install PySide6): %s", exc)
        return 2
    return run(cfg)


def gui_argv(argv: list[str]) -> list[str]:
    """`discrip-gui -c my.toml` -> ['-c', 'my.toml', 'gui'] (an old shortcut's --classic is left out)."""
    return [*(a for a in argv if a != "--classic"), "gui"]


def cmd_translate(cfg, args) -> int:
    from discrip import subtranslate
    path = Path(args.path).expanduser()
    if not path.is_file():
        log.error("No such file: %s", path)
        return 1
    tools = detect_tools(cfg)
    try:
        found = subtranslate.translatable(tools.mkvmerge, path)
        if not found:
            log.error("%s has no English or Danish subtitle track", path.name)
            return 1
        if args.track is None:
            print(f"Subtitle tracks of {path.name} that can be translated:")
            for t in found:
                print(f"  {t.number}: {subtranslate.NAMES[t.lang]} -> {subtranslate.NAMES[t.target]}"
                      + (f" ({t.name})" if t.name else "") + ("" if t.is_text else " [pictures: read by Subtitle Edit]"))
            print("Translate one with --track N")
            return 0
        _, lines = subtranslate.translate_file(cfg, tools, path, args.track)
    except (subtranslate.TranslateError, OSError) as exc:
        log.error("%s", exc)
        return 1
    print(f"{path.name}: {lines} lines translated and added as a new subtitle track")
    return 0


def cmd_subs(cfg, args) -> int:
    from discrip import subcheck
    from discrip.naming import safe_name
    path = Path(args.path).expanduser()
    if not path.is_file():
        log.error("No such file: %s", path)
        return 1
    tools = detect_tools(cfg)
    if args.keep:
        try:
            keep = [int(x) for x in args.keep.replace(" ", "").split(",") if x]
            subcheck.keep_subtitles(tools.mkvmerge, path, keep)
        except (ValueError, subcheck.SubCheckError) as exc:
            log.error("%s", exc)
            return 1
        log.info("%s now has subtitle track(s) %s only.", path.name, args.keep)
        return 0
    try:
        reports = subcheck.check_file(tools.mkvmerge, path)
    except subcheck.SubCheckError as exc:
        log.error("%s", exc)
        return 1
    if not reports:
        log.info("%s has no subtitle tracks.", path.name)
        return 0
    for r in reports:
        log.info("  subtitle %d  %-4s %5d lines  %5.1f min on screen%s%s", r.number, r.language, r.lines,
                 r.on_screen / 60, f"  \"{r.name}\"" if r.name else "", "  forced" if r.forced else "")
    page = subcheck.write_page(path, reports, cfg.state_dir / "subcheck" / safe_name(path.stem))
    log.info("Sample pictures, side by side: %s", page)
    return 0


def cmd_retitle(cfg, args) -> int:
    from discrip import imdb, retitle
    from discrip.jobqueue import EncodeQueue
    if args.undo:
        log.info("Put back %d name(s) from %s", retitle.undo(Path(args.undo)), args.undo)
        return 0
    if cfg.series.episode_titles.startswith("imdb") and cfg.imdb.enabled and not imdb.has_episodes(cfg.cache_dir):
        log.warning("IMDb's episode titles aren't downloaded yet (they come in the background after a rip "
                    "or a scan); the titles already in the file names are kept for now.")
    renames = retitle.plan(cfg, show_filter=args.show)
    if not renames:
        log.info("Every episode in %s already has its name.", cfg.paths.series_dir)
        return 0
    width = max(len(r.old.name) for r in renames)
    for r in renames:
        print(f"{r.old.name.ljust(width)}  ->  {r.new.name}   [{r.source}]", flush=True)
    if not args.apply:
        log.info("%d episode(s) would be renamed. Run 'discrip retitle --apply' to do it.", len(renames))
        return 0
    n, undo = retitle.apply(cfg, renames, EncodeQueue(cfg.state_dir / "queue.json"))
    log.info("Renamed %d episode(s). To put the old names back: discrip retitle --undo \"%s\"", n, undo)
    return 0


def cmd_names(cfg, args) -> int:
    from discrip import tracknames
    path = Path(args.path).expanduser()
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*.mkv") if ".incomplete." not in p.name)
    if not files:
        log.error("No .mkv files in %s", path)
        return 1
    tools = detect_tools(cfg)
    if tools.mkvmerge is None:
        log.error("Naming tracks needs MKVToolNix (mkvmerge + mkvpropedit).")
        return 1
    failed = 0
    for f in files:
        names = tracknames.name_audio_tracks(tools.mkvmerge, f, danish=cfg.behavior.danish_track_names)
        if names is None:
            failed += 1
        else:
            log.info("%s: %s", f.name, "; ".join(names) or "no audio")
    return 1 if failed else 0


COMMANDS = {"check": cmd_check, "scan": cmd_scan, "rip": cmd_rip, "watch": cmd_watch, "encode": cmd_encode,
            "queue": cmd_queue, "series": cmd_series, "gui": cmd_gui, "subs": cmd_subs, "translate": cmd_translate, "names": cmd_names,
            "retitle": cmd_retitle}


# --------------------------------------------------------------------------- main

def _install_signal_handlers() -> None:
    """SIGTERM (and Ctrl+Break on Windows) unwind like Ctrl+C, so settings are restored."""
    def handler(signum, frame):
        raise KeyboardInterrupt
    for name in ("SIGTERM", "SIGBREAK", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass


def _move_in() -> None:
    """A file from your other PC waits to be read ("Read everything from another PC…")."""
    from discrip import moving
    from discrip.config import find_config
    if not (user_config_dir() / moving.WAITING).is_file():
        return
    setup_logging(user_config_dir(), False)
    try:
        path = find_config()
    except ConfigError:
        path = None
    moving.read_waiting(user_config_dir(), path)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        print("\nGetting started:\n"
              "  discrip init     create config.toml (then edit paths + your HandBrake preset)\n"
              "  discrip check    see which programs were found and whether the preset is OK\n"
              "  discrip scan     insert a disc and see what would be ripped\n"
              "  discrip rip      rip, encode and file one disc\n"
              "  discrip gui      the desktop app\n\n"
              "Run 'discrip <command> -h' for a command's options.")
        return 0
    if args.command == "init":
        setup_logging(user_config_dir(), args.verbose)
        return cmd_init(args)

    if args.command == "gui" and not args.config:
        _move_in()
    try:
        cfg, warnings = load_config(args.config)
    except ConfigError as exc:
        setup_logging(user_config_dir(), args.verbose)
        if args.command == "gui" and not args.config and str(exc).startswith("No config.toml"):
            # First start of the GUI: create a config from the example; Settings edits it.
            if cmd_init(argparse.Namespace(here=False)) != 0:
                return 2
            return main(argv)
        log.error("%s", exc)
        return 2
    log_file = setup_logging(cfg.state_dir, args.verbose)
    log.debug("discrip %s, log file %s", __version__, log_file)
    for w in warnings:
        log.warning("config: %s", w)

    _install_signal_handlers()
    try:
        return COMMANDS[args.command](cfg, args)
    except (ToolNotFound, ConfigError) as exc:
        log.error("%s", exc)
        return 2
    except USER_ERRORS as exc:
        log.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        log.warning("Interrupted.")
        return 130
    finally:
        proc.kill_all()


if __name__ == "__main__":
    sys.exit(main())
