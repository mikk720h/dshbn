"""Driving makemkvcon: listing drives, reading disc info, ripping a title."""

from __future__ import annotations

import contextlib
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from discrip import proc
from discrip.config import Config
from discrip.logsetup import log
from discrip.naming import long_path
from discrip.mkvsettings import (KEY_LANGUAGE, KEY_SELECTION, SettingsOverride, find_default_profile,
                                 make_profile, profile_supported, settings_backend)
from discrip.progress import ProgressBar, fmt_duration
from discrip.robot import DiscInfo, Drive, ProgressState, Title, message_text, parse_info
from discrip.selection import (build_selection, check_makemkv_messages, predict_tracks,
                               validate_selection)
from discrip.tools import Tool

# Messages worth showing the user even without -v (license/expiry, read errors ...)
_IMPORTANT_MSG_WORDS = ("too old", "expired", "registration", "error", "failed", "invalid", "hash check",
                        "corrupt", "unable", "evaluation")


class MakeMKVError(Exception):
    pass


def list_drives(tool: Tool) -> list[Drive]:
    res = proc.capture(tool.cmd("-r", "--cache=1", "info", "disc:9999"), timeout=120)
    return [d for d in parse_info(res.stdout.splitlines()).drives if d.present]


def disc_info(tool: Tool, source: str, min_length: int, extra: list[str] | None = None,
              on_progress: ProgressCallback | None = None) -> DiscInfo:
    """Scan the disc (`makemkvcon -r info <source>`); progress (fraction, step) to on_progress."""
    lines: list[str] = []
    state = ProgressState()
    started = time.monotonic()

    def on_line(line: str) -> None:
        if state.feed(line):
            if on_progress:
                on_progress(state.total, f"Scanning: {state.current_task}")
            return
        lines.append(line)
    cmd = tool.cmd("-r", "--progress=-same", *(extra or []), f"--minlength={min_length}", "info", source)
    proc.stream(cmd, on_line, check=False)
    log.info("Disc scanned in %s", fmt_duration(time.monotonic() - started))
    info = parse_info(lines)
    for m in info.messages:
        _log_message(m.text)
    rejected = check_makemkv_messages([m.text for m in info.messages])
    if rejected:
        raise MakeMKVError("MakeMKV rejected the track selection rule:\n    " + "\n    ".join(rejected)
                           + "\nSet [makemkv] selection_rule in config.toml to a rule your MakeMKV version accepts.")
    if not info.titles:
        hint = next((m.text for m in reversed(info.messages) if _important(m.text)), "")
        raise MakeMKVError(f"No titles found on {source} (min length {min_length}s). {hint}".strip())
    return info


def _important(text: str) -> bool:
    t = text.lower()
    return any(w in t for w in _IMPORTANT_MSG_WORDS)


def _log_message(text: str) -> None:
    if _important(text):
        log.warning("MakeMKV: %s", text)
    else:
        log.debug("MakeMKV: %s", text)


def log_track_plan(title: Title, cfg: Config) -> None:
    log.info("Title %d: %s, %s, %d chapters", title.id, fmt_duration(title.duration), title.size_human, title.chapters)
    for d in predict_tracks(title, cfg.languages):
        log.info("  %s #%d %-45s %s", "keep" if d.keep else "drop", d.stream.index, d.stream.describe(), d.reason)
    kept_audio = [d for d in predict_tracks(title, cfg.languages) if d.keep and d.stream.type == "audio"]
    if not kept_audio:
        log.warning("No audio track on title %d matches %s — the rip will have no audio!",
                    title.id, ", ".join(cfg.languages.audio))


ProgressCallback = Callable[[float, str], None]  # (fraction 0..1, status text)


READ_ERROR_WORDS = ("occurred while reading", "medium error", "uncorrectable", "hash check failed", "read error")
MANY_READ_ERRORS = 3


def is_read_error(text: str) -> bool:
    t = text.lower()
    return any(w in t for w in READ_ERROR_WORDS)


def rip_title(tool: Tool, source: str, title: Title, out_dir: Path, min_length: int,
              extra: list[str] | None = None, on_progress: ProgressCallback | None = None,
              stats: dict | None = None) -> Path:
    """`makemkvcon -r --progress=-same mkv <source> <id> <dir>`; returns the new .mkv.

    Progress goes to `on_progress` (UI-independent); without one a terminal bar is drawn.
    """
    out_dir = long_path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    before = {p.name for p in out_dir.glob("*.mkv")}
    bar = None if on_progress else ProgressBar(f"Ripping title {title.id}")
    state = ProgressState()
    errors: list[str] = []

    def on_line(line: str) -> None:
        if state.feed(line):
            if on_progress:
                on_progress(state.total, state.current_task)
            else:
                bar.update(state.total, state.current_task[:30])
            return
        m = message_text(line)
        if m:
            if bar:
                bar.clear()
            _log_message(m.text)
            if _important(m.text):
                errors.append(m.text)
            if is_read_error(m.text) and stats is not None:
                stats["read_errors"] = stats.get("read_errors", 0) + 1

    cmd = tool.cmd("-r", "--progress=-same", *(extra or []), f"--minlength={min_length}",
                   "mkv", source, str(title.id), str(out_dir))
    log.info("Ripping title %d to %s", title.id, out_dir)
    try:
        rc = proc.stream(cmd, on_line, check=False)
    finally:
        if bar:
            bar.done()
    new = sorted((p for p in out_dir.glob("*.mkv") if p.name not in before), key=lambda p: p.stat().st_mtime)
    if not new and title.output_file and (out_dir / title.output_file).is_file():
        new = [out_dir / title.output_file]
    if rc != 0 or not new or new[-1].stat().st_size == 0:
        detail = "\n    ".join(errors[-5:])
        raise MakeMKVError(f"Rip of title {title.id} failed (exit code {rc})" + (f":\n    {detail}" if detail else ""))
    log.info("Ripped %s (%.1f GB)", new[-1].name, new[-1].stat().st_size / 1e9)
    return new[-1]


# --------------------------------------------------------------------------- language rule

def selection_rule(cfg: Config) -> str:
    rule = cfg.makemkv.selection_rule or build_selection(cfg.languages)
    problems = validate_selection(rule)
    if problems:
        raise MakeMKVError("Invalid MakeMKV selection rule " + repr(rule) + ":\n    " + "\n    ".join(problems))
    return rule


@contextlib.contextmanager
def language_rule(cfg: Config, tool: Tool):
    """Apply the selection rule for the duration of the block. Yields extra makemkvcon args."""
    rule = selection_rule(cfg)
    log.info("MakeMKV track rule: %s", rule)
    method = cfg.makemkv.selection_method

    if method in ("profile", "auto"):
        with tempfile.TemporaryDirectory(prefix="discrip-") as tmp:
            args = _try_profile(tool, rule, Path(tmp), required=(method == "profile"))
            if args:
                yield args
                return
        # auto: fall through to settings
    backend = settings_backend(cfg.makemkv.settings_file)
    values = {KEY_SELECTION: rule}
    if cfg.languages.preferred:
        values[KEY_LANGUAGE] = cfg.languages.preferred
    log.debug("Writing selection rule to %s", backend.location)
    with SettingsOverride(backend, values, cfg.state_dir, restore=cfg.makemkv.restore_makemkv_settings):
        yield []


def _try_profile(tool: Tool, rule: str, tmp: Path, required: bool) -> list[str] | None:
    default_xml = find_default_profile(tool)
    if default_xml is None:
        if required:
            raise MakeMKVError("selection_method = 'profile' but MakeMKV's default.mmcp.xml was not found")
        log.debug("default.mmcp.xml not found; using the settings method")
        return None
    path = tmp / "discrip.mmcp.xml"
    path.write_text(make_profile(default_xml, rule), encoding="utf-8")
    if not profile_supported(tool, path):
        if required:
            raise MakeMKVError("This makemkvcon does not support --profile; use selection_method = 'settings'")
        log.debug("makemkvcon has no --profile; using the settings method")
        return None
    log.debug("Using MakeMKV profile %s", path)
    return [f"--profile={path}"]
