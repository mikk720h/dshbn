"""A short sound when a disc is done (time to put in the next one) or a rip failed."""

from __future__ import annotations

import sys
from pathlib import Path

from discrip.config import Config
from discrip.logsetup import log


def disc_done(cfg: Config, ok: bool = True) -> None:
    """Windows: the system 'asterisk' sound (done) or 'hand' sound (failed). Elsewhere: the
    terminal bell. Never raises; silent when [behavior] sound_when_done = false."""
    if not cfg.behavior.sound_when_done:
        return
    try:
        if sys.platform == "win32":
            import winsound
            own = cfg.behavior.done_sound
            if ok and own and Path(own).is_file():
                winsound.PlaySound(own, winsound.SND_FILENAME | winsound.SND_ASYNC)
            else:
                winsound.MessageBeep(winsound.MB_ICONASTERISK if ok else winsound.MB_ICONHAND)
        else:
            sys.stdout.write("\a")
            sys.stdout.flush()
    except Exception as exc:  # noqa: BLE001 - a missing sound must never stop a rip
        log.debug("couldn't play the done sound: %s", exc)
