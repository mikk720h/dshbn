"""Logging to the console and to a rotating log file."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

log = logging.getLogger("discrip")


def setup_logging(log_dir: Path, verbose: bool = False) -> Path | None:
    """Console gets INFO (DEBUG with -v); the file always gets DEBUG. Returns the log path."""
    log.setLevel(logging.DEBUG)
    log.propagate = False
    for h in list(log.handlers):
        log.removeHandler(h)
        h.close()

    console = _ConsoleHandler()
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(_ConsoleFormatter())
    log.addHandler(console)

    log_file = log_dir / "discrip.log"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(log_file, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    except OSError as exc:
        log.warning("Cannot write log file %s: %s", log_file, exc)
        return None
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(threadName)s %(message)s"))
    log.addHandler(fh)
    return log_file


class _ConsoleHandler(logging.StreamHandler):
    def emit(self, record):
        from discrip.progress import clear_active
        clear_active()
        super().emit(record)


class _ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        msg = record.getMessage()
        if record.exc_info and record.levelno >= logging.ERROR and log.handlers[0].level <= logging.DEBUG:
            msg += "\n" + self.formatException(record.exc_info)
        if record.levelno >= logging.ERROR:
            return f"ERROR: {msg}"
        if record.levelno >= logging.WARNING:
            return f"WARNING: {msg}"
        return msg
