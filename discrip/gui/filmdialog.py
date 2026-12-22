"""Which film is this disc? DiscRip's best guesses side by side with their posters."""

from __future__ import annotations

import threading
from html import escape

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPushButton, QToolButton, QVBoxLayout

from discrip import series
from discrip.lookup import fits
from discrip.progress import fmt_duration

POSTER = QSize(154, 231)


class FilmGuessDialog(QDialog):
    """Click the right poster and the rip goes on. "None of these" searches for another film; closing the
    window leaves the name as DiscRip had it."""

    def __init__(self, label: str, duration: int | None, why: str, guesses: list[dict], find=None, parent=None,
                 image=series.tmdb_image):
        super().__init__(parent)
        self.setWindowTitle("Which film is this?")
        self.guesses, self.find, self.label = guesses, find, label
        self._choice: dict | None = None
        lay = QVBoxLayout(self)
        length = f", {fmt_duration(duration)} long" if duration else ""
        intro = QLabel(f"The disc is called <b>{escape(label)}</b>{length}. {escape(why)}<br>Click the right film.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        row = QHBoxLayout()
        self.cards: list[QToolButton] = []
        for g in guesses:
            b = QToolButton()
            b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            b.setIconSize(POSTER)
            b.setFixedSize(POSTER.width() + 60, POSTER.height() + 90)
            from discrip.gui.newview import _no_poster_icon
            blank = _no_poster_icon().pixmap(46, 66).scaled(POSTER, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            b.setIcon(QIcon(blank))
            b.setText(self._text(b, g, duration))
            b.setToolTip(f"{g['name']}\n\n{g.get('overview') or ''}".strip())
            b.clicked.connect(lambda _=False, g=g: self._pick(g))
            row.addWidget(b)
            self.cards.append(b)
        lay.addLayout(row)
        buttons = QDialogButtonBox()
        self.other_btn = QPushButton("None of these…")
        self.other_btn.setToolTip("Search for another film, or type its name")
        self.other_btn.clicked.connect(self._other)
        self.other_btn.setVisible(find is not None)
        mine = next((g for g in guesses if g.get("mark") == "now"), None)
        self.keep_btn = QPushButton("Keep DiscRip's guess" if mine else "Name it after the disc")
        self.keep_btn.clicked.connect(self.reject)
        buttons.addButton(self.other_btn, QDialogButtonBox.ActionRole)
        buttons.addButton(self.keep_btn, QDialogButtonBox.RejectRole)
        for b in (self.other_btn, self.keep_btn):
            b.setAutoDefault(False)
        lay.addWidget(buttons)
        self._load_posters(image)

    @staticmethod
    def _text(button, g: dict, duration: int | None) -> str:
        name = button.fontMetrics().elidedText(f"{g['name']} ({g.get('year') or '?'})", Qt.ElideRight,
                                               POSTER.width() + 40)
        minutes = g.get("minutes")
        length = {True: "the length fits", False: "another length", None: ""}[fits(minutes, duration)]
        about = " · ".join(x for x in (f"{minutes} min" if minutes else "length not known", length) if x)
        return f"{name}\n{about}" + ("\nDiscRip's guess" if g.get("mark") == "now" else "")

    def _pick(self, g: dict):
        self._choice = g
        self.accept()

    def _other(self):
        from discrip.gui.newview import WrongShowDialog
        from discrip.naming import clean_label
        d = WrongShowDialog(clean_label(self.label) or self.label, self.find, series.tmdb_image, self, kind="movie")
        if d.exec() == QDialog.Accepted and d.choice() is not None:
            self._pick(d.choice())

    def choice(self) -> dict | None:
        return self._choice

    def _load_posters(self, image):
        box: dict[int, bytes] = {}
        jobs = [threading.Thread(target=lambda i=i, p=g["poster_path"]: box.update({i: image(p)}), daemon=True)
                for i, g in enumerate(self.guesses) if g.get("poster_path")]
        for t in jobs:
            t.start()
        timer = QTimer(self)

        def show():
            for i in list(box):
                pix = QPixmap()
                if pix.loadFromData(box.pop(i) or b""):
                    self.cards[i].setIcon(QIcon(pix))
            if not box and not any(t.is_alive() for t in jobs):
                timer.stop()
        timer.timeout.connect(show)
        timer.start(100)
