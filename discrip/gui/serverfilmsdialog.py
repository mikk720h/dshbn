"""Films and shows on my server: a list to read, with what each is from. Nothing here can change the server."""

from __future__ import annotations

import threading

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from discrip import serverfilms

SHOW = ("All films", "Only from DVD", "From Blu-ray", "Both DVD and Blu-ray", "More than one file", "TV shows")
SHOWS = len(SHOW) - 1


def kind_text(film: dict) -> str:
    return " and ".join({"DVD": "DVD (MP4)", "Blu-ray": "Blu-ray (MKV)"}[k] for k in film["kinds"])


def show_row(show: dict) -> dict:
    """A show as a row of the list: its seasons are what the row's tip tells."""
    lines, every = [], set()
    for season, numbers in sorted(show["seasons"].items(), key=lambda s: int(s[0])):
        kinds = sorted(set().union(*numbers.values()))
        every |= set(kinds)
        lines.append(f"{serverfilms.codes({(int(season), int(n)) for n in numbers})}: {kind_text({'kinds': kinds})}")
    return {**show, "kinds": sorted(every), "files": lines}


class ServerFilmsDialog(QDialog):
    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.setWindowTitle("Films and shows on my server")
        self.resize(620, 560)
        lay = QVBoxLayout(self)
        hint = QLabel(f"DiscRip only reads the list from {serverfilms.source(cfg)}. It never changes, moves or "
                      "deletes anything there.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setClearButtonEnabled(True)
        self.which = QComboBox()
        self.which.addItems(SHOW)
        row.addWidget(self.search, 1)
        row.addWidget(self.which)
        lay.addLayout(row)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Film", "Year", "From"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        lay.addWidget(self.table, 1)
        self.said = QLabel("")
        self.said.setWordWrap(True)
        lay.addWidget(self.said)
        row = QHBoxLayout()
        self.look_btn = QPushButton("Look again")
        self.look_btn.clicked.connect(self.look)
        self.copy_btn = QPushButton("Copy list")
        self.copy_btn.clicked.connect(self.copy)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        for b in (self.look_btn, self.copy_btn):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(close)
        lay.addLayout(row)
        self.search.textChanged.connect(self.fill)
        self.which.currentIndexChanged.connect(self.fill)
        data = serverfilms.load(cfg.state_dir)
        self.data = data if data.get("folder") == serverfilms.source(cfg) else {}
        self._thread = None
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._looked)
        self.fill()
        self.look()

    def shown(self) -> list[dict]:
        text, which = self.search.text().strip().casefold(), self.which.currentIndex()
        if which == SHOWS:
            return [show_row(s) for s in self.data.get("shows", []) if text in f"{s['name']} {s['year'] or ''}".casefold()]
        fits = (lambda f: True, lambda f: f["kinds"] == ["DVD"], lambda f: "Blu-ray" in f["kinds"],
                lambda f: len(f["kinds"]) == 2, lambda f: len(f["files"]) > 1)[which]
        return [f for f in self.data.get("films", [])
                if text in f"{f['name']} {f['year'] or ''}".casefold() and fits(f)]

    def fill(self, *_):
        films = self.shown()
        self.table.setRowCount(len(films))
        for r, f in enumerate(films):
            for c, text in enumerate((f["name"], str(f["year"] or ""), kind_text(f))):
                item = QTableWidgetItem(text)
                item.setToolTip("\n".join(f["files"]))
                self.table.setItem(r, c, item)
        self.table.resizeColumnToContents(1)
        self.table.resizeColumnToContents(2)
        self.copy_btn.setEnabled(bool(films))
        if self._thread is None:
            every = self.data.get("films", [])
            better = sum("Blu-ray" in f["kinds"] for f in every)
            shows = f"{len(self.data['shows'])} TV shows. " if self.data.get("shows") else ""
            self.said.setText(f"{len(every)} films: {better} from Blu-ray, {len(every) - better} only from DVD. {shows}"
                              f"Looked {self.data['when']}." if self.data.get("when") else "")
            if self.data.get("problem"):
                self.said.setText(f"{self.data['problem']} {self.said.text()}".strip())

    def look(self):
        if self._thread is not None:
            return
        self.look_btn.setEnabled(False)
        self.said.setText("Looking at what is on your server…")
        out: list[dict] = []
        self._out = out
        self._thread = threading.Thread(target=lambda: out.append(serverfilms.refresh(self.cfg, asked=True)), name="server-films",
                                        daemon=True)
        self._thread.start()
        self._timer.start()

    def _looked(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._timer.stop()
        self._thread = None
        self.data = (self._out[0] if self._out else {}) or self.data
        self.look_btn.setEnabled(True)
        self.fill()
        getattr(self.parent(), "_count_notes", lambda: None)()       # what is there twice is told in the notes

    def copy(self):
        QApplication.clipboard().setText("\n".join(
            f"{f['name']} ({f['year']})\t{kind_text(f)}" if f["year"] else f"{f['name']}\t{kind_text(f)}"
            for f in self.shown()))
        self.said.setText("Copied.")
