"""The watch loop: wait for a disc, rip it, eject, repeat — encodes run in a background worker.

UI-independent and stoppable with an Event, so the CLI (`discrip watch`) and the GUI share it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from discrip import discplatform, pipeline
from discrip.config import Config
from discrip.handbrake import HandBrakeError
from discrip.jobqueue import EncodeQueue
from discrip.logsetup import log
from discrip.makemkv import MakeMKVError
from discrip.proc import ProcessError
from discrip.robot import Drive
from discrip.titlepick import TitlePickError
from discrip.tools import Toolset
from discrip.playlist import SplitError
from discrip.verify import VerifyError

DISC_ERRORS = (MakeMKVError, VerifyError, TitlePickError, ProcessError, HandBrakeError, SplitError, OSError)


def watch_loop(cfg: Config, tools: Toolset, queue: EncodeQueue, source: str, stop: threading.Event, *,
               ui: pipeline.UI | None = None, mode: str = "auto",
               on_disc: Callable[[Drive], None] | None = None,
               on_result: Callable[[pipeline.RipResult | None, Exception | None], None] | None = None,
               max_discs: int | None = None, skip_title: "pipeline.SkipTitle | None" = None,
               last: threading.Event | None = None) -> int:
    """Rip discs until `stop` is set. Returns the number of discs handled. `last` set (Last disc, pressed
    while a disc rips or while waiting for one): Watch ends after that disc, so the PC can shut down."""
    ui = ui or pipeline.UI()
    interval = cfg.behavior.poll_interval_seconds
    from discrip import ripmark
    busy = lambda: bool(ripmark.others(cfg.state_dir))   # noqa: E731 - a rip in another DiscRip process
    handled = 0
    while not stop.is_set() and (max_discs is None or handled < max_discs):
        drive = discplatform.wait_for_disc(tools.makemkvcon, source, interval, stop, busy)
        if drive is None:
            break
        log.info("Disc found: %s", drive.disc_name or "(no label)")
        if on_disc:
            on_disc(drive)
        result, error = None, None
        try:
            result = pipeline.rip_disc(cfg, tools, queue, pipeline.RipOptions(source=source, mode=mode, skip_title=skip_title), ui)
            if result.flagged:
                log.warning("FLAGGED '%s': %s", result.label, result.flagged)
        except pipeline.Cancelled:
            break
        except DISC_ERRORS as exc:
            error = exc
            log.error("FLAGGED disc '%s': %s", drive.disc_name, exc)
        handled += 1
        if on_result:
            on_result(result, error)
        if cfg.behavior.eject_when_done:
            discplatform.eject(drive, source)
        if result is not None or error is not None:
            from discrip import sounds
            sounds.disc_done(cfg, ok=error is None)
        if last is not None and last.is_set():
            log.info("That was the last disc: Watch stops here (the encodes carry on).")
            break
        discplatform.wait_for_removal(tools.makemkvcon, source, drive, interval, stop, busy)
        pending = queue.counts().get("pending", 0)
        if pending:
            log.info("%d encode(s) waiting. Insert the next disc.", pending)
    return handled
