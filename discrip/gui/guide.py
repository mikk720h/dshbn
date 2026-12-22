"""The guide (docs/GUIDE.md) in a window of its own: chapters on the left, a search box on top."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QTextCursor
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSplitter, QTextBrowser,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout)

ONLINE = "https://github.com/mikk720h/dshbn/blob/master/"


def guide_file() -> Path:
    """docs/GUIDE.md, beside the source or inside the built program."""
    base = Path(getattr(sys, "_MEIPASS", "") or Path(__file__).resolve().parents[2])
    return base / "docs" / "GUIDE.md"


class GuideWindow(QDialog):
    def __init__(self, parent=None, path: Path | None = None):
        super().__init__(parent)
        self.setWindowTitle("DiscRip guide")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.resize(1000, 720)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search the guide, e.g. subtitles")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _: self.find(again=False))
        self.search.returnPressed.connect(self.find)
        self.next_btn = QPushButton("Next")
        self.next_btn.setAutoDefault(False)
        self.next_btn.clicked.connect(self.find)
        self.found = QLabel("")
        top = QHBoxLayout()
        top.addWidget(self.search, 1)
        top.addWidget(self.next_btn)
        top.addWidget(self.found)
        self.chapters = QTreeWidget()
        self.chapters.setHeaderHidden(True)
        self.chapters.itemClicked.connect(lambda item, _: self.go_to(item.data(0, Qt.UserRole)))
        self.text = QTextBrowser()
        self.text.setOpenLinks(False)
        self.text.anchorClicked.connect(self._open)
        split = QSplitter()
        split.addWidget(self.chapters)
        split.addWidget(self.text)
        split.setStretchFactor(1, 1)
        split.setSizes([260, 740])
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(split, 1)
        try:
            self.text.setMarkdown((path or guide_file()).read_text(encoding="utf-8"))
        except OSError:
            self.text.setMarkdown(f"The guide isn't in this copy of DiscRip. [Read it on GitHub]({ONLINE}docs/GUIDE.md)")
        self._list_chapters()

    def _list_chapters(self):
        """Every heading, the smaller ones under the bigger one they belong to."""
        above: list[tuple[int, QTreeWidgetItem]] = []
        block = self.text.document().begin()
        while block.isValid():
            level = block.blockFormat().headingLevel()
            if level > 1 and block.text().strip():
                while above and above[-1][0] >= level:
                    above.pop()
                item = QTreeWidgetItem(above[-1][1] if above else self.chapters, [block.text().strip()])
                item.setData(0, Qt.UserRole, block.position())
                above.append((level, item))
            block = block.next()
        self.chapters.expandAll()

    def go_to(self, position: int):
        """That chapter, at the top of the text."""
        cur = QTextCursor(self.text.document())
        cur.setPosition(position)
        self.text.setTextCursor(cur)
        bar = self.text.verticalScrollBar()
        bar.setValue(bar.value() + self.text.cursorRect(cur).top() - 8)

    def find(self, *_, again: bool = True) -> bool:
        """The next place with the searched words; from the top again after the last one."""
        words = self.search.text().strip()
        cur = self.text.textCursor()
        if not words:
            cur.clearSelection()
            self.text.setTextCursor(cur)
            self.found.setText("")
            return False
        if not again:                       # still typing: stay on this place while it fits
            cur.setPosition(cur.selectionStart())
            self.text.setTextCursor(cur)
        ok = self.text.find(words)
        if not ok:
            self.text.moveCursor(QTextCursor.Start)
            ok = self.text.find(words)
        n = self.text.toPlainText().lower().count(words.lower())
        self.found.setText(f"{n} place{'s' if n != 1 else ''}" if ok else "Not in the guide")
        return ok

    def _open(self, url: QUrl):
        """Web pages in the browser; the guide's links to other files go to GitHub's copy."""
        if url.isRelative():
            url = QUrl(ONLINE + "docs/").resolved(url)
        QDesktopServices.openUrl(url)
