"""Small helpers of the main window that need nothing from you while discs run: Stay on top, the small window,
"while you were away", the big "next disc" line, and Copy disc info."""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QGridLayout, QLabel, QProgressBar, QPushButton, QToolButton,
                               QVBoxLayout, QWidget)

from discrip.jobqueue import DONE, FAILED, HELD
from discrip.logsetup import log

AWAY = 45 * 60                 # no mouse or key for this long = you were away
BACK = 20                      # seconds since the last mouse or key: you're here


def keep_on_top(window, on: bool) -> None:
    """In front of every other program's windows, or not."""
    if sys.platform == "win32":                 # without making the window anew, as Qt's own flag does
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32")
        user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
        nosize, nomove, noactivate = 0x1, 0x2, 0x10
        user32.SetWindowPos(int(window.winId()), wintypes.HWND(-1 if on else -2), 0, 0, 0, 0,
                            nosize | nomove | noactivate)
        return
    shown = window.isVisible()
    window.setWindowFlag(Qt.WindowStaysOnTopHint, on)
    if shown:
        window.show()


class SmallWindow(QWidget):
    """A strip with the rip, the encode and the time left, in front of everything. Closing it, or a click on
    its button, brings DiscRip's window back."""

    def __init__(self, main):
        super().__init__(None, Qt.Window | Qt.WindowStaysOnTopHint)
        self.main = main
        self.setWindowTitle("DiscRip")
        self.setWindowIcon(main.windowIcon())
        g = QGridLayout(self)
        g.setContentsMargins(10, 8, 10, 8)
        self.rows = []
        for r, (label, bar) in enumerate(((main.rip_label, main.rip_bar), (main.enc_label, main.enc_bar))):
            text, mine = QLabel(""), QProgressBar()
            text.setMinimumWidth(1)
            mine.setMaximumHeight(14)
            mine.setStyleSheet(bar.styleSheet())
            g.addWidget(text, r * 2, 0, 1, 2)
            g.addWidget(mine, r * 2 + 1, 0, 1, 2)
            self.rows.append((label, bar, text, mine))
        self.left = QLabel("")
        self.left.setMinimumWidth(1)
        back = QPushButton("Big window")
        back.clicked.connect(self.close)
        g.addWidget(self.left, 4, 0)
        g.addWidget(back, 4, 1)
        g.setColumnStretch(0, 1)
        self.resize(420, 130)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)

    def refresh(self):
        for label, bar, text, mine in self.rows:
            text.setText(re.sub(r"<[^>]+>", "", label.text()))
            text.setToolTip(text.text())
            mine.setRange(bar.minimum(), bar.maximum())
            mine.setValue(bar.value())
            mine.setStyleSheet(bar.styleSheet())
        self.left.setText(self.main.total_label.text())
        self.left.setToolTip(self.left.text())

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start(1000)

    def closeEvent(self, event):
        self.timer.stop()
        super().closeEvent(event)
        if not self.main._quitting:
            self.main.show_normal()


def away_lines(jobs, since: str) -> list[tuple[str, list[str]]]:
    """What happened to the encodes since `since` ('YYYY-MM-DD HH:MM:SS'): [(heading, lines)]."""
    new = [j for j in jobs if (j.finished or "") >= since]
    done = [j.label for j in new if j.status == DONE]
    failed = [f"{j.label}: {j.error}" for j in new if j.status == FAILED]
    ask = [f"{j.label}: {j.flag or 'its episode names wait for you'}" for j in jobs
           if (j.review and j.status in (DONE, HELD)) or (j.flag and j in new and j.status == DONE)]
    return [(head, lines) for head, lines in (("Finished", done), ("Failed", failed), ("Needs a look", ask)) if lines]


def next_disc_text(session) -> str:
    """'Next: Lost S1, disc 3', or from which episode when the discs aren't numbered; "" when none is left."""
    if session is None:
        return ""
    from discrip.series import titled_episodes
    total = max(titled_episodes(session), len(session.episode_runtimes))     # 0: not known
    ripped = {d["disc"] for d in session.discs.values() if d.get("disc") and not d.get("forgotten")}
    name = f"{session.show} S{session.season}"
    if session.box_discs and ripped:
        left = [n for n in range(1, session.box_discs + 1) if n not in ripped]
        after = [n for n in left if n > max(ripped)] or left
        return f"Next: {name}, disc {after[0]}" if after else ""
    if total and session.next_episode > total:
        return ""
    return f"Next: {name}, the disc with episode {session.next_episode}"


def disc_info(disc: dict | None, details: dict, drive: str, log_file: Path, version: str) -> str:
    """The disc's name, titles and part of the log, as text to paste when you ask for help."""
    disc = disc or {}
    lines = [f"DiscRip {version}", f"Disc: {disc.get('name') or disc.get('label') or 'not known'}",
             f"Label: {disc.get('label') or '-'}   Drive: {drive or '-'}",
             f"Kind: {details.get('disc_kind') or '-'} {details.get('format') or ''}".rstrip(), "", "Titles:"]
    for t in details.get("titles") or []:
        lines.append(f"  {t.id:>3}  {t.duration // 60}:{t.duration % 60:02d}  "
                     f"{(t.size_bytes or 0) / 1024 ** 3:.2f} GB  {t.source_file or ''}")
    lines += ["", "Log:"] + log_since(log_file, disc.get("since", ""))
    home = str(Path.home())
    return "\n".join(lines).replace(home, "~").replace(home.replace("\\", "/"), "~")


def log_since(log_file: Path, since: str, most: int = 400) -> list[str]:
    """The log's lines from `since` on (the last 150 when it isn't known)."""
    try:
        lines = Path(log_file).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ["(no log)"]
    if since:
        first = next((i for i, line in enumerate(lines) if line[:4].isdigit() and line[:19] >= since), len(lines))
        if first < len(lines):
            found = lines[first:]
            return found if len(found) <= most else [*found[:most // 4], "  …", *found[-most * 3 // 4:]]
    return lines[-150:]


class WindowHelpers:
    """Mixed into MainWindow."""

    def _add_helper_buttons(self, header):
        """Stay on top and Small window, in the top bar."""
        self.on_top_btn, self.small_btn = QToolButton(), QToolButton()
        self.on_top_btn.setText("Stay on top")
        self.on_top_btn.setCheckable(True)
        self.on_top_btn.setChecked(self.cfg.behavior.stay_on_top)
        self.on_top_btn.setToolTip("Keep DiscRip in front of your other windows; press again to stop")
        self.on_top_btn.toggled.connect(self.set_stay_on_top)
        self.small_btn.setText("Small window")
        self.small_btn.setToolTip("Only the rip, the encode and the time left, in front of your other windows")
        self.small_btn.clicked.connect(self.show_small)
        for b in (self.on_top_btn, self.small_btn):
            b.setObjectName("menu")
            header.addWidget(b)
        self._small = None
        self._away_since = None
        self._next_disc, self._next_shown = "", False

    def set_stay_on_top(self, on: bool):
        self._keep_setting("stay_on_top", on)
        keep_on_top(self, on)

    def _still_on_top(self):
        """The window was shown again: Windows may have forgotten."""
        if self.cfg.behavior.stay_on_top:
            keep_on_top(self, True)

    def show_small(self):
        if self._small is None:
            self._small = SmallWindow(self)
        self._small.show()
        self.hide()

    # -- while you were away
    def _check_away(self, jobs):
        from discrip import power
        idle = power.idle_seconds()
        if idle is None:
            return
        if idle >= AWAY:
            if self._away_since is None:
                self._away_since = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - idle))
        elif idle < BACK and self._away_since is not None:
            since, self._away_since = self._away_since, None
            self.show_away(since, jobs)

    def show_away(self, since: str, jobs) -> QDialog | None:
        """One small window with what finished, failed or needs you since then; none when nothing happened."""
        from html import escape
        parts = away_lines(jobs, since)
        if not parts:
            return None
        d = QDialog(self if self.isVisible() else None)
        d.setWindowTitle("While you were away")
        d.setAttribute(Qt.WA_DeleteOnClose)
        colours = {"Finished": "#2e7d32", "Failed": "#c62828"}
        html = "".join(f"<p><b style='color:{colours.get(head, 'inherit')}'>{head} ({len(lines)})</b><br>"
                       + "<br>".join(escape(x) for x in lines[:12])
                       + (f"<br>and {len(lines) - 12} more" if len(lines) > 12 else "") + "</p>"
                       for head, lines in parts)
        text = QLabel(html)
        text.setTextFormat(Qt.RichText)
        text.setWordWrap(True)
        text.setMinimumWidth(380)
        lay = QVBoxLayout(d)
        lay.addWidget(text)
        box = QDialogButtonBox(QDialogButtonBox.Close)
        box.rejected.connect(d.close)
        lay.addWidget(box)
        d.show()
        return d

    # -- the next disc
    def _next_disc_ripped(self, result):
        """A series disc is done: say which one goes in next, once it is out of the drive."""
        self._next_disc, self._next_shown = "", False
        if result.ripped and any(j.kind == "episode" for j in result.jobs) and not getattr(result, "last_disc", False):
            self._next_disc = next_disc_text(self._store().active())
        self.next_disc_label.setText(self._next_disc)
        self.next_disc_label.setVisible(False)

    def _show_next_disc(self, has_disc: bool):
        """Shown while the drive is empty; gone by itself as soon as a disc goes in."""
        if self._next_disc and not has_disc:
            self._next_shown = True
        elif has_disc and self._next_shown:
            self._next_disc, self._next_shown = "", False
        self.next_disc_label.setVisible(bool(self._next_disc) and self._next_shown and not has_disc)

    # -- copy disc info
    def copy_disc_info(self):
        from PySide6.QtWidgets import QApplication
        from discrip import __version__
        text = disc_info(self._disc, getattr(self, "_disc_details", None) or {}, self.source or "",
                         self.cfg.state_dir / "discrip.log", __version__)
        QApplication.clipboard().setText(text)
        self.statusBar().showMessage("Copied: the disc's name, titles and log. Paste it where you ask for help.", 8000)
        log.info("Copied the disc's info")
