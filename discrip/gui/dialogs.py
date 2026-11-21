"""Dialogs: title picker, episode review, settings, series session."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from discrip import series
from discrip.config import ConfigError, parse_config
from discrip.progress import fmt_duration
from discrip.tomledit import update_toml


# --------------------------------------------------------------------------- title picker

class TitlePickerDialog(QDialog):
    COLS = ("ID", "Length", "Chapters", "Size", "Playlist", "Segments in order", "Audio", "Subtitles",
            "TheDiscDB", "Note")

    def __init__(self, candidates, why: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Which title is the movie?")
        self.resize(900, 420)
        self.candidates = candidates
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"<b>DiscRip can't decide on its own:</b> {why}.<br>"
                             "Select the title(s) to rip (Ctrl+click for several)."))
        self.table = QTableWidget(len(candidates), len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        for r, c in enumerate(candidates):
            t = c.title
            vals = (str(t.id), fmt_duration(t.duration), str(t.chapters), t.size_human or f"{t.size_bytes / 1e9:.1f} GB",
                    t.source_file, {True: "yes", False: "NO", None: "–"}[c.in_order], ", ".join(c.audio_langs),
                    ", ".join(c.sub_langs), c.db_name, c.skip)
            for col, v in enumerate(vals):
                self.table.setItem(r, col, QTableWidgetItem(v))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        if candidates:
            self.table.selectRow(0)
        self.table.doubleClicked.connect(self.accept)
        lay.addWidget(self.table)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def selected_ids(self) -> list[int]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self.candidates[r].title.id for r in rows]


# --------------------------------------------------------------------------- duplicate tracks

class TrackPickerDialog(QDialog):
    """Several tracks in one language: tick the ones to keep (at least one per group)."""

    def __init__(self, title, groups, parent=None):
        super().__init__(parent)
        self.groups = groups
        self.setWindowTitle("Which tracks should be kept?")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"Title {title.id} ({fmt_duration(title.duration)}) has more than one track in the "
                             "same language.<br>Tick the ones to keep. Cancel keeps the first of each."))
        self.boxes: list[list[tuple[int, QCheckBox]]] = []
        for g in groups:
            box = QGroupBox(g.label)
            bl = QVBoxLayout(box)
            row = []
            for i, (n, s) in enumerate(zip(g.numbers, g.streams)):
                c = QCheckBox(f"{n}.  {s.describe()}")
                c.setChecked(i == 0)
                c.toggled.connect(self._update)
                bl.addWidget(c)
                row.append((n, c))
            self.boxes.append(row)
            lay.addWidget(box)
        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)

    def _update(self):
        ok = all(any(c.isChecked() for _, c in row) for row in self.boxes)
        self.bb.button(QDialogButtonBox.Ok).setEnabled(ok)

    def selection(self) -> dict[int, list[int]]:
        return {gi: [n for n, c in row if c.isChecked()] for gi, row in enumerate(self.boxes)}


# --------------------------------------------------------------------------- episode review

class EpisodeReviewDialog(QDialog):
    """Drag rows to reorder, tick/untick, edit episode numbers and titles. Edits `plans` in place."""

    COL_RIP, COL_EP, COL_TITLE, COL_NAME, COL_LEN, COL_PL, COL_NOTE = range(7)

    def __init__(self, plans, show: str, naming: str, first_episode: int, session=None, parent=None):
        super().__init__(parent)
        self.plans, self.show_name, self.naming, self.session = plans, show, naming, session
        self.setWindowTitle(f"Review episodes — {show}")
        self.resize(1000, 480)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Tick the titles to rip, drag rows into episode order, double-click a number or a "
                             "title to edit it. <i>Renumber</i> numbers the ticked episodes in list order."))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Rip", "Episode", "Episode title", "File name", "Length", "Playlist", "Note"])
        self.tree.setRootIsDecorated(False)
        self.tree.setDragDropMode(QAbstractItemView.InternalMove)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.itemChanged.connect(self._item_changed)
        lay.addWidget(self.tree)
        row = QHBoxLayout()
        row.addWidget(QLabel("First episode:"))
        self.first = QSpinBox()
        self.first.setRange(0, 9999)
        self.first.setValue(series.first_number(plans, first_episode))
        row.addWidget(self.first)
        btn = QPushButton("Renumber in list order")
        btn.clicked.connect(self._renumber)
        row.addWidget(btn)
        row.addStretch()
        self.problems = QLabel()
        self.problems.setStyleSheet("color: #c0392b")
        row.addWidget(self.problems)
        lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Rip these")
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._fill()

    def _fill(self):
        self._filling = True
        self.tree.clear()
        series.apply_known_titles(self.plans, self.session)
        for p in self.plans:
            it = QTreeWidgetItem()
            it.setData(0, Qt.UserRole, p)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsEditable | Qt.ItemIsDragEnabled)
            it.setFlags(it.flags() & ~Qt.ItemIsDropEnabled)
            it.setCheckState(self.COL_RIP, Qt.Checked if p.include else Qt.Unchecked)
            it.setText(self.COL_EP, "extra" if p.kind == "extra" else ("" if p.episode is None else str(p.episode)))
            it.setText(self.COL_TITLE, p.episode_title)
            it.setText(self.COL_LEN, fmt_duration(p.title.duration))
            it.setText(self.COL_PL, p.title.source_file)
            it.setText(self.COL_NOTE, p.note)
            self.tree.addTopLevelItem(it)
        self._filling = False
        self._refresh_names()
        for c in range(7):
            self.tree.resizeColumnToContents(c)
        self.tree.setColumnWidth(self.COL_TITLE, max(220, self.tree.columnWidth(self.COL_TITLE)))

    def _read_back(self):
        """Tree -> plans (order, ticks, numbers, titles)."""
        new = []
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            p = it.data(0, Qt.UserRole)
            p.include = it.checkState(self.COL_RIP) == Qt.Checked
            ep = it.text(self.COL_EP).strip()
            if ep.isdigit():
                p.episode, p.kind = int(ep), "episode"
            elif ep == "" and p.kind == "episode":
                p.episode = None
            title = it.text(self.COL_TITLE).strip()
            if title != p.episode_title:
                series.set_title([p], p.title.id, title)
            new.append(p)
        self.plans[:] = new

    def _item_changed(self, item, column):
        if self._filling:
            return
        if column == self.COL_RIP:
            p = item.data(0, Qt.UserRole)
            if item.checkState(column) == Qt.Checked and p.kind == "extra" and p.note.startswith("skipped"):
                p.kind, p.note = "episode", "added by you"
        self._read_back()
        self._refresh_names()

    def _renumber(self):
        self._read_back()
        series.renumber(self.plans, self.first.value())
        self._fill()

    def _refresh_names(self):
        self._filling = True
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            p = it.data(0, Qt.UserRole)
            if p.kind == "episode" and p.episode is not None:
                it.setText(self.COL_NAME, series.episode_name(self.naming, self.show_name, p.season, p.episode,
                                                             p.episode_title))
            else:
                it.setText(self.COL_NAME, "")
        self._filling = False
        probs = series.validate_plan(self.plans)
        self.problems.setText("; ".join(probs))

    def _accept(self):
        self._read_back()
        probs = series.validate_plan(self.plans)
        if probs:
            QMessageBox.warning(self, "Fix the episode list", "\n".join(probs))
            return
        self.accept()


# --------------------------------------------------------------------------- series session

class StartSessionDialog(QDialog):
    """Start a session, or (rename=True) give the active one a new show name / season."""

    def __init__(self, parent=None, show: str = "", season: int = 1, rename: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Rename series session" if rename else "Start series session")
        form = QFormLayout(self)
        self.show_edit = QLineEdit(show)
        self.season = QSpinBox()
        self.season.setRange(0, 999)
        self.season.setValue(season)
        self.episode = QSpinBox()
        self.episode.setRange(0, 9999)
        self.episode.setSpecialValueText("continue")
        self.year = QSpinBox()
        self.year.setRange(0, 2100)
        self.year.setSpecialValueText("unknown")
        form.addRow("Show name", self.show_edit)
        form.addRow("Season", self.season)
        form.addRow("Next disc starts at episode", self.episode)
        form.addRow("First aired (helps TMDB)", self.year)
        if rename:
            form.setRowVisible(self.episode, False)
            form.setRowVisible(self.year, False)
            form.addRow(QLabel("Queued and finished episodes are renamed and moved too."))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def values(self):
        return (self.show_edit.text().strip(), self.season.value(), self.episode.value() or None, self.year.value() or None)


# --------------------------------------------------------------------------- settings

def _browse(edit: QLineEdit, parent, folder: bool, caption: str, filt: str = ""):
    def run():
        start = edit.text() or str(Path.home())
        if folder:
            path = QFileDialog.getExistingDirectory(parent, caption, start)
        else:
            path, _ = QFileDialog.getOpenFileName(parent, caption, start, filt)
        if path:
            edit.setText(Path(path).as_posix())
    return run


class SettingsDialog(QDialog):
    """Edits config.toml in place (comments are kept); validates before saving."""

    def __init__(self, config_path: Path, parent=None):
        super().__init__(parent)
        self.path = Path(config_path)
        self.setWindowTitle(f"Settings — {self.path}")
        self.resize(720, 520)
        raw = tomllib.loads(self.path.read_text(encoding="utf-8"))
        g = lambda sec, key, default="": raw.get(sec, {}).get(key, default)  # noqa: E731
        self.fields: dict[tuple[str, str], object] = {}
        tabs = QTabWidget()

        def line(sec, key, default="", browse=None, filt=""):
            e = QLineEdit(str(g(sec, key, default)))
            self.fields[(sec, key)] = e
            if browse is None:
                return e
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(e)
            b = QPushButton("…")
            b.setFixedWidth(32)
            b.clicked.connect(_browse(e, self, browse == "dir", key, filt))
            h.addWidget(b)
            return w

        def check(sec, key, default):
            c = QCheckBox()
            c.setChecked(bool(g(sec, key, default)))
            self.fields[(sec, key)] = c
            return c

        def combo(sec, key, default, choices):
            c = QComboBox()
            c.addItems(choices)
            c.setCurrentText(str(g(sec, key, default)))
            self.fields[(sec, key)] = c
            return c

        def spin(sec, key, default, lo, hi):
            s = QSpinBox()
            s.setRange(lo, hi)
            s.setValue(int(g(sec, key, default)))
            self.fields[(sec, key)] = s
            return s

        def langs(sec, key, default):
            e = QLineEdit(", ".join(g(sec, key, default)))
            e.setPlaceholderText("dan, eng")
            self.fields[(sec, key)] = ("langs", e)
            return e

        def page(*rows):
            w = QWidget()
            f = QFormLayout(w)
            for label, widget in rows:
                if widget is None:
                    f.addRow(QLabel(f"<b>{label}</b>"))
                else:
                    f.addRow(label, widget)
            return w

        tabs.addTab(page(
            ("Raw rips (temporary)", line("paths", "rip_dir", browse="dir")),
            ("Movies", line("paths", "output_dir", browse="dir")),
            ("TV series", line("paths", "series_dir", browse="dir")),
            ("Programs (blank = auto-detect)", None),
            ("makemkvcon", line("paths", "makemkvcon", browse="file")),
            ("HandBrakeCLI", line("paths", "handbrake", browse="file")),
            ("mkvmerge", line("paths", "mkvmerge", browse="file")),
            ("ffprobe", line("paths", "ffprobe", browse="file")),
        ), "Folders")
        tabs.addTab(page(
            ("Preset file", line("handbrake", "preset_file", browse="file", filt="HandBrake presets (*.json)")),
            ("Preset name", self._preset_combo("handbrake", "preset_file", "preset_name", g)),
            ("Output format", combo("handbrake", "output_ext", "mkv", ["mkv", "mp4", "m4v", "webm"])),
            ("Always pass language options", check("handbrake", "force_language_override", False)),
            ("Series preset file", line("handbrake", "series_preset_file", browse="file",
                                        filt="HandBrake presets (*.json)")),
            ("Series preset name", self._preset_combo("handbrake", "series_preset_file", "series_preset_name", g)),
        ), "HandBrake")
        tabs.addTab(page(
            ("Audio languages", langs("languages", "audio", ["dan", "eng"])),
            ("Subtitle languages", langs("languages", "subtitles", ["dan", "eng"])),
            ("Keep untagged tracks", check("languages", "keep_untagged", True)),
            ("Preferred language", line("languages", "preferred", "dan")),
            ("Same-language audio tracks", combo("languages", "duplicate_audio", "all", ["all", "first", "ask"])),
            ("Same-language subtitles", combo("languages", "duplicate_subtitles", "all", ["all", "first", "ask"])),
            ("Minimum movie length (s)", spin("makemkv", "min_length_seconds", 3600, 0, 36000)),
            ("Title choice", combo("makemkv", "title_mode", "longest", ["longest", "all", "ask"])),
            ("Drive", line("makemkv", "drive", "disc:0")),
            ("Restore my MakeMKV settings", check("makemkv", "restore_makemkv_settings", True)),
        ), "Ripping")
        tabs.addTab(page(
            ("Use TheDiscDB", check("thediscdb", "enabled", True)),
            ("Several cuts on a disc", combo("thediscdb", "preferred_cut", "ask", ["ask", "theatrical", "extended"])),
            ("TheDiscDB API key (optional)", line("thediscdb", "api_key")),
            ("TMDB API key (episode titles)", line("tmdb", "api_key")),
            ("Shortest episode (s)", spin("series", "min_episode_seconds", 900, 0, 36000)),
            ("Longest episode (s)", spin("series", "max_episode_seconds", 5400, 1, 36000)),
            ("Episode file name", line("series", "naming", "{show} - S{season:02}E{episode:02} - {episode_title}")),
            ("Rip extras", check("series", "rip_extras", False)),
        ), "Identify && series")
        tabs.addTab(page(
            ("Movie file name", line("behavior", "naming", "{title} ({year})")),
            ("Delete raw rip after a verified encode", check("behavior", "delete_raw_after_encode", True)),
            ("Eject when done", check("behavior", "eject_when_done", True)),
            ("Check drive every (s)", spin("behavior", "poll_interval_seconds", 5, 1, 600)),
        ), "Behaviour")

        lay = QVBoxLayout(self)
        lay.addWidget(tabs)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _preset_combo(self, sec, file_key, name_key, g):
        """Editable dropdown listing the presets inside the chosen preset file."""
        box = QComboBox()
        box.setEditable(True)
        current = str(g(sec, name_key, ""))
        file_edit = self.fields[(sec, file_key)]

        def refill():
            from discrip.handbrake import _walk
            text = box.currentText() or current
            box.blockSignals(True)
            box.clear()
            path = Path(file_edit.text()).expanduser()
            if not path.is_absolute():
                path = self.path.parent / path
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                names = [p.get("PresetName", "") for p in _walk(data.get("PresetList", []))]
            except (OSError, ValueError, AttributeError):
                names = []
            box.addItems([n for n in names if n])
            box.setCurrentText(text if text in names or not names else names[0])
            box.setToolTip("Presets found in the file" if names else "Choose a preset file first")
            box.blockSignals(False)

        file_edit.textChanged.connect(refill)
        refill()
        self.fields[(sec, name_key)] = box
        return box

    def changes(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for (sec, key), w in self.fields.items():
            if isinstance(w, tuple):
                val = [x.strip().lower() for x in w[1].text().replace(";", ",").split(",") if x.strip()]
            elif isinstance(w, QCheckBox):
                val = w.isChecked()
            elif isinstance(w, QSpinBox):
                val = w.value()
            elif isinstance(w, QComboBox):
                val = w.currentText()
            else:
                val = w.text().strip()
            out.setdefault(sec, {})[key] = val
        return out

    def _save(self):
        text = update_toml(self.path.read_text(encoding="utf-8"), self.changes())
        try:
            parse_config(tomllib.loads(text), self.path.parent)
        except (ConfigError, tomllib.TOMLDecodeError) as exc:
            QMessageBox.warning(self, "Settings not saved", str(exc))
            return
        self.path.write_text(text, encoding="utf-8")
        self.accept()
