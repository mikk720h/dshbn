"""Driving makemkvcon: listing drives, reading disc info, ripping a title."""

from __future__ import annotations

import contextlib
import re
import shutil
import tempfile
import threading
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


class NoTitlesError(MakeMKVError):
    """MakeMKV went through the disc and found nothing to rip."""


def list_drives(tool: Tool) -> list[Drive]:
    res = proc.capture(tool.cmd("-r", "--cache=1", "info", "disc:9999"), timeout=120)
    return [d for d in parse_info(res.stdout.splitlines()).drives if d.present]


def disc_info(tool: Tool, source: str, min_length: int, extra: list[str] | None = None,
              on_progress: ProgressCallback | None = None) -> DiscInfo:
    """Scan the disc (`makemkvcon -r info <source>`); progress (fraction, step) to on_progress."""
    lines: list[str] = []
    state = ProgressState()
    started = time.monotonic()
    steps: list[list] = []            # [MakeMKV's step, when it began] - which part of a slow scan is slow
    said: list[float] = []            # when each MSG line came, so the log can say it

    def on_line(line: str) -> None:
        now = time.monotonic() - started
        if state.feed(line):
            step = state.current_task or state.current_title
            if step and (not steps or steps[-1][0] != step):
                steps.append([step, now])
            if on_progress:
                on_progress(state.total, f"Scanning: {state.current_task}")
            return
        if line.startswith("MSG:"):
            said.append(now)
        lines.append(line)
    cmd = tool.cmd("-r", "--progress=-same", *(extra or []), f"--minlength={min_length}", "info", source)
    proc.stream(cmd, on_line, check=False)
    took = time.monotonic() - started
    log.info("Disc scanned in %s%s", fmt_duration(took), scan_steps(steps, took))
    info = parse_info(lines)
    for i, m in enumerate(info.messages):
        _log_message(m.text, said[i] if i < len(said) else None)
    rejected = check_makemkv_messages([m.text for m in info.messages])
    if rejected:
        raise MakeMKVError("MakeMKV rejected the track selection rule:\n    " + "\n    ".join(rejected)
                           + "\nSet [makemkv] selection_rule in config.toml to a rule your MakeMKV version accepts.")
    if not info.titles:
        hint = next((m.text for m in reversed(info.messages) if _important(m.text)), "")
        raise NoTitlesError(f"No titles found on {source} (min length {min_length}s). {hint}".strip())
    return info


def backup_disc(tool: Tool, source: str, dest: Path, on_progress: ProgressCallback | None = None) -> Path | None:
    """A decrypted copy of a DVD (`makemkvcon backup --decrypt`) in `dest`; returns its VIDEO_TS
    folder, or the disc image MakeMKV wrote instead (as name.iso), None when it made neither."""
    state = ProgressState()

    def on_line(line: str) -> None:
        if state.feed(line) and on_progress:
            on_progress(state.total, "Copying the disc")
    dest = long_path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    proc.stream(tool.cmd("-r", "--progress=-same", "--decrypt", "--noscan", "backup", source, str(dest)),
                on_line, check=False)
    found = next((d for d in dest.rglob("VIDEO_TS") if d.is_dir()), None)
    if found is None:                                  # some MakeMKV setups write one image file
        files = sorted((f for f in dest.rglob("*") if f.is_file()), key=lambda f: f.stat().st_size)
        if files and files[-1].stat().st_size > 100 * 1024 ** 2:
            found = files[-1] if files[-1].suffix.lower() == ".iso" else files[-1].rename(
                files[-1].with_name(files[-1].name + ".iso"))
    log.info("Disc copied in %s to %s", fmt_duration(time.monotonic() - started), found or dest)
    return found


def _important(text: str) -> bool:
    t = text.lower()
    return any(w in t for w in _IMPORTANT_MSG_WORDS)


def scan_steps(steps: list, took: float) -> str:
    """'; MakeMKV's steps: Opening DVD disc 0:03 · Processing titles 8:31 · ...' for the log line of a
    scan (empty when MakeMKV named none). A step met again (MakeMKV goes back and forth) is added up."""
    spent: dict[str, float] = {}
    for i, (name, began) in enumerate(steps):
        end = steps[i + 1][1] if i + 1 < len(steps) else took
        spent[name] = spent.get(name, 0.0) + max(0.0, end - began)
    if not spent:
        return ""
    return "; MakeMKV's steps: " + " · ".join(f"{name} {fmt_duration(t)}" for name, t in spent.items())


def _log_message(text: str, at: float | None = None) -> None:
    when = f" (at {fmt_duration(at)})" if at is not None else ""
    if _important(text):
        log.warning("MakeMKV%s: %s", when, text)
    else:
        log.debug("MakeMKV%s: %s", when, text)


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


ADDED_RE = re.compile(r"Title #\S+ was added \(\d+ cell\(s\), (\d+):(\d\d):(\d\d)\)")


def lost_titles(info: DiscInfo) -> list[int]:
    """Lengths (s) of titles MakeMKV found on the disc but didn't hand over, when the scan hit read errors:
    a spot the drive couldn't read, after which it stops answering and MakeMKV gives up on part of the
    disc. Empty when the scan read cleanly (MakeMKV drops titles of its own accord too)."""
    if not any(is_read_error(m.text) for m in info.messages):
        return []
    left = sorted(t.duration for t in info.titles)
    lost = []
    for m in info.messages:
        found = ADDED_RE.search(m.text)
        if not found:
            continue
        h, mi, se = (int(x) for x in found.groups())
        d = h * 3600 + mi * 60 + se
        same = next((x for x in left if abs(x - d) <= 2), None)
        if same is None:
            lost.append(d)
        else:
            left.remove(same)
    return lost


PAUSE_AFTER = 20.0      # seconds without progress before the drive counts as paused on a hard spot


PAUSE_TEXT = "Drive is re-reading a hard-to-read spot"


def is_pause_status(status: str) -> bool:
    return status.startswith(PAUSE_TEXT)


STUCK_AFTER = 180.0     # seconds without a single read from the drive before it "may be stuck"
READ_SAMPLE = 5.0       # how often the drive's read count is looked at during a pause


def pause_message(seconds: float, reads: int | None = None, silent: float | None = None) -> str:
    """What the progress line says while the drive is stuck re-reading a spot. `reads`: reads
    MakeMKV made in the last minute; `silent`: seconds since its last read (None: unknown)."""
    text = f"{PAUSE_TEXT}: paused {fmt_duration(seconds)}"
    if silent is not None and silent >= STUCK_AFTER:
        return f"{text}; no answer from the drive for {fmt_duration(silent)}: it may be stuck (Ctrl-C stops the rip)"
    if reads:
        return f"{text}; the drive is still trying ({reads} read{'s' if reads != 1 else ''} in the last minute)"
    return f"{text}; it carries on by itself"


class DriveActivity:
    """Watches MakeMKV's read count during a pause: still rising = the drive is being asked
    again and again (a hard spot); flat for STUCK_AFTER = the drive may have hung."""

    def __init__(self, count: Callable[[], int | None], clock=time.monotonic):
        self.count, self.clock = count, clock
        self.samples: list[tuple[float, int]] = []
        self.changed: float | None = None
        self.next_at = 0.0

    def reset(self) -> None:
        self.samples, self.changed, self.next_at = [], None, 0.0

    def sample(self) -> None:
        now = self.clock()
        if now < self.next_at:
            return
        self.next_at = now + READ_SAMPLE
        n = self.count()
        if n is None:
            return
        if not self.samples or n != self.samples[-1][1]:
            self.changed = now
        self.samples.append((now, n))
        while len(self.samples) > 2 and self.samples[1][0] <= now - 60:
            del self.samples[0]             # keep one sample from a minute ago, or the oldest

    def reads_last_minute(self) -> int | None:
        if len(self.samples) < 2:
            return None
        return self.samples[-1][1] - self.samples[0][1]

    def silent_for(self) -> float | None:
        if len(self.samples) < 2 or self.changed is None:
            return None
        return self.clock() - self.changed


class RipEta:
    """Time left for a rip, measured only while the drive moves: a pause on a hard-to-read spot
    doesn't make the rest of the rip look slow (nor the pause itself count as speed)."""

    def __init__(self, clock=time.monotonic, min_progress: float = 0.01, min_seconds: float = 3.0):
        self.clock = clock
        self.min_progress, self.min_seconds = min_progress, min_seconds
        self.t0: float | None = None
        self.f0 = 0.0
        self.paused_total = 0.0

    def pause_ended(self, seconds: float) -> None:
        self.paused_total += seconds

    def update(self, fraction: float, waiting: float | None = None) -> float | None:
        """Seconds left; `waiting`: how long the drive has been paused now (None = it moves)."""
        now = self.clock()
        fraction = max(0.0, min(1.0, fraction))
        if fraction >= 1.0:
            return 0.0
        if self.t0 is None:
            if fraction <= 0:
                return None
            self.t0, self.f0 = now, fraction
        moving = now - self.t0 - self.paused_total - (waiting or 0.0)
        done = fraction - self.f0
        if done < self.min_progress or moving < self.min_seconds:
            return None
        return moving / done * (1.0 - fraction)


# MakeMKV's own summary when it wrote nothing: "Copy complete. 0 titles saved, 1 failed."
NOTHING_SAVED_RE = re.compile(r"\b0 titles? saved\b", re.IGNORECASE)


def rip_title(tool: Tool, source: str, title: Title, out_dir: Path, min_length: int,
              extra: list[str] | None = None, on_progress: ProgressCallback | None = None,
              stats: dict | None = None, on_eta: Callable[[float | None], None] | None = None,
              new_files: list | None = None) -> Path:
    """`makemkvcon -r --progress=-same mkv <source> <id> <dir>`; returns the new .mkv.
    `new_files`, when given, gets every new .mkv (for `rip_all`), also when the rip fails.

    Progress goes to `on_progress` (UI-independent); without one a terminal bar is drawn.
    While the drive makes no progress for PAUSE_AFTER seconds (a scratch or a hard-to-read spot
    it retries by itself), the status says so and counts the time; every such pause is added to
    stats["pauses"] as {"at": fraction, "seconds": ...}. The time left (the pauses left out of the
    speed) goes to `on_eta` (seconds, or None while it's too early to tell) right before each
    progress call.
    """
    out_dir = long_path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    final_dir = out_dir
    if title.output_file and (out_dir / title.output_file).exists():
        # MakeMKV names every title of some discs alike ("FIREFLY- DISC 1.mkv"): the next title
        # would overwrite (or, while it is being encoded, fail on) the one before. Rip it into a
        # folder of its own and move it next to the others under a name of its own.
        out_dir = final_dir / f".rip-title-{title.id}"
        shutil.rmtree(out_dir, ignore_errors=True)
        out_dir.mkdir()
        log.info("Title %d would get the same file name as an earlier title (%s): it gets a name of its own",
                 title.id, title.output_file)
    before = {p.name for p in out_dir.glob("*.mkv")}
    bar = None if on_progress else ProgressBar(f"Ripping title {title.id}")
    state = ProgressState()
    errors: list[str] = []
    lock = threading.Lock()
    moved = {"value": -1.0, "at": time.monotonic(), "paused": False}
    done = threading.Event()
    eta = RipEta()
    child: dict = {}
    activity = DriveActivity(lambda: proc.read_count(child["pid"]) if "pid" in child else None)
    failed: dict = {}

    def show(fraction: float, status: str) -> None:
        waiting = time.monotonic() - moved["at"] if moved["paused"] else None
        left = eta.update(fraction, waiting)
        if on_progress:
            if on_eta:
                on_eta(left)
            on_progress(fraction, status)
        else:
            bar.update(fraction, status if moved["paused"] else status[:30], eta=left, pulse=moved["paused"])

    def end_pause(now: float) -> None:
        seconds = now - moved["at"]
        eta.pause_ended(seconds)
        activity.reset()
        moved.pop("stuck_said", None)
        log.info("The drive paused %s at %.1f%% (a hard-to-read spot) and carried on", fmt_duration(seconds),
                 moved["value"] * 100)
        if stats is not None:
            stats.setdefault("pauses", []).append({"at": round(moved["value"], 4), "seconds": round(seconds)})

    def watch() -> None:
        while not done.wait(0.25):      # often enough for the moving marker to look smooth
            with lock:
                now = time.monotonic()
                if proc.user_paused(proc.RIP):  # you pressed Pause: not the drive's doing, not counted as a stall
                    if "you_at" not in moved:
                        moved["you_at"] = now
                        show(moved["value"], "Paused — press Resume to carry on")
                    continue
                if "you_at" in moved:   # carrying on: the paused time counts neither as a stall nor as speed
                    gap = now - moved.pop("you_at")
                    moved["at"] += gap
                    eta.pause_ended(gap)
                    activity.reset()
                at_the_start = moved["value"] == 0 and "saving" in f"{state.current_title} {state.current_task}".lower()
                if not (at_the_start or 0 < moved["value"] < 0.999) or now - moved["at"] < PAUSE_AFTER:
                    continue            # not while MakeMKV opens the disc or finishes the file
                if not moved["paused"]:
                    log.warning("No progress for %d s at %.1f%%: the drive is re-reading a hard-to-read spot",
                                PAUSE_AFTER, moved["value"] * 100)
                moved["paused"] = True
                activity.sample()
                silent = activity.silent_for()
                if silent is not None and silent >= STUCK_AFTER and not moved.get("stuck_said"):
                    moved["stuck_said"] = True
                    log.warning("The drive hasn't answered MakeMKV for %s: it may be stuck. Ctrl-C stops the "
                                "rip; clean the disc and try again", fmt_duration(silent))
                show(moved["value"], pause_message(now - moved["at"], activity.reads_last_minute(), silent))

    def on_line(line: str) -> None:
        if state.feed(line):
            with lock:
                now = time.monotonic()
                if (state.total, state.current) != moved.get("seen"):
                    if moved["paused"]:
                        end_pause(now)
                    moved.update(value=state.total, seen=(state.total, state.current), at=now, paused=False)
                show(state.total, state.current_task)
            return
        m = message_text(line)
        if m:
            if bar:
                bar.clear()
            _log_message(m.text)
            if _important(m.text):
                errors.append(m.text)
            if NOTHING_SAVED_RE.search(m.text):
                errors.append(m.text)
                failed["nothing_saved"] = True
            if is_read_error(m.text) and stats is not None:
                stats["read_errors"] = stats.get("read_errors", 0) + 1

    cmd = tool.cmd("-r", "--progress=-same", *(extra or []), f"--minlength={min_length}",
                   "mkv", source, str(title.id), str(out_dir))
    log.info("Ripping title %s to %s", title.id, out_dir)
    threading.Thread(target=watch, name="rip-pause-watch", daemon=True).start()
    try:
        rc = proc.stream(cmd, on_line, check=False, on_start=lambda p: child.update(pid=p.pid))
    finally:
        done.set()
        with lock:
            if moved["paused"]:
                end_pause(time.monotonic())
                moved["paused"] = False
        if bar:
            bar.done()
    # only a file this rip wrote: never one that was there before (an earlier title of the same name)
    new = sorted((p for p in out_dir.glob("*.mkv") if p.name not in before), key=lambda p: p.stat().st_mtime)
    if new_files is not None:
        new_files.extend(new)
    if rc != 0 or not new or new[-1].stat().st_size == 0 or failed.get("nothing_saved"):
        if out_dir != final_dir:
            shutil.rmtree(out_dir, ignore_errors=True)
        detail = "\n    ".join(errors[-5:])
        raise MakeMKVError(f"Rip of title {title.id} failed (exit code {rc})" + (f":\n    {detail}" if detail else ""))
    result = new[-1]
    if out_dir != final_dir:
        from discrip.naming import unique_path
        dest = unique_path(final_dir / f"{result.stem} - title {title.id}{result.suffix}")
        for side in out_dir.glob(result.name + ".*"):          # files that belong to it (test stubs' track lists)
            shutil.move(str(side), str(dest) + side.name[len(result.name):])
        result = Path(shutil.move(str(result), str(dest)))
        shutil.rmtree(out_dir, ignore_errors=True)
    log.info("Ripped %s (%.1f GB)", result.name, result.stat().st_size / 1e9)
    return result


class _AllTitles:
    """`mkv <source> all`: every title of the disc in one run."""
    id = "all"
    output_file = ""


def rip_all(tool: Tool, source: str, out_dir: Path, extra: list[str] | None = None,
            on_progress: ProgressCallback | None = None, stats: dict | None = None,
            on_eta: Callable[[float | None], None] | None = None) -> tuple[list[Path], str]:
    """Every title of the disc in one MakeMKV run (MakeMKV checks the disc once, not once per title).
    Returns (the new files, '' or why the run failed): files of a failed run are returned too, for the
    caller to check one by one."""
    got: list[Path] = []
    try:
        rip_title(tool, source, _AllTitles(), out_dir, 0, extra, on_progress, stats, on_eta, new_files=got)
    except MakeMKVError as exc:
        return got, str(exc)
    return got, ""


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


@contextlib.contextmanager
def every_subtitle(cfg: Config, tool: Tool, extra: list[str]):
    """Inside language_rule: rip every subtitle track (any language) for the rips in this block.
    Yields (makemkvcon args, True) — or (extra, False) when the rule can't be changed (a
    selection_rule set by hand, or a profile that can't be rewritten)."""
    if cfg.makemkv.selection_rule or not cfg.languages.subtitles:
        yield extra, False
        return
    rule = build_selection(cfg.languages, all_subtitles=True)
    if any(a.startswith("--profile=") for a in extra):
        default_xml, _ = _PROFILE_SUPPORT.get(tuple(tool.argv), (None, None))
        if default_xml is None:
            yield extra, False
            return
        with tempfile.TemporaryDirectory(prefix="discrip-") as tmp:
            path = Path(tmp) / "discrip-subtitles.mmcp.xml"
            path.write_text(make_profile(default_xml, rule), encoding="utf-8")
            log.info("MakeMKV track rule for this title: %s", rule)
            yield [a for a in extra if not a.startswith("--profile=")] + [f"--profile={path}"], True
        return
    backend = settings_backend(cfg.makemkv.settings_file)
    saved = backend.read([KEY_SELECTION])
    log.info("MakeMKV track rule for this title: %s", rule)
    backend.write({KEY_SELECTION: rule})      # language_rule's backup still holds your own setting
    try:
        yield extra, True
    finally:
        backend.write(saved)


_PROFILE_SUPPORT: dict[tuple, tuple[str | None, bool | None]] = {}   # per makemkvcon: (default xml, --profile works)


def _try_profile(tool: Tool, rule: str, tmp: Path, required: bool) -> list[str] | None:
    """Looked up once per makemkvcon: asking makemkvcon whether it knows --profile starts it, which
    takes seconds, and every disc needs the answer twice (scan, then rip)."""
    key = tuple(tool.argv)
    default_xml, supported = _PROFILE_SUPPORT.get(key, (None, None))
    if key not in _PROFILE_SUPPORT:
        default_xml = find_default_profile(tool)
    _PROFILE_SUPPORT[key] = (default_xml, supported)
    if default_xml is None:
        if required:
            raise MakeMKVError("selection_method = 'profile' but MakeMKV's default.mmcp.xml was not found")
        log.debug("default.mmcp.xml not found; using the settings method")
        return None
    path = tmp / "discrip.mmcp.xml"
    path.write_text(make_profile(default_xml, rule), encoding="utf-8")
    if supported is None:
        supported = profile_supported(tool, path)
        _PROFILE_SUPPORT[key] = (default_xml, supported)
    if not supported:
        if required:
            raise MakeMKVError("This makemkvcon does not support --profile; use selection_method = 'settings'")
        log.debug("makemkvcon has no --profile; using the settings method")
        return None
    log.debug("Using MakeMKV profile %s", path)
    return [f"--profile={path}"]
