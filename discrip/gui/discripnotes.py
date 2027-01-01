"""DiscRip's notes: what DiscRip has for you to do yourself. Tick one when it is done and it goes away."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from discrip import cutnotes, notes
from discrip.logsetup import log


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
        self.said = QLabel()                              # what Cut and Put back did
        self.said.setWordWrap(True)
        self.said.setStyleSheet("color: palette(placeholder-text);")
        self.said.hide()
        lay.addWidget(self.said)
        row = QHBoxLayout()
        self.cut_btn = QPushButton("Cut")
        self.cut_btn.setToolTip("Copies all of these notes, so you can paste them to Claude, and takes them away. "
                                "Put back brings them back.")
        self.cut_btn.clicked.connect(self.cut_all)
        row.addWidget(self.cut_btn)
        self.back_btn = QPushButton("Put back")
        self.back_btn.clicked.connect(self.put_back)
        row.addWidget(self.back_btn)
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        row.addWidget(close)
        lay.addLayout(row)
        self.boxes: list[QCheckBox] = []
        self.fill()

    def fill(self):
        found = notes.load(self.state_dir)
        self.cut_btn.setEnabled(bool(found))
        cut = cutnotes.last(self.state_dir, cutnotes.DISCRIP_FILE)
        self.back_btn.setVisible(cut is not None)
        if cut:
            self.back_btn.setToolTip(f"Puts the notes you cut {cut.get('when', '')} back")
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

    def _say(self, text: str):
        self.said.setText(text)
        self.said.show()

    def cut_all(self):
        """Every note on the clipboard and out of the list; they are kept in discrip_notes_cut.json."""
        from discrip.gui.dialogs import NOT_CUT, to_clipboard
        found = notes.load(self.state_dir)
        if not found:
            return
        text = "\n\n".join(f"{n.get('when', '')}: {n['text']}" if n.get("when") else n["text"] for n in found)
        if not to_clipboard(text):
            self._say(NOT_CUT)
            return
        try:
            cutnotes.add(self.state_dir, text, cutnotes.DISCRIP_FILE, notes=found)
        except (OSError, ValueError) as exc:
            self._say(f"Copied, but not removed from here, because a spare copy couldn't be saved: {exc}")
            return
        gone = notes.remove(self.state_dir, *(n["text"] for n in found))     # not one that came this very moment
        self._say("Cut. Paste it to Claude with Ctrl+V. Put back brings it back here." if gone
                  else "Copied, but the notes couldn't be removed from here.")
        self.fill()
        self._changed()

    def put_back(self):
        """The newest cut in the list again; once more: the one before it."""
        cut = cutnotes.last(self.state_dir, cutnotes.DISCRIP_FILE)
        if cut is None:
            return
        old = [n for n in cut.get("notes") or [] if isinstance(n, dict) and n.get("text")]
        if not notes.put_back(self.state_dir, old):
            self._say("The notes couldn't be put back. They are still kept; try again.")
            return
        try:
            cutnotes.drop_last(self.state_dir, cutnotes.DISCRIP_FILE)
        except (OSError, ValueError) as exc:
            log.warning("The cut notes weren't tidied: %s", exc)
        self._say("Put back.")
        self.fill()
        self._changed()

    def done_with(self, text: str):
        from PySide6.QtCore import QTimer
        notes.remove(self.state_dir, text)
        self._changed()
        QTimer.singleShot(0, self.fill)                  # not while the box is still being clicked
