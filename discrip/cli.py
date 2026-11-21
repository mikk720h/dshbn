"""Command-line interface."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from discrip import __version__
from discrip.config import (CONFIG_NAME, ConfigError, load_config, program_dir,
                            user_config_dir)
from discrip.logsetup import log, setup_logging
from discrip.makemkv import MakeMKVError
from discrip.proc import ProcessError
from discrip.titlepick import TitlePickError
from discrip.tools import ToolNotFound, detect_tools
from discrip.verify import VerifyError


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="discrip", description="Rip discs with MakeMKV and compress them with HandBrake.")
    p.add_argument("--version", action="version", version=f"discrip {__version__}")
    p.add_argument("-c", "--config", help="path to config.toml")
    p.add_argument("-v", "--verbose", action="store_true", help="show debug output")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("check", help="validate config and show which tools were found")

    s = sub.add_parser("scan", help="scan the disc and show which title(s) would be ripped (dry run)")
    s.add_argument("--drive", help="MakeMKV source, e.g. disc:1 or file:/path/to/folder (default from config)")
    s.add_argument("--title", type=int, action="append", help="force a title id (repeatable)")

    s = sub.add_parser("series", help="TV series season sessions (episode numbering across discs)")
    ssub = s.add_subparsers(dest="series_cmd", required=True)
    st = ssub.add_parser("start", help="start or resume a season session")
    st.add_argument("show", help='show name, e.g. "The Office"')
    st.add_argument("--season", type=int, required=True)
    st.add_argument("--episode", type=int, help="episode number the next disc starts at (default: continue)")
    st.add_argument("--year", type=int, help="first-air year (helps the TMDB lookup)")
    ssub.add_parser("status", help="show the active session")
    ssub.add_parser("end", help="end the active session")

    s = sub.add_parser("init", help="create a config.toml from the example")
    s.add_argument("--here", action="store_true", help="write to the current folder instead of the user config folder")
    return p


def cmd_init(args) -> int:
    target_dir = Path.cwd() if args.here else user_config_dir()
    target = target_dir / CONFIG_NAME
    if target.exists():
        log.error("%s already exists; not overwriting.", target)
        return 1
    example = program_dir() / "config.example.toml"
    if not example.is_file():
        log.error("config.example.toml not found next to the program (%s).", program_dir())
        return 1
    target_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(example, target)
    log.info("Wrote %s — edit rip_dir, output_dir and the [handbrake] preset settings.", target)
    return 0


def cmd_check(cfg, args) -> int:
    ok = True
    log.info("Config: %s", cfg.source)
    log.info("  rip_dir    = %s", cfg.paths.rip_dir)
    log.info("  output_dir = %s", cfg.paths.output_dir)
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
    return 0 if ok else 1


def cmd_scan(cfg, args) -> int:
    from discrip import cliui, identify, makemkv
    tools = detect_tools(cfg)
    tools.require("makemkvcon")
    source = args.drive or cfg.makemkv.drive
    with makemkv.language_rule(cfg, tools.makemkvcon) as extra:
        sc = identify.scan(cfg, tools.makemkvcon, source, extra)
    pick = identify.choose(cfg, sc, override=args.title, ask=None)
    print(flush=True)
    print(cliui.candidate_table(pick.candidates), flush=True)
    print(flush=True)
    for t in pick.titles:
        makemkv.log_track_plan(t, cfg)
    name = pick.name or "(from disc label)"
    log.info("Would rip: %s  [decided by: %s]  name: %s%s", ", ".join(f"{t.id} ({t.source_file})" for t in pick.titles),
             pick.source, name, f" ({pick.year})" if pick.year else "")
    if pick.flagged:
        log.warning("Undecided: %s — 'discrip rip' will ask you (or rip all of them in watch mode).", pick.flagged)
    return 0


def cmd_series(cfg, args) -> int:
    from discrip.series import SessionStore, tmdb_fill_titles
    store = SessionStore(cfg.state_dir)
    if args.series_cmd == "start":
        if args.season < 0 or (args.episode is not None and args.episode < 1):
            log.error("Season must be >= 0 and episode >= 1")
            return 2
        sess = store.start(args.show, args.season, args.episode, args.year)
        if cfg.tmdb.api_key:
            tmdb_fill_titles(sess, cfg.tmdb.api_key)
            store.save(sess)
        log.info("Session: %s season %d — next disc starts at episode %d (%d disc(s) done).",
                 sess.show, sess.season, sess.next_episode, len(sess.discs))
        log.info("Insert disc 1 and run 'discrip rip' (or 'discrip watch').")
        return 0
    if args.series_cmd == "status":
        sess = store.active()
        if not sess:
            log.info("No active series session. Start one with: discrip series start \"Show\" --season 1")
            others = store.all()
            if others:
                log.info("Earlier sessions: %s", ", ".join(f"{o.show} S{o.season:02d}" for o in others))
            return 0
        log.info("%s season %d: next episode %d", sess.show, sess.season, sess.next_episode)
        for key, d in sess.discs.items():
            eps = ", ".join(f"E{e:02d}" for e in d["episodes"]) or "no episodes"
            log.info("  %s  %-24s %s", d.get("when", ""), d.get("label", key)[:24], eps)
        if sess.pending_review:
            log.warning("%d disc(s) waiting for review: run 'discrip series review'", len(sess.pending_review))
        return 0
    if args.series_cmd == "end":
        sess = store.end()
        log.info("Ended session %s." % (f"{sess.show} season {sess.season}" if sess else "(none was active)"))
        return 0
    return 2


COMMANDS = {"check": cmd_check, "scan": cmd_scan, "series": cmd_series}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "init":
        setup_logging(user_config_dir(), args.verbose)
        return cmd_init(args)

    try:
        cfg, warnings = load_config(args.config)
    except ConfigError as exc:
        setup_logging(user_config_dir(), args.verbose)
        log.error("%s", exc)
        return 2
    log_file = setup_logging(cfg.state_dir, args.verbose)
    log.debug("discrip %s, log file %s", __version__, log_file)
    for w in warnings:
        log.warning("config: %s", w)

    try:
        return COMMANDS[args.command](cfg, args)
    except (ToolNotFound, ConfigError) as exc:
        log.error("%s", exc)
        return 2
    except (MakeMKVError, VerifyError, TitlePickError, ProcessError) as exc:
        log.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        log.warning("Interrupted.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
