"""The encode queue's small print: what each status means in plain words, and which columns are shown."""

from __future__ import annotations

import json
from pathlib import Path

from discrip.jobqueue import DONE, FAILED, HELD, PENDING, RUNNING
from discrip.logsetup import log

COLUMNS_FILE = "columns.json"


def sure_tip(job) -> str:
    """The queue's line about how sure a film's name is ("" when nothing is known about it)."""
    sure = getattr(job, "sure", "")
    from discrip.sure import is_guess
    return f"\nThe name: {sure[0].lower()}{sure[1:]}." + (
        "\nNot right? Rename… gives the film its right name." if is_guess(sure) else "") if sure else ""


def took(job) -> str:
    """How long the encode took: '18 min', '1 h 5 min' ("" when it isn't finished)."""
    import time
    if job.status != DONE or not job.started or not job.finished:
        return ""
    try:
        start, end = (time.mktime(time.strptime(t, "%Y-%m-%d %H:%M:%S")) for t in (job.started, job.finished))
    except ValueError:
        return ""
    minutes = round((end - start) / 60)
    return "" if end < start else f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{max(1, minutes)} min"


def status_tip(job, *, ahead: int = 0, disc_first: bool = False, paused: bool = False) -> str:
    """Why this encode has the status it has. `ahead`: unfinished encodes before it; `disc_first`: a disc
    is ripping and encoding waits for it; `paused`: you paused encoding."""
    if job.status == DONE:
        return "Finished: checked and in your library." + {
            "due": "\nDiscRip looks for Danish subtitles for it.", "added": "\nIt has Danish subtitles from "
            "OpenSubtitles.com.", "filled": "\nIt has Danish subtitles from OpenSubtitles.com. A computer translated some "
            "missing lines.", "machine": "\nIt has Danish subtitles translated by a computer."}.get(getattr(job, "danish", ""), "") + (f"\nDone {job.finished}" if job.finished else "")
    if job.cancelled:
        return job.error
    if job.status == FAILED:
        return (f"Failed: {job.error or 'no reason given'}\n"
                "Retry failed tries it again. The Log tab has the details.")
    if job.status == HELD:
        return "On hold: it waits for your answer before it goes on."
    if paused:
        return "Encoding is paused by you: press Resume to carry on."
    if job.status == RUNNING and getattr(job, "step", None):
        return ("Encoded. Now: " if job.stage else "Getting ready to encode. Now: ") + job.step.text
    if job.status == RUNNING:
        return {"encoded": "Encoded. Waiting to be checked.",
                "checking": "Encoded. Checking that the file plays and has the right tracks.",
                "moving": "Encoded and checked. Moving it into your library."}.get(
                    job.stage, "Waiting for the disc: it goes on when the rip is done." if disc_first
                    else "Encoding now.")
    if job.status == PENDING and job.away:
        return "Encoded. The library drive is gone: the file is moved there by itself when the drive is back."
    if job.status == PENDING:
        if disc_first:
            return ("Waiting for the disc: encoding starts when the rip is done, so the disc comes out sooner.\n"
                    "(Settings → Behaviour can let both run at once.)")
        if ahead:
            return f"Waiting its turn: {ahead} encode{'s' if ahead != 1 else ''} before it."
        return "Next in line: it starts in a moment."
    return ""


class ColumnChooser:
    """Right-click a table's column headers to pick which columns are shown; remembered in columns.json."""

    def __init__(self, table, name: str, path: Path, always=(1,)):
        from PySide6.QtCore import Qt
        self.table, self.name, self.path, self.always = table, name, Path(path), set(always)
        header = table.horizontalHeader()
        header.setContextMenuPolicy(Qt.CustomContextMenu)
        header.customContextMenuRequested.connect(lambda pos: self.menu().exec(header.mapToGlobal(pos)))
        header.setToolTip("Right-click to choose which columns are shown")
        hidden = self._load().get(name)
        for c in range(table.columnCount()):
            if c not in self.always and isinstance(hidden, list) and self._title(c) in hidden:
                table.setColumnHidden(c, True)

    def _title(self, c: int) -> str:
        return self.table.horizontalHeaderItem(c).text()

    def menu(self):
        from PySide6.QtWidgets import QMenu
        m = QMenu(self.table)
        for c in range(self.table.columnCount()):
            a = m.addAction(self._title(c))
            a.setCheckable(True)
            a.setChecked(not self.table.isColumnHidden(c))
            a.setEnabled(c not in self.always)
            a.toggled.connect(lambda on, col=c: self.show(col, on))
        m.addSeparator()
        m.addAction("Show all columns").triggered.connect(self.show_all)
        return m

    def show(self, column: int, on: bool) -> None:
        if column in self.always:
            return
        self.table.setColumnHidden(column, not on)
        self._save()

    def show_all(self) -> None:
        for c in range(self.table.columnCount()):
            self.table.setColumnHidden(c, False)
        self._save()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self) -> None:
        data = self._load()
        data[self.name] = [self._title(c) for c in range(self.table.columnCount()) if self.table.isColumnHidden(c)]
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data, indent=1), encoding="utf-8")
        except OSError as exc:
            log.warning("Couldn't remember which columns to show: %s", exc)
