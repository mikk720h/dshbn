"""Start the GUI: `discrip gui` or the discrip-gui executable."""

from __future__ import annotations

import signal
import sys

from discrip.config import Config


def run(cfg: Config) -> int:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from discrip.gui.mainwindow import MainWindow

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("DiscRip")
    app.setQuitOnLastWindowClosed(False)   # closing to the tray keeps us running
    from discrip.gui import theme
    theme.apply(app, cfg.behavior.theme)
    win = MainWindow(cfg)
    win.show()

    # Ctrl+C / SIGTERM / logout: shut down cleanly (kill children, restore MakeMKV settings,
    # re-queue a running encode). Python only sees signals while it runs code, so a tiny timer
    # hands control back to the interpreter regularly while Qt's event loop is idle.
    def on_signal(signum, frame):
        QTimer.singleShot(0, win.shutdown)

    for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, on_signal)
            except (ValueError, OSError):
                pass
    heartbeat = QTimer()
    heartbeat.timeout.connect(lambda: None)
    heartbeat.start(250)
    code = app.exec()
    if getattr(win, "restart_after", False):        # "Update and restart": open the updated DiscRip
        from discrip import selfupdate
        try:
            selfupdate.restart()
        except OSError as exc:
            from discrip.logsetup import log
            log.warning("DiscRip couldn't start again by itself: %s. Start it yourself.", exc)
    return code


def main() -> int:
    """`discrip-gui` entry point when installed with pip."""
    from discrip.cli import gui_argv, main as cli_main
    return cli_main(gui_argv(sys.argv[1:]))
