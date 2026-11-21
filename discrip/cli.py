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
from discrip.tools import ToolNotFound, detect_tools


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="discrip", description="Rip discs with MakeMKV and compress them with HandBrake.")
    p.add_argument("--version", action="version", version=f"discrip {__version__}")
    p.add_argument("-c", "--config", help="path to config.toml")
    p.add_argument("-v", "--verbose", action="store_true", help="show debug output")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("check", help="validate config and show which tools were found")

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


COMMANDS = {"check": cmd_check}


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
    except KeyboardInterrupt:
        log.warning("Interrupted.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
