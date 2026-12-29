"""Move to a new PC with one file: your settings, the queue's history and everything DiscRip has learned about your
discs. The new PC reads it the next time DiscRip starts, before anything is open, and keeps what it had before.

Films and raw files aren't in it, nor the e-mail password (it is locked to your Windows user). It does hold the keys
from Settings (TMDB and such)."""

from __future__ import annotations

import json
import os
import shutil
import time
import zipfile
from pathlib import Path

from discrip.logsetup import log

WAITING = "move-in.zip"                  # read at the next start
INFO = "discrip-move.json"
CONFIG = "config.toml"
PRESETS = "handbrake-presets.json"
LEAVE = {WAITING, CONFIG, "mail-password.bin", "makemkv-settings-backup.json", "settings.conf.before-discrip",
         "update-check.json", "makemkv_key.json", "bad_update.json", "mounts.json", "window.json", "window_sizes.json",
         "series-on.json", "server_films.json", "tools-hidden.json"}           # this PC's own, or read again
LEAVE_DIRS = {"cache", "logs", "subcheck"}
MOST = 500 * 1024 ** 2                   # unpacked: far more than it ever is


class MoveError(Exception):
    pass


def _ours(rel: Path) -> bool:
    return (rel.name not in LEAVE and rel.parts[0] not in LEAVE_DIRS and not rel.parts[0].startswith("before-move")
            and rel.suffix.lower() in (".json", ".txt"))


def save(cfg, target: Path) -> int:
    """Write the file. How many files went in."""
    from discrip import __version__, config
    state, target = Path(cfg.state_dir), Path(target)
    tmp, count = target.with_name(target.name + ".new"), 0
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(INFO, json.dumps({"discrip": __version__, "when": time.strftime("%Y-%m-%d %H:%M")}))
            z.write(cfg.source, CONFIG)
            for p in sorted(state.rglob("*")):
                rel = p.relative_to(state)
                if p.is_file() and p.resolve() not in (tmp.resolve(), target.resolve()) and _ours(rel):
                    z.write(p, "state/" + rel.as_posix())
                    count += 1
            presets = config.handbrake_gui_presets()
            if presets:
                z.write(presets, PRESETS)
        os.replace(tmp, target)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise MoveError(f"The file couldn't be written: {exc}") from exc
    log.info("Everything for a new PC is saved in %s", target)
    return count + 1


def _open(path: Path) -> tuple[zipfile.ZipFile, dict]:
    try:
        z = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise MoveError(f"The file can't be read: {exc}") from exc
    try:
        info = json.loads(z.read(INFO))
        if CONFIG not in z.namelist() or sum(i.file_size for i in z.infolist()) > MOST or z.testzip():
            raise ValueError
        for name in z.namelist():
            parts = name.split("/")
            if ".." in parts or name.startswith("/") or "\\" in name or ":" in name:
                raise ValueError
        return z, info
    except (KeyError, ValueError, OSError, zipfile.BadZipFile) as exc:
        z.close()
        raise MoveError("That isn't a file DiscRip made for a new PC.") from exc


def look(path: Path) -> str:
    """'DiscRip 0.8.2, saved 2026-12-29 15:10'. Raises MoveError when it isn't such a file."""
    z, info = _open(path)
    z.close()
    return f"DiscRip {info.get('discrip', '?')}, saved {info.get('when', '?')}"


def bring_in(path: Path, state_dir: Path) -> None:
    """Have it read at the next start (the queue and the rest are open now)."""
    look(path)
    try:
        Path(state_dir).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, Path(state_dir) / WAITING)
    except OSError as exc:
        raise MoveError(f"The file couldn't be copied: {exc}") from exc


def read_waiting(state_dir: Path, config_path: Path | None = None) -> bool:
    """At the start: put the waiting file's things in place. What was here goes to a "before-move" folder; when
    anything goes wrong it is all put back."""
    state = Path(state_dir)
    waiting = state / WAITING
    if not waiting.is_file():
        return False
    config_path = Path(config_path or state / CONFIG)
    kept = state / time.strftime("before-move-%Y%m%d-%H%M%S")
    changed: list[tuple[Path, Path | None]] = []

    def put(target: Path, data: bytes, name: str) -> None:
        old = None
        if target.is_file():
            old = kept / name
            old.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, old)
        changed.append((target, old))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    try:
        z, _ = _open(waiting)
        with z:
            put(config_path, z.read(CONFIG), CONFIG)
            for name in z.namelist():
                rel = Path(name.removeprefix("state/"))
                if name.startswith("state/") and not name.endswith("/") and _ours(rel):
                    data = z.read(name)
                    put(state / rel, _queue(data) if rel.as_posix() == "queue.json" else data, "state/" + rel.as_posix())
            from discrip import config
            if PRESETS in z.namelist() and os.name == "nt" and config.handbrake_gui_presets() is None:
                put(Path(os.environ["APPDATA"]) / "HandBrake" / "presets.json", z.read(PRESETS), PRESETS)
    except (MoveError, OSError, KeyError, ValueError) as exc:
        for target, old in reversed(changed):
            shutil.copy2(old, target) if old else target.unlink(missing_ok=True)
        waiting.replace(state / (WAITING + ".bad"))
        log.error("The other PC's settings couldn't be read, so everything is as it was: %s", exc)
        return False
    waiting.unlink()
    _tell(config_path, state)
    log.info("The other PC's settings, history and learned discs are in place. What was here is in %s", kept)
    return True


def _queue(data: bytes) -> bytes:
    """An encode that still waited on the old PC: its raw file isn't here, so it doesn't start and fail."""
    from discrip.jobqueue import DONE, FAILED
    jobs = json.loads(data)
    for j in jobs:
        if j.get("status") not in (DONE, FAILED) and not Path(j.get("src") or "?").is_file():
            j.update(status=FAILED, error="its raw file is on the old PC: encode it there, or rip the disc again here")
    return json.dumps(jobs, indent=1, ensure_ascii=False).encode("utf-8")


def _tell(config_path: Path, state: Path) -> None:
    """Folders and programs in the settings that this PC doesn't have, as one of DiscRip's notes."""
    import tomllib
    from discrip import notes
    try:
        paths = tomllib.loads(config_path.read_text(encoding="utf-8")).get("paths", {})
    except (OSError, ValueError):
        return
    gone = [str(v) for k, v in paths.items() if v and isinstance(v, str) and Path(v).is_absolute()
            and not Path(v).exists() and not (k.endswith("_dir") and Path(v).parent.is_dir())]
    if gone:
        notes.add(state, f"Moved to this PC: {', '.join(gone)} isn't here. Pick the right place in Settings, Paths.")
