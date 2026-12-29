"""DiscRip's notes: what DiscRip has for you to do yourself. Tick one when it is done and it goes away."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from discrip import notes


class DiscripNotesDialog(QDialog):
    def __init__(self, state_dir, changed=None, parent=None):
        super().__init__(parent)
        self.state_dir, self._changed = state_dir, changed or (lambda: None)
        self.setWindowTitle("DiscRip's notes")
        self.resize(480, 300)
        lay = QVBoxLayout(self)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color: palette(placeholder-text);")
        lay.addWidget(self.hint)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        lay.addWidget(self.area, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        row.addWidget(close)
        lay.addLayout(row)
        self.boxes: list[QCheckBox] = []
        self.fill()

    def fill(self):
        found = notes.load(self.state_dir)
        inside = QWidget()
        lay = QVBoxLayout(inside)
        self.boxes = []
        for n in found:
            row = QHBoxLayout()
            box = QCheckBox()
            box.setToolTip("Done: the note goes away")
            box.toggled.connect(lambda _on, text=n["text"]: self.done_with(text))
            label = QLabel(f"{n['text']}\n{n.get('when', '')}")
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            row.addWidget(box, 0, Qt.AlignTop)
            row.addWidget(label, 1)
            lay.addLayout(row)
            self.boxes.append(box)
        lay.addStretch(1)
        self.area.setWidget(inside)
        self.hint.setText("Tick a note when you have done it, and it goes away." if found
                          else "Nothing to remember right now.")

    def done_with(self, text: str):
        from PySide6.QtCore import QTimer
        notes.remove(self.state_dir, text)
        self._changed()
        QTimer.singleShot(0, self.fill)                  # not while the box is still being clicked
