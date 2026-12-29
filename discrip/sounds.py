"""A short sound when a disc is done (time to put in the next one) or a rip failed."""

from __future__ import annotations

import sys
from pathlib import Path

from discrip.config import Config
from discrip.logsetup import log


WINDOWS_SOUND = "windows"        # done_sound = "windows": Windows' own sound instead of DiscRip's


def default_sound() -> Path:
    """The done sound that comes with DiscRip (bundled inside a PyInstaller build, too)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "discrip" / "media" / "done.wav"


def done_sound(cfg: Config) -> Path | None:
    """The .wav to play when a disc is done: your own, else DiscRip's. None = Windows' own sound."""
    own = cfg.behavior.done_sound.strip()
    if own.lower() == WINDOWS_SOUND:
        return None
    return next((p for p in (Path(own) if own else None, default_sound()) if p and p.is_file()), None)


def disc_done(cfg: Config, ok: bool = True) -> None:
    """Windows: the done sound, or the system 'hand' sound when it failed. Elsewhere: the
    terminal bell. Never raises; silent when [behavior] sound_when_done = false."""
    if not cfg.behavior.sound_when_done:
        return
    try:
        if sys.platform == "win32":
            import winsound
            wav = done_sound(cfg) if ok else None
            if wav:
                winsound.PlaySound(str(wav), winsound.SND_FILENAME | winsound.SND_ASYNC)
            else:
                winsound.MessageBeep(winsound.MB_ICONASTERISK if ok else winsound.MB_ICONHAND)
        else:
            sys.stdout.write("\a")
            sys.stdout.flush()
    except Exception as exc:  # noqa: BLE001 - a missing sound must never stop a rip
        log.debug("couldn't play the done sound: %s", exc)
