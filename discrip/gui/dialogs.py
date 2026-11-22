"""Dialogs: title picker, episode review, settings, series session."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget,
                               QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from discrip import series
from discrip.config import ConfigError, handbrake_gui_presets, parse_config, parse_language_codes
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


# --------------------------------------------------------------------------- one-time extra language

# ISO 639-2/B codes, as MakeMKV and HandBrake write them.
COMMON_LANGUAGES = (("swe", "Swedish"), ("nor", "Norwegian"), ("ger", "German"), ("fre", "French"),
                    ("spa", "Spanish"), ("ita", "Italian"), ("dut", "Dutch"), ("fin", "Finnish"),
                    ("pol", "Polish"), ("por", "Portuguese"), ("rus", "Russian"), ("jpn", "Japanese"),
                    ("kor", "Korean"), ("chi", "Chinese"), ("ice", "Icelandic"), ("tur", "Turkish"))


class ExtraLanguageDialog(QDialog):
    """Pick languages to keep on the next rip only, on top of the ones in Settings."""

    def __init__(self, always: list[str], chosen: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Extra language for the next rip")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"Always kept: <b>{', '.join(always) or 'none'}</b>.<br>"
                             "Tick the languages this disc should <b>also</b> keep (audio and subtitles). "
                             "This is for the next rip only; afterwards it goes back to normal."))
        grid = QGridLayout()
        self.boxes: dict[str, QCheckBox] = {}
        shown = [(c, n) for c, n in COMMON_LANGUAGES if c not in always]
        for i, (code, name) in enumerate(shown):
            box = QCheckBox(f"{name} ({code})")
            box.setChecked(code in chosen)
            self.boxes[code] = box
            grid.addWidget(box, i // 4, i % 4)
        lay.addLayout(grid)
        others = [c for c in chosen if c not in self.boxes]
        self.other = QLineEdit(", ".join(others))
        self.other.setPlaceholderText("other 3-letter codes, e.g. hun, cze")
        form = QFormLayout()
        form.addRow("Other", self.other)
        lay.addLayout(form)
        self.error = QLabel()
        self.error.setStyleSheet("color: #c62828")
        lay.addWidget(self.error)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel | QDialogButtonBox.Reset)
        bb.button(QDialogButtonBox.Reset).setText("None")
        bb.button(QDialogButtonBox.Reset).clicked.connect(self.clear)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._always = always

    def clear(self):
        for box in self.boxes.values():
            box.setChecked(False)
        self.other.clear()

    def _ok(self):
        if self.values() is not None:
            self.accept()

    def values(self) -> list[str] | None:
        """The chosen codes, or None (with a message shown) if 'Other' has something that isn't a code."""
        codes, bad = parse_language_codes(self.other.text())
        if bad:
            self.error.setText(f"Not a 3-letter language code: {', '.join(bad)}")
            return None
        picked = [c for c, box in self.boxes.items() if box.isChecked()]
        return list(dict.fromkeys(c for c in picked + codes if c not in self._always))


# --------------------------------------------------------------------------- check subtitles

class SubtitleCheckDialog(QDialog):
    """Every subtitle track of a file side by side, like HandBrake's preview: line counts and the
    same moments of each track as pictures. Tick the track(s) to keep.

    mode "queue": a rip waiting to be encoded -> the pick is used for that disc's encodes.
    mode "file":  a finished file -> the other subtitle tracks are removed from it."""

    SAMPLE_WIDTH = 380

    def __init__(self, path, reports, moments, mode: str = "file", parent=None):
        super().__init__(parent)
        from discrip import subcheck
        self.reports = reports
        self.setWindowTitle(f"Subtitles in {Path(path).name}")
        self.resize(min(1500, 140 + len(reports) * (self.SAMPLE_WIDTH + 20)), 720)
        lay = QVBoxLayout(self)
        intro = QLabel("Each column is one subtitle track; each row is the same moment in every track. "
                       "A full translation has hundreds of lines, signs &amp; songs only a few dozen. "
                       "The track that matches what is <i>said</i> in the dub is the dialogue one. "
                       "<b>Tick the track(s) to keep.</b>")
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.RichText)
        lay.addWidget(intro)
        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        busiest = max(reports, key=lambda r: r.lines) if reports else None
        self.boxes: list[QCheckBox] = []
        for c, r in enumerate(reports, 1):
            box = QCheckBox(f"Subtitle {r.number}" + (f"  ({r.language})" if r.language else ""))
            box.setChecked(r is busiest)
            self.boxes.append(box)
            grid.addWidget(box, 0, c)
            info = QLabel(f"<b>{r.lines}</b> lines, {r.on_screen / 60:.1f} min on screen"
                          + (f"<br>{r.name}" if r.name else "") + ("<br>forced" if r.forced else ""))
            info.setTextFormat(Qt.RichText)
            grid.addWidget(info, 1, c)
        for i, t in enumerate(moments, 2):
            grid.addWidget(QLabel(subcheck._clock(t)), i, 0, Qt.AlignTop)
            for c, r in enumerate(reports, 1):
                cell = QLabel()
                cell.setMinimumWidth(self.SAMPLE_WIDTH)
                e = subcheck.shown_at(r, t)
                if e is not None and e.render().rgba:
                    img = QImage(e.rgba, e.width, e.height, e.width * 4, QImage.Format_RGBA8888).copy()
                    pix = QPixmap.fromImage(img)
                    if pix.width() > self.SAMPLE_WIDTH:
                        pix = pix.scaledToWidth(self.SAMPLE_WIDTH, Qt.SmoothTransformation)
                    cell.setPixmap(pix)
                    cell.setStyleSheet("background:#282828; padding:4px")
                else:
                    cell.setText("(nothing shown)")
                    cell.setStyleSheet("color:#888")
                grid.addWidget(cell, i, c)
        scroll = QScrollArea()
        scroll.setWidget(grid_host)
        scroll.setWidgetResizable(True)
        lay.addWidget(scroll, 1)
        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.button(QDialogButtonBox.Ok).setText(
            "Use for this disc's encodes" if mode == "queue" else "Keep only the ticked tracks in the file")
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        for box in self.boxes:
            box.toggled.connect(self._update_ok)
        lay.addWidget(self.bb)
        self._update_ok()

    def _update_ok(self):
        self.bb.button(QDialogButtonBox.Ok).setEnabled(bool(self.picks()))

    def picks(self) -> list[int]:
        return [r.number for r, box in zip(self.reports, self.boxes) if box.isChecked()]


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
            ("Blu-ray preset (and default)", self._preset_combo("handbrake", "preset_file", "preset_name", g)),
            ("DVD preset file", line("handbrake", "dvd_preset_file", browse="file",
                                     filt="HandBrake presets (*.json)")),
            ("DVD preset", self._preset_combo("handbrake", "dvd_preset_file", "dvd_preset_name", g,
                                              blank_label="Same as Blu-ray")),
            ("Series preset file", line("handbrake", "series_preset_file", browse="file",
                                        filt="HandBrake presets (*.json)")),
            ("Series preset", self._preset_combo("handbrake", "series_preset_file", "series_preset_name", g,
                                                 blank_label="Auto (by disc type)")),
            ("Output format", combo("handbrake", "output_ext", "mkv", ["auto", "mkv", "mp4", "m4v", "webm"])),
            ("Always pass language options", check("handbrake", "force_language_override", False)),
        ), "HandBrake")
        self.fields[("handbrake", "preset_file")].setPlaceholderText("blank = the presets you made in HandBrake")
        for key in ("series_preset_file", "dvd_preset_file"):
            self.fields[("handbrake", key)].setPlaceholderText("blank = same file as the Blu-ray preset")
        self.fields[("handbrake", "output_ext")].setToolTip("auto = each preset's own container "
                                                             "(an MP4 preset makes .mp4)")
        tabs.addTab(page(
            ("Audio languages", langs("languages", "audio", ["dan", "eng"])),
            ("Subtitle languages", langs("languages", "subtitles", ["dan", "eng"])),
            ("Keep untagged tracks", check("languages", "keep_untagged", True)),
            ("Preferred language", line("languages", "preferred", "dan")),
            ("Same-language audio tracks", combo("languages", "duplicate_audio", "all", ["all", "first", "best", "ask"])),
            ("Same-language subtitles", combo("languages", "duplicate_subtitles", "all", ["all", "first", "best", "most", "ask"])),
            ("Keep forced subtitles", check("languages", "keep_forced_subtitles", True)),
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
            ("Remember track choices per show", check("series", "remember_tracks", True)),
        ), "Identify && series")
        tabs.addTab(page(
            ("Movie file name", line("behavior", "naming", "{title} ({year})")),
            ("Delete raw rip after a verified encode", check("behavior", "delete_raw_after_encode", True)),
            ("Eject when done", check("behavior", "eject_when_done", True)),
            ("Sound when a disc is done", check("behavior", "sound_when_done", True)),
            ("Encode while still ripping", check("behavior", "encode_while_ripping", False)),
            ("Check drive every (s)", spin("behavior", "poll_interval_seconds", 5, 1, 600)),
        ), "Behaviour")

        lay = QVBoxLayout(self)
        lay.addWidget(tabs)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _preset_combo(self, sec, file_key, name_key, g, blank_label: str = ""):
        """Editable dropdown listing the presets inside the chosen preset file. With blank_label, the
        first entry shows that text (e.g. "Auto (by disc type)") and is saved as blank."""
        box = QComboBox()
        box.setEditable(True)
        if blank_label:
            box.setProperty("blank_label", blank_label)
        current = str(g(sec, name_key, ""))
        if blank_label and current.strip().lower() in ("", "auto"):
            current = blank_label
        file_edit = self.fields[(sec, file_key)]

        main_edit = self.fields[(sec, "preset_file")]

        def preset_path() -> Path | None:
            # blank DVD/series file = the main preset file; blank main file = HandBrake's own presets
            text = file_edit.text().strip() or main_edit.text().strip()
            if not text:
                return handbrake_gui_presets()
            path = Path(text).expanduser()
            return path if path.is_absolute() else self.path.parent / path

        def refill():
            from discrip.handbrake import _walk
            text = box.currentText() or current
            box.blockSignals(True)
            box.clear()
            path = preset_path()
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                names = [p.get("PresetName", "") for p in _walk(data.get("PresetList", []))]
            except (OSError, ValueError, AttributeError, TypeError):
                names = []
            names = [n for n in names if n]
            if blank_label:
                names = [blank_label] + names             # saved as blank
            box.addItems(names)
            box.setCurrentText(text if text in names or not names else names[0])
            where = "your HandBrake presets" if path == handbrake_gui_presets() else str(path)
            box.setToolTip(f"Presets in {where}" if [n for n in names if n != blank_label]
                           else "Choose a preset file first")
            box.blockSignals(False)

        file_edit.textChanged.connect(refill)
        if main_edit is not file_edit:
            main_edit.textChanged.connect(refill)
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
                if w.property("blank_label") and val.strip() == w.property("blank_label"):
                    val = ""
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
