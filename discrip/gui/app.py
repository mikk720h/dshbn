"""Start the GUI: `discrip gui` or the discrip-gui executable."""

from __future__ import annotations

import signal
import sys

from discrip.config import Config


def run(cfg: Config) -> int:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from discrip.gui.mainwindow import MainWindow

    _own_taskbar_button()
    from discrip import power
    power.asked_first()
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("DiscRip")
    if not _only_one(cfg):
        return 0
    app.setQuitOnLastWindowClosed(False)   # closing to the tray keeps us running
    from discrip.gui import theme
    theme.apply(app, cfg.behavior.theme)
    win = MainWindow(cfg)
    win.open_window()
    _first.window = win
    QTimer.singleShot(2000, win.make_start_file)
    from discrip import selfupdate
    QTimer.singleShot(1000, selfupdate.say_opened)         # an update that can't get this far is taken back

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
        if _first.server is not None:               # or the new one finds this one and thinks it's still open
            _first.server.close()
        try:
            before = getattr(win, "updated_from", "")
            selfupdate.restart_guarded(before) if before else selfupdate.restart()
        except OSError as exc:
            from discrip.logsetup import log
            log.warning("DiscRip couldn't start again by itself: %s. Start it yourself.", exc)
    return code


def _own_taskbar_button() -> None:
    """Without this Windows takes DiscRip for "Python" and shows Python's icon on the taskbar."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from discrip.gui.taskbar import APP_ID
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        pass


class _First:
    """The DiscRip that's already open: a second start brings its window to the front instead of
    opening another one (two DiscRips would both grab the drive and the encode queue)."""
    server = None
    window = None

    def show(self):
        from PySide6.QtCore import Qt
        w = self.window
        if w is None:
            return
        if w.isMinimized():
            w.setWindowState(w.windowState() & ~Qt.WindowMinimized)      # a full-screen window stays that
        w.show()
        w.raise_()
        w.activateWindow()


_first = _First()


def _server_name(cfg: Config) -> str:
    """One name per DiscRip folder (and user), so a test or a second setup with its own folder isn't stopped."""
    import getpass
    import hashlib
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - no user name: the folder alone will do
        user = ""
    key = f"{user}|{cfg.state_dir.resolve()}".lower()
    return "DiscRip-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def _only_one(cfg: Config) -> bool:
    """False when another DiscRip is open (it's told to show itself); True when this one is the first,
    which then listens for later starts."""
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    name = _server_name(cfg)
    sock = QLocalSocket()
    sock.connectToServer(name)
    if sock.waitForConnected(500):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(500)
        sock.disconnectFromServer()
        from discrip.logsetup import log
        log.info("DiscRip is open already: its window is brought to the front instead of opening another.")
        return False
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)
    if not server.listen(name):
        QLocalServer.removeServer(name)            # left over from a DiscRip that crashed
        if not server.listen(name):
            return True                            # can't listen: run anyway, just without the check
    server.newConnection.connect(lambda: _on_second_start(server))
    _first.server = server
    return True


def _on_second_start(server):
    while server.hasPendingConnections():
        conn = server.nextPendingConnection()
        conn.readyRead.connect(lambda c=conn: c.readAll())
        conn.disconnected.connect(conn.deleteLater)
    _first.show()


def main() -> int:
    """`discrip-gui` entry point when installed with pip."""
    from discrip.cli import gui_argv, main as cli_main
    return cli_main(gui_argv(sys.argv[1:]))
