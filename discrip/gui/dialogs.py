"""Dialogs: title picker, episode review, settings, series session."""

from __future__ import annotations

import json
import tomllib
from html import escape
from pathlib import Path

from PySide6.QtCore import QTime, QTimer, Qt
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import (QApplication, QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QRadioButton, QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem,
                               QTabWidget, QTimeEdit,
                               QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from discrip import series
from discrip.config import ConfigError, handbrake_gui_presets, parse_config, parse_language_codes
from discrip.logsetup import log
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
        from discrip.titlepick import cut_notes
        cuts = cut_notes(candidates)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"<b>DiscRip can't decide on its own:</b> {why}.<br>"
                             "Select the title(s) to rip (Ctrl+click for several)."))
        if cuts:
            ids = ", ".join(str(i) for i in sorted(cuts))
            note = QLabel(f"Titles {ids} are <b>cuts of the same film</b>: they play the same pieces of the disc, "
                          "with scenes added or left out. Select all of them to keep every cut; Jellyfin then "
                          "shows one film with a version menu.")
            note.setWordWrap(True)
            lay.addWidget(note)
        self.table = QTableWidget(len(candidates), len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        for r, c in enumerate(candidates):
            t = c.title
            vals = (str(t.id), fmt_duration(t.duration), str(t.chapters), t.size_human or f"{t.size_bytes / 1e9:.1f} GB",
                    t.source_file, {True: "yes", False: "NO", None: "–"}[c.in_order], ", ".join(c.audio_langs),
                    ", ".join(c.sub_langs), c.db_name, c.skip or cuts.get(t.id, ""))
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


# --------------------------------------------------------------------------- versions of one film

class EditionsDialog(QDialog):
    """A film ripped as several versions: click what each one is (or type a name under "Another
    name…") and its place in Jellyfin's list: 1 is listed first and is the one that plays."""
    OTHER = "Another name…"

    def __init__(self, display: str, titles, suggested: dict[int, str], parent=None):
        from discrip.pipeline import EDITION_CHOICES
        super().__init__(parent)
        self.setWindowTitle("Which version is which?")
        self.titles = titles
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"<b>{display}</b> is ripped as {len(titles)} versions. Pick what each one is.<br>"
                             "<b>Place</b> is the order Jellyfin lists them in: 1 is first and is the one "
                             "that plays when you press Play."))
        grid = QGridLayout()
        for col, head in enumerate(("Title", "Length", "Version", "", "Place")):
            grid.addWidget(QLabel(f"<b>{head}</b>"), 0, col)
        self.rows = []
        for r, t in enumerate(titles, 1):
            combo = QComboBox()
            combo.addItems([*EDITION_CHOICES, self.OTHER])
            text = QLineEdit()
            text.setPlaceholderText("type the version's name")
            start = suggested.get(t.id, "")
            if start in EDITION_CHOICES:
                combo.setCurrentText(start)
            else:
                combo.setCurrentText(self.OTHER)
                text.setText(start)
            text.setEnabled(combo.currentText() == self.OTHER)
            combo.currentTextChanged.connect(lambda v, e=text: (e.setEnabled(v == self.OTHER),
                                                                 e.setFocus() if v == self.OTHER else None,
                                                                 self._update()))
            text.textChanged.connect(self._update)
            place = QSpinBox()
            place.setRange(1, len(titles))
            place.setValue(r)
            grid.addWidget(QLabel(str(t.id)), r, 0)
            grid.addWidget(QLabel(fmt_duration(t.duration)), r, 1)
            grid.addWidget(combo, r, 2)
            grid.addWidget(text, r, 3)
            grid.addWidget(place, r, 4)
            self.rows.append((t, combo, text, place))
        lay.addLayout(grid)
        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)
        self._update()

    def _name(self, combo, text) -> str:
        return text.text().strip() if combo.currentText() == self.OTHER else combo.currentText()

    def _update(self, *_):
        self.bb.button(QDialogButtonBox.Ok).setEnabled(all(self._name(c, e) for _, c, e, _ in self.rows))

    def answer(self) -> dict[int, tuple[str, int]]:
        return {t.id: (self._name(c, e), p.value()) for t, c, e, p in self.rows}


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


class SubtitleLanguageDialog(QDialog):
    """A DVD's subtitle track in your language is empty and the line counts can't tell which other
    track holds it (One Piece: the English subtitles are on the track tagged Japanese). Pick it;
    ▶ VLC shows a moment of each track. Cancel keeps every track as it is tagged."""

    def __init__(self, lang: str, path, candidates, vlc: str | None = None, parent=None):
        super().__init__(parent)
        from discrip import vlcplay
        from discrip.playlist import NONE_OF_THEM
        from discrip.tracks import lang_name
        self.path, self.vlc = Path(path), vlc
        self._play = vlcplay.play_moment          # (tests replace it)
        name = lang_name(lang)
        self.setWindowTitle(f"Which subtitle is the {name} one?")
        lay = QVBoxLayout(self)
        intro = QLabel(f"The subtitle track tagged <b>{name}</b> on this disc is empty. One of these tracks may "
                       f"hold the {name} subtitles under another language tag.<br>"
                       + ("Press ▶ VLC to look at a moment of each track, then pick the " + name + " one."
                          if vlc else "Install VLC (videolan.org) to look at each track first.")
                       + f"<br>The track you pick is tagged {name}; the others keep their tags.")
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.RichText)
        lay.addWidget(intro)
        self.choices: list[tuple[QRadioButton, int]] = []
        grid = QGridLayout()
        for row, s in enumerate(candidates):
            radio = QRadioButton(f"Subtitle {s.number or s.id}: tagged {lang_name(s.lang)}"
                                 + (f", {s.lines} lines" if s.lines >= 0 else ""))
            grid.addWidget(radio, row, 0)
            self.choices.append((radio, s.id))
            if vlc and s.sample is not None:
                play = QPushButton("▶ VLC")
                play.setToolTip(f"Play a moment with subtitle {s.number} in VLC")
                play.clicked.connect(lambda _=False, s=s: self._play(self.vlc, self.path, s.sample, s.number))
                grid.addWidget(play, row, 1)
        none = QRadioButton(f"None of them: they are what they are tagged")
        grid.addWidget(none, len(candidates), 0)
        self.choices.append((none, NONE_OF_THEM))
        lay.addLayout(grid)
        self.choices[0][0].setChecked(True)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Cancel).setToolTip("Keep every track as it is tagged")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def answer(self) -> int:
        return next(tid for radio, tid in self.choices if radio.isChecked())


class TranslateDialog(QDialog):
    """Which subtitle track to translate (English -> Danish or Danish -> English)."""

    def __init__(self, path, found, engine: str, have_ocr: bool, parent=None):
        super().__init__(parent)
        from discrip import subtranslate
        self.setWindowTitle("Translate subtitles")
        lay = QVBoxLayout(self)
        engine_name = "DeepL" if engine == "deepl" else "Google Translate"
        sent = ("It is translated on this PC, and nothing is sent anywhere." if engine == "local" else
                f"Only the subtitle text is sent to {engine_name} (Settings: [translate] engine).")
        intro = QLabel(f"<b>{Path(path).name}</b><br>Pick the subtitle to translate. The translation is added "
                       f"to the file as a new track (not switched on by itself); the others stay as they are.<br>"
                       f"{sent} "
                       "Picture subtitles (DVD/Blu-ray) are first read as text, which can take "
                       "a few minutes. A computer translation may sound a little strange.")
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.RichText)
        lay.addWidget(intro)
        self.choices: list[tuple[QRadioButton, int]] = []
        for t in found:
            pictures = not t.is_text
            text = (f"Subtitle {t.number}: {subtranslate.NAMES[t.lang]} → {subtranslate.NAMES[t.target]}"
                    + (f" ({t.name})" if t.name else "") + (" — pictures" if pictures else ""))
            radio = QRadioButton(text)
            if pictures and not have_ocr:
                radio.setEnabled(False)
                radio.setToolTip("Picture subtitles need Tesseract, which Subtitle Edit brings (Settings > Subtitle Edit)")
            lay.addWidget(radio)
            self.choices.append((radio, t.number))
        first = next((r for r, _ in self.choices if r.isEnabled()), None)
        if first is not None:
            first.setChecked(True)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Translate")
        bb.button(QDialogButtonBox.Ok).setEnabled(first is not None)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def track_number(self) -> int:
        return next(n for radio, n in self.choices if radio.isChecked())


# --------------------------------------------------------------------------- episode review

class CutDialog(QDialog):
    """Another version of an episode: which episode, and what the version is called."""

    def __init__(self, season: int, names: dict[int, str], guess: int | None, parent=None, text: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Another cut of an episode")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel((f"<b>{escape(text)}</b><br>" if text else "")
                             + "Jellyfin 12 shows it as one more version of the episode, to pick when you press play."))
        form = QFormLayout()
        self.episode = QComboBox()
        for n in sorted({*names, *([guess] if guess else [])}):
            self.episode.addItem(f"{n}  {names.get(n, '')}".strip(), n)
        self.episode.setCurrentIndex(max(0, self.episode.findData(guess)))
        form.addRow(f"Episode of season {season}:", self.episode)
        self.version = QComboBox()
        self.version.setEditable(True)
        self.version.addItems(series.CUT_NAMES)
        self.version.setToolTip("Pick one, or type your own name")
        form.addRow("This version is the:", self.version)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def answer(self) -> tuple[int, str]:
        return self.episode.currentData(), self.version.currentText().strip() or series.CUT_NAMES[0]


class ShowPlaceDialog(QDialog):
    """A film that belongs in a show: which show, and when you want to watch it."""

    def __init__(self, cfg, queue, film: str, place=None, parent=None):
        from discrip import showfilm
        super().__init__(parent)
        self.cfg, self.queue = cfg, queue
        self.setWindowTitle("A movie in a show")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        top = QLabel(f"<b>{escape(film)}</b><br>Jellyfin plays it in this place among the episodes, and they keep their "
                     "numbers. The movie is also still under your movies. DiscRip remembers it, and makes the link "
                     "on your server when you press the button in Disc, Movies in shows.")
        top.setWordWrap(True)
        lay.addWidget(top)
        form = QFormLayout()
        self.show_box = QComboBox()
        self.show_box.setEditable(True)
        names = showfilm.shows(cfg, queue)
        self.show_box.addItems(names)
        self.show_box.setCurrentText(place.show if place else self._guess(names, film))
        form.addRow("Show:", self.show_box)
        self.where_box = QComboBox()
        form.addRow("Watch it:", self.where_box)
        self.season, self.episode = QSpinBox(), QSpinBox()        # only for a show DiscRip knows no episodes of
        self.season.setRange(1, 99)
        self.episode.setRange(1, 999)
        self.numbers = QWidget()
        row = QHBoxLayout(self.numbers)
        row.setContentsMargins(0, 0, 0, 0)
        for w in (QLabel("Season"), self.season, QLabel("Episode"), self.episode):
            row.addWidget(w)
        row.addStretch()
        form.addRow("", self.numbers)
        if place:
            self.season.setValue(place.season)
            self.episode.setValue(place.episode)
        self.form = form
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.show_box.currentTextChanged.connect(lambda _: self._fill())
        self._fill()
        if place:
            at = next((i for i in range(self.where_box.count())
                       if self.where_box.itemData(i) in ([place.where, place.season, place.episode], [place.where])), -1)
            if at >= 0:
                self.where_box.setCurrentIndex(at)

    @staticmethod
    def _guess(names, film: str) -> str:
        """The show whose name is most like the film's: the longest one that is in it, or holds it."""
        def key(name):
            return "".join(c for c in name.casefold() if c.isalnum())
        bare = key(film.partition(" (")[0])
        like = [n for n in names if key(n) and (key(n) in bare or bare in key(n))]
        return max(like, key=len) if like and bare else ""

    def _fill(self):
        """What there is to choose from: the start, then each episode, and the end of each season."""
        from discrip import showfilm
        show, box = self.show_box.currentText().strip(), self.where_box
        box.clear()
        eps = showfilm.episodes(self.cfg, self.queue, show) if show else {}
        seasons = sorted({s for s, _ in eps})
        self.form.setRowVisible(self.numbers, bool(show) and not eps)
        if not eps:
            if show:
                box.addItem("After this episode:", [showfilm.AFTER])
                box.addItem("Last in this season:", [showfilm.SEASON])
                box.addItem("First, before everything else", [showfilm.START])
            return
        box.addItem("First, before everything else", [showfilm.START, seasons[0], 1])
        for s in seasons:
            for (season, n), name in eps.items():
                if season == s:
                    box.addItem(f"After {name}", [showfilm.AFTER, s, n])
            box.addItem(f"Last in season {s}" + (" (the end of the show)" if s == seasons[-1] else ""),
                        [showfilm.SEASON, s, 1])

    def _ok(self):
        if self.answer() is None:
            QMessageBox.warning(self, "A movie in a show", "Choose the show the movie belongs in.")
            return
        self.accept()

    def answer(self):
        from discrip import showfilm
        show, at = self.show_box.currentText().strip(), self.where_box.currentData()
        if not show or not at:
            return None
        if len(at) == 1:                                          # typed by you
            where = at[0]
            at = [where, 1 if where == showfilm.START else self.season.value(),
                  self.episode.value() if where == showfilm.AFTER else 1]
        return showfilm.Place(show, *at)


class EpisodeReviewDialog(QDialog):
    """Drag rows to reorder, tick/untick, edit episode numbers and titles. Edits `plans` in place."""

    COL_RIP, COL_EP, COL_TITLE, COL_NAME, COL_LEN, COL_PL, COL_NOTE = range(7)

    def __init__(self, plans, show: str, naming: str, first_episode: int, session=None, parent=None,
                 state_dir=None):
        super().__init__(parent)
        self.plans, self.show_name, self.naming, self.session = plans, show, naming, session
        self.setWindowTitle(f"Review episodes — {show}")
        self.resize(1280 if getattr(session, "episode_titles", None) or getattr(session, "episode_runtimes", None)
                    else 1000, 520)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Tick the titles to rip, drag rows into episode order, double-click a number or a "
                             "title to edit it: type <b>11</b> for one episode, <b>1-2</b> for a file holding two. "
                             "Changing a number changes only that row. <i>Renumber</i> numbers the ticked "
                             "episodes in list order."))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Rip", "Episode", "Episode title", "File name", "Length", "Playlist", "Note"])
        self.tree.setRootIsDecorated(False)
        self.tree.setDragDropMode(QAbstractItemView.InternalMove)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.itemChanged.connect(self._item_changed)
        side = QHBoxLayout()
        side.addWidget(self.tree, 3)
        self.season_list = self._season_list()
        if self.season_list is not None:
            side.addWidget(self.season_list, 1)
        lay.addLayout(side)
        row = QHBoxLayout()
        row.addWidget(QLabel("First episode:"))
        self.first = QSpinBox()
        self.first.setRange(0, 9999)
        self.first.setValue(series.first_number(plans, first_episode))
        row.addWidget(self.first)
        btn = QPushButton("Renumber in list order")
        btn.clicked.connect(self._renumber)
        row.addWidget(btn)
        self.one_btn = QPushButton("One episode?")
        self.one_btn.setToolTip("Select two rows (Ctrl+click): are they one episode between them? By their lengths "
                                "against the disc's other episodes and TMDB's, and where they are on the disc")
        self.one_btn.clicked.connect(self._one_episode)
        self.one_btn.setEnabled(False)
        self.tree.itemSelectionChanged.connect(
            lambda: self.one_btn.setEnabled(len(self.tree.selectedItems()) == 2))
        row.addWidget(self.one_btn)
        self.check_btn = QPushButton("Double check")
        self.check_btn.setToolTip("Not sure? Checks every ticked title's length against the season's list, whether a "
                                  "title that was left out fits better, and its sound and subtitle tracks. "
                                  "It changes nothing")
        self.check_btn.clicked.connect(self._double_check)
        row.addWidget(self.check_btn)
        self.split_btn = QPushButton("Split into")
        self.split_btn.setToolTip("IMDb or TMDB count this title as more than one episode? Select it, set how many "
                                  "(2 to 10) and press this: it is ripped once and cut into that many episode files "
                                  "at the chapter marks nearest the even cuts. Press it again on any part to undo. "
                                  "(Typing 1-2 as its number instead keeps it one file holding both.)")
        self.split_btn.clicked.connect(self._split)
        self.split_btn.setEnabled(False)
        self.split_count = QSpinBox()
        self.split_count.setRange(2, series.MAX_SPLIT)
        self.split_count.setValue(2)
        self.split_count.setSuffix(" episodes")
        self.split_count.setToolTip("How many episodes the title becomes (at most one per chapter on it)")
        self.split_count.setEnabled(False)
        self.tree.itemSelectionChanged.connect(self._split_state)
        row.addWidget(self.split_btn)
        row.addWidget(self.split_count)
        row.addStretch()
        lay.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Not an episode?"))
        self.extra_btn = QPushButton("Extra of this season")
        self.extra_btn.setToolTip("Select a title that isn't an episode but a bonus feature, and press this. It goes in "
                                  "the season's Extras folder, and the episodes after it move down a number. Type its "
                                  "name, or keep the one it gets")
        self.extra_btn.clicked.connect(lambda: self._mark_extra())
        row.addWidget(self.extra_btn)
        self.show_extra_btn = QPushButton("Extra of the whole show")
        self.show_extra_btn.setToolTip("The same, but it goes in the show's own Extras folder: Jellyfin shows it with the "
                                       "show itself, not with one season. Also changes an extra of this season into one")
        self.show_extra_btn.clicked.connect(lambda: self._mark_extra(True))
        row.addWidget(self.show_extra_btn)
        self.cut_btn = QPushButton("Another cut of an episode…")
        self.cut_btn.setToolTip("Select a title that is an alternative ending or a longer version of an episode, and "
                                "press this. It gets that episode's number and name, with the version after it")
        self.cut_btn.clicked.connect(self._mark_cut)
        row.addWidget(self.cut_btn)
        self.unmark_btn = QPushButton("Undo")
        self.unmark_btn.setToolTip("Make it what it was before")
        self.unmark_btn.clicked.connect(self._unmark)
        row.addWidget(self.unmark_btn)
        self.tree.itemSelectionChanged.connect(self._mark_state)
        self._mark_state()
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
        self._sizes = None
        if state_dir is not None:
            from discrip.gui.resizing import DialogSizes
            headers = {"episodes": self.tree.header()}
            if self.season_list is not None:
                headers["season"] = self.season_list.header()
            self._sizes = DialogSizes(self, "review" if self.season_list is None else "review with list", state_dir,
                                      headers)

    def _season_list(self):
        """TMDB's (or IMDb's) list of the season, beside the disc's own: the names and lengths to compare
        with. None when it isn't known."""
        names = dict(getattr(self.session, "episode_titles", None) or {})
        minutes = list(getattr(self.session, "episode_runtimes", None) or [])
        count = max([len(minutes), *(int(n) for n in names if str(n).isdigit())], default=0)
        if not count:
            return None
        box = QTreeWidget()
        box.setHeaderLabels([f"Season {self.session.season}", "Episode", "Length"])
        box.setToolTip("Every episode of the season. The ones in bold are on this disc, as numbered to the left")
        box.setRootIsDecorated(False)
        box.setSelectionMode(QAbstractItemView.NoSelection)
        box.setFocusPolicy(Qt.NoFocus)
        for n in range(1, count + 1):
            m = minutes[n - 1] if n <= len(minutes) else 0
            box.addTopLevelItem(QTreeWidgetItem([str(n), names.get(str(n), ""), f"{m} min" if m else ""]))
        box.setMinimumWidth(240)
        box.resizeColumnToContents(0)
        box.setColumnWidth(1, 170)
        return box

    def _mark_season(self):
        """Bold in the season's list: the episodes this disc's ticked titles are numbered as."""
        if self.season_list is None:
            return
        here = {n for p in self.plans if p.include and p.kind == "episode" and p.season == self.session.season
                for n in p.numbers}
        first = None
        for i in range(self.season_list.topLevelItemCount()):
            it = self.season_list.topLevelItem(i)
            font = it.font(0)
            font.setBold(i + 1 in here)
            for c in range(3):
                it.setFont(c, font)
            if first is None and i + 1 in here:
                first = it
        if first is not None and here != getattr(self, "_marked", None):
            self.season_list.scrollToItem(first, QAbstractItemView.PositionAtTop)
        self._marked = here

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
            it.setText(self.COL_EP, p.kind if p.kind in ("extra", "film") else series.episode_text(p))
            it.setText(self.COL_TITLE, p.episode_title)
            it.setText(self.COL_LEN, fmt_duration(p.title.duration))
            it.setText(self.COL_PL, p.title.source_file)
            it.setText(self.COL_NOTE, p.note)
            it.setToolTip(self.COL_NOTE, p.note)
            if p.kind == "film" and getattr(p, "looked_up", False):   # found: you confirm it; none: you type it
                it.setForeground(self.COL_NOTE, QColor("#2e8b57" if p.suggested else "#d35400"))
            self.tree.addTopLevelItem(it)
        self._filling = False
        self._refresh_names()
        if getattr(self, "_sizes", None) and self._sizes.kept:
            return                                       # your own column widths stay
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
            nums = series.parse_episode(ep)
            if nums is not None:
                if ep != series.episode_text(p) or p.kind != "episode":    # changed by you: this row only
                    series.set_episode([p], p.title.id, *nums)
                    p.include = it.checkState(self.COL_RIP) == Qt.Checked
            elif ep == "" and p.kind == "episode":
                p.episode, p.episode_last = None, None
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
            if item.checkState(column) == Qt.Checked and p.kind == "extra" and p.note.startswith("possible episode"):
                p.kind, p.note, p.include = "episode", "added by you", True    # numbered in its place
                QTimer.singleShot(0, self._renumber)       # not while the tree is sending this signal
                return
            if item.checkState(column) == Qt.Checked and p.kind == "extra" and p.note.startswith("skipped"):
                p.kind, p.note = "episode", "added by you"
        self._read_back()
        self._refresh_names()

    def _one_episode(self):
        items = sorted(self.tree.selectedItems(), key=self.tree.indexOfTopLevelItem)
        if len(items) != 2:
            return
        a, b = (it.data(0, Qt.UserRole) for it in items)
        runtimes = list(getattr(self.session, "episode_runtimes", None) or [])
        verdict, why = series.one_episode(a, b, self.plans, runtimes)
        QMessageBox.information(self, "One episode?", why)

    def _double_check(self):
        from discrip import doublecheck
        self._read_back()
        r = doublecheck.check(self.plans, getattr(self.session, "episode_runtimes", None) or [],
                              getattr(self.session, "season", None))
        box = QMessageBox(self)
        box.setWindowTitle("Double check")
        box.setIcon(QMessageBox.Warning if r.verdict == doublecheck.LOOK else QMessageBox.Information)
        box.setTextFormat(Qt.RichText)
        box.setText(doublecheck.html(r))
        box.exec()

    def _selected_plan(self):
        items = self.tree.selectedItems()
        return items[0].data(0, Qt.UserRole) if len(items) == 1 else None

    def _split_state(self):
        p = self._selected_plan()
        undo = p is not None and getattr(p, "split_from", None) is not None
        most = series.split_most(p) if p is not None and not undo else 0
        self.split_btn.setText("Undo split" if undo else "Split into")
        self.split_btn.setEnabled(undo or most >= 2)
        self.split_count.setEnabled(most >= 2)
        self.split_count.setMaximum(max(most, 2))
        self.split_count.setVisible(not undo)

    def _split(self):
        p = self._selected_plan()
        if p is None:
            return
        self._read_back()
        if getattr(p, "split_from", None) is not None:
            series.undo_split(self.plans, p)
        elif series.can_split(p, self.split_count.value()):
            series.split_plan(self.plans, p, self.split_count.value())
        self._fill()
        self._split_state()

    def _picked_plans(self) -> list:
        return [it.data(0, Qt.UserRole) for it in sorted(self.tree.selectedItems(), key=self.tree.indexOfTopLevelItem)]

    def _mark_state(self):
        picked = self._picked_plans()
        free = [p for p in picked if getattr(p, "was", None) is None or p.kind == "extra"]
        self.extra_btn.setEnabled(any(getattr(p, "was", None) is None or p.whole_show for p in free))
        self.show_extra_btn.setEnabled(any(getattr(p, "was", None) is None or not p.whole_show for p in free))
        self.cut_btn.setEnabled(len(picked) == 1 and getattr(picked[0], "was", None) is None)
        self.unmark_btn.setVisible(any(getattr(p, "was", None) is not None for p in picked))

    def _show_marked(self, picked):
        """The list again after a mark, with the same titles selected."""
        self._fill()
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            it.setSelected(any(it.data(0, Qt.UserRole) is p for p in picked))
        self._mark_state()

    def _mark_extra(self, whole_show: bool = False):
        self._read_back()
        picked = [p for p in self._picked_plans() if getattr(p, "was", None) is None or p.kind == "extra"]
        for p in picked:
            series.mark_extra(self.plans, p, whole_show)
        self._show_marked(picked)
        if len(picked) == 1:                             # its name is ready to type over
            it = self.tree.topLevelItem(self.plans.index(picked[0]))
            self.tree.setCurrentItem(it, self.COL_TITLE)
            self.tree.editItem(it, self.COL_TITLE)

    def _mark_cut(self):
        self._read_back()
        picked = self._picked_plans()
        if len(picked) != 1:
            return
        p = picked[0]
        known = dict(getattr(self.session, "episode_titles", None) or {})
        if getattr(self.session, "season", p.season) != p.season:
            known = {}
        names = {int(n): t for n, t in known.items() if str(n).isdigit()}
        for q in series.included_episodes(self.plans):
            if q is not p and q.season == p.season:
                names.update({n: q.episode_title or names.get(n, "") for n in q.numbers})
        of = series.likely_cut_of(self.plans, p)
        d = CutDialog(p.season, names, of.episode if of else p.episode or 1, self,
                      f"{p.title.source_file or 'Title ' + str(p.title.id)}, {fmt_duration(p.title.duration)}")
        if d.exec() != QDialog.Accepted:
            return
        series.mark_cut(self.plans, p, *d.answer(), known)
        self._show_marked(picked)

    def _unmark(self):
        self._read_back()
        picked = self._picked_plans()
        for p in reversed(picked):
            series.undo_mark(self.plans, p)
        self._show_marked(picked)

    def _renumber(self):
        self._read_back()
        series.renumber(self.plans, self.first.value())
        self._fill()

    def _refresh_names(self):
        self._filling = True
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            p = it.data(0, Qt.UserRole)
            if p.kind in ("episode", "cut") and p.episode is not None:
                it.setText(self.COL_NAME, series.episode_name(self.naming, self.show_name, p.season, p.episode,
                                                             p.episode_title, p.episode_last))
            else:
                where = "Extras" if p.whole_show else f"Season {p.season:02d}/Extras"
                it.setText(self.COL_NAME, f"{where}/{p.episode_title}" if p.kind == "extra" and p.include
                           and p.episode_title else "")
        self._filling = False
        self._mark_season()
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

class AddFilesDialog(QDialog):
    """Files to put in the encode queue: movie or episode, the name, and which preset (disc type)."""
    KINDS = [("Movie", "movie"), ("Episode", "episode"), ("Movie in a show", "showfilm")]
    DISCS = [("Blu-ray", "bluray"), ("DVD", "dvd")]

    def __init__(self, entries, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add files to encode")
        self.resize(900, 420)
        self.entries = list(entries)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Check the names: a movie becomes <i>Name (Year)</i> in your movie folder, an episode "
                             "<i>Show - S01E02 - Title</i> in your TV folder (the file is named like your other "
                             "episodes). DVD uses your DVD preset.<br>A movie you want to watch as part of a show: "
                             "pick <i>Movie in a show</i>, and say where."))
        self.table = QTableWidget(len(self.entries), 5)
        self.table.setHorizontalHeaderLabels(["File", "Type", "Name", "Disc", "Where in the show"])
        self.table.setColumnWidth(1, 130)
        self.table.setColumnWidth(4, 260)
        self.table.setColumnHidden(4, True)
        self.places, self.place_btns = [e.place for e in self.entries], []
        self.table.verticalHeader().hide()
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        self.kind_boxes, self.name_edits, self.disc_boxes = [], [], []
        for r, e in enumerate(self.entries):
            item = QTableWidgetItem(e.path.name)
            item.setToolTip(str(e.path))
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(r, 0, item)
            kind = QComboBox()
            for text, key in self.KINDS:
                kind.addItem(text, key)
            kind.setCurrentIndex([k for _, k in self.KINDS].index(e.kind))
            self.table.setCellWidget(r, 1, kind)
            name = QLineEdit(e.name)
            self.table.setCellWidget(r, 2, name)
            disc = QComboBox()
            for text, key in self.DISCS:
                disc.addItem(text, key)
            disc.setCurrentIndex([k for _, k in self.DISCS].index(e.disc))
            self.table.setCellWidget(r, 3, disc)
            self.kind_boxes.append(kind)
            self.name_edits.append(name)
            self.disc_boxes.append(disc)
            where = QPushButton("Choose…")
            where.clicked.connect(lambda _=False, r=r: self._choose_place(r))
            self.table.setCellWidget(r, 4, where)
            self.place_btns.append(where)
            kind.currentIndexChanged.connect(lambda _: self._show_places())
            kind.activated.connect(lambda _, r=r: self._kind_picked(r))
        lay.addWidget(self.table)
        self.delete_box = QCheckBox("Delete the original files after a verified encode")
        lay.addWidget(self.delete_box)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(f"Add {len(self.entries)} to the queue")
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _show_places(self):
        on = [k.currentData() == "showfilm" for k in self.kind_boxes]
        self.table.setColumnHidden(4, not any(on))
        for btn, shown, place in zip(self.place_btns, on, self.places):
            btn.setVisible(shown)
            btn.setText(place.text()[:1].upper() + place.text()[1:] if place else "Choose…")
            btn.setToolTip(btn.text())

    def _kind_picked(self, r: int):
        if self.kind_boxes[r].currentData() == "showfilm" and self.places[r] is None:
            self._choose_place(r)

    def _choose_place(self, r: int):
        main = self.parent()
        d = ShowPlaceDialog(main.cfg, main.queue, self.name_edits[r].text().strip(), self.places[r], self)
        if d.exec() == QDialog.Accepted:
            self.places[r] = d.answer()
        self._show_places()

    def values(self):
        from discrip.addfiles import FileEntry
        return [FileEntry(e.path, k.currentData(), n.text().strip(), d.currentData(),
                          p if k.currentData() == "showfilm" else None)
                for e, k, n, d, p in zip(self.entries, self.kind_boxes, self.name_edits, self.disc_boxes, self.places)]

    def _ok(self):
        from discrip.addfiles import NAMED_EPISODE_RE
        bad = [e.path.name for e in self.values()
               if not e.name or (e.kind == "episode" and not NAMED_EPISODE_RE.match(e.name))]
        if bad:
            QMessageBox.warning(self, "Add files", "These need a name (an episode like "
                                "\"Show - S01E02 - Title\"):\n" + "\n".join(bad))
            return
        nowhere = [e.path.name for e in self.values() if e.kind == "showfilm" and e.place is None]
        if nowhere:
            QMessageBox.warning(self, "Add files", "Choose where in the show these go:\n" + "\n".join(nowhere))
            return
        self.accept()


class RipLaterDialog(QDialog):
    """Start a rip at a clock time, or after a wait of 1-24 hours."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Start the rip later")
        form = QFormLayout(self)
        self.at_radio = QRadioButton("At")
        self.in_radio = QRadioButton("In")
        self.at_radio.setChecked(True)
        self.at_edit = QTimeEdit(QTime.currentTime().addSecs(3600))
        self.at_edit.setDisplayFormat("HH:mm")
        self.in_spin = QSpinBox()
        self.in_spin.setRange(1, 24)
        self.in_spin.setValue(1)
        self.in_spin.setSuffix(" hours")
        self.at_edit.editingFinished.connect(lambda: self.at_radio.setChecked(True))
        self.in_spin.valueChanged.connect(lambda _: self.in_radio.setChecked(True))
        form.addRow(QLabel("The rip starts by itself then (or as soon as DiscRip is free)."))
        form.addRow(self.at_radio, self.at_edit)
        form.addRow(self.in_radio, self.in_spin)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Start later")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def target(self, now=None):
        from datetime import datetime, timedelta
        from discrip.delay import at_time
        now = now or datetime.now()
        if self.at_radio.isChecked():
            return at_time(self.at_edit.time().toString("HH:mm"), now)
        return now + timedelta(hours=self.in_spin.value())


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

    def for_disc(self, first: int, why: str = "") -> None:
        """Asked by a rip: a new series, all in one question."""
        self.setWindowTitle("A new series")
        form = self.layout()
        form.labelForField(self.episode).setText("First episode on this disc")
        self.episode.setSpecialValueText("")
        self.episode.setValue(first)
        form.setRowVisible(self.year, False)
        if why:
            note = QLabel(why)
            note.setWordWrap(True)
            form.insertRow(3, note)
        form.itemAt(form.rowCount() - 1, QFormLayout.SpanningRole).widget().button(QDialogButtonBox.Ok).setText("Rip")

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

    COLUMNS = 2           # languages side by side, each: name, Audio, Subtitles

    def __init__(self, always: list[str], chosen: list[str], parent=None, intro: str = "", offered=None):
        """offered: [(code, has audio, has subtitles)] from the disc: only those languages are shown,
        and a box the disc has nothing for is greyed out (the "sure you don't want…?" question)."""
        from discrip.config import split_extra
        super().__init__(parent)
        self.setWindowTitle("Keep another language?" if offered is not None else "Extra language for the next rip")
        lay = QVBoxLayout(self)
        intro = QLabel(intro.replace("\n", "<br>") if intro else
                       f"Always kept: <b>{', '.join(always) or 'none'}</b>.<br>"
                       "Tick what this disc should <b>also</b> keep: the language's audio, its "
                       "subtitles, or both. This is for the next rip only; afterwards it goes back "
                       "to normal.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        audio, subs = split_extra(chosen)
        grid = QGridLayout()
        for col in range(self.COLUMNS):
            grid.addWidget(QLabel("<b>Audio</b>"), 0, col * 4 + 1)
            grid.addWidget(QLabel("<b>Subtitles</b>"), 0, col * 4 + 2)
        self.audio_boxes: dict[str, QCheckBox] = {}
        self.sub_boxes: dict[str, QCheckBox] = {}
        from discrip.tracks import lang_name
        has = {c: (a, s) for c, a, s in offered} if offered is not None else {}
        shown = [(c, lang_name(c)) for c in has] if offered is not None else \
            [(c, n) for c, n in COMMON_LANGUAGES if c not in always]
        for i, (code, name) in enumerate(shown):
            row, col = 1 + i // self.COLUMNS, (i % self.COLUMNS) * 4
            a, s = QCheckBox(), QCheckBox()
            a.setToolTip(f"Keep {name} audio"), s.setToolTip(f"Keep {name} subtitles")
            a.setChecked(code in audio)
            s.setChecked(code in subs)
            if code in has:                                # only what the disc has can be kept
                a.setEnabled(has[code][0]), s.setEnabled(has[code][1])
                if not has[code][1]:
                    s.setToolTip(f"The disc has no {name} subtitles")
            self.audio_boxes[code], self.sub_boxes[code] = a, s
            grid.addWidget(QLabel(f"{name} ({code})"), row, col)
            grid.addWidget(a, row, col + 1, Qt.AlignHCenter)
            grid.addWidget(s, row, col + 2, Qt.AlignHCenter)
            if col == 0:
                grid.setColumnMinimumWidth(3, 24)          # gap between the two halves
        lay.addLayout(grid)
        others = [c for c in chosen if c.partition("/")[0] not in self.audio_boxes]
        self.other = QLineEdit(", ".join(c.partition("/")[0] for c in others))
        self.other.setPlaceholderText("other 3-letter codes, e.g. hun, cze (audio and subtitles)")
        form = QFormLayout()
        form.addRow("Other", self.other)
        if offered is None:                                # the disc's own languages: nothing else to type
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
        for box in [*self.audio_boxes.values(), *self.sub_boxes.values()]:
            box.setChecked(False)
        self.other.clear()

    def _ok(self):
        if self.values() is not None:
            self.accept()

    def values(self) -> list[str] | None:
        """The chosen entries ("jpn" both, "jpn/a" audio only, "jpn/s" subtitles only), or None (with
        a message shown) if 'Other' has something that isn't a code."""
        codes, bad = parse_language_codes(self.other.text())
        if bad:
            self.error.setText(f"Not a 3-letter language code: {', '.join(bad)}")
            return None
        picked = []
        for code in self.audio_boxes:
            a, s = self.audio_boxes[code].isChecked(), self.sub_boxes[code].isChecked()
            if a or s:
                picked.append(code if a and s else f"{code}/{'a' if a else 's'}")
        return list(dict.fromkeys(c for c in picked + codes if c not in self._always))


# --------------------------------------------------------------------------- check subtitles

class SubtitleCheckDialog(QDialog):
    """Every subtitle track of a file side by side, like HandBrake's preview: line counts and the
    same moments of each track as pictures. Tick the track(s) to keep.

    mode "queue": a rip waiting to be encoded -> the pick is used for that disc's encodes.
    mode "file":  a finished file -> the other subtitle tracks are removed from it."""

    SAMPLE_WIDTH = 380

    def __init__(self, path, reports, moments, mode: str = "file", parent=None, audio=None, vlc: str | None = None,
                 read_as: dict | None = None):
        super().__init__(parent)
        from discrip import subcheck, vlcplay
        self.reports, self.path, self.vlc = reports, Path(path), vlc
        self._play = vlcplay.play_moment          # (tests replace these two)
        self._play_whole = vlcplay.play_file
        self.play_buttons: list[tuple] = []        # (button, moment, subtitle number)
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
        row = QHBoxLayout()
        self.audio_box = QComboBox()
        for n, lang, name in audio or []:
            self.audio_box.addItem(f"Audio {n}: {lang}" + (f" ({name})" if name else ""), n)
        english = next((i for i, (_, lang, _) in enumerate(audio or []) if lang in ("eng", "en")), 0)
        self.audio_box.setCurrentIndex(english)
        if vlc:
            row.addWidget(QLabel("<b>Watch a moment in VLC</b> (▶ under each sample) with"))
            row.addWidget(self.audio_box)
            self.whole_btn = QPushButton("▶ Open the whole file in VLC")
            self.whole_btn.setToolTip("Play it from the start with the first ticked subtitle; you can jump around")
            self.whole_btn.clicked.connect(self.play_whole)
            row.addWidget(self.whole_btn)
        else:
            row.addWidget(QLabel("Install VLC (videolan.org) to watch each moment with sound."))
        row.addStretch()
        lay.addLayout(row)
        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        busiest = max(reports, key=lambda r: r.lines) if reports else None
        self.boxes: list[QCheckBox] = []
        self.lang_boxes: list[QComboBox] = []        # "really is": fix a wrong language tag (not for a disc sample)
        from discrip import sublang
        from discrip.tracks import lang_name
        from discrip.verify import norm_lang
        read_as = read_as or {}
        for c, r in enumerate(reports, 1):
            g = read_as.get(r.number)
            reads = ""
            suggest = None
            if g is not None and g.lang == sublang.NOT_LATIN:
                reads = "<br>reads as: not Latin letters (Japanese, Chinese …)"
            elif g is not None and g.lang:
                reads = f"<br>reads as <b>{lang_name(g.lang)}</b>"
                if g.lang != norm_lang(r.language):
                    reads = f"<br><b style='color:#c62828'>reads as {lang_name(g.lang)}</b>"
                    suggest = g.lang
            box = QCheckBox(f"Subtitle {r.number}" + (f"  ({r.language})" if r.language else ""))
            box.setChecked(r is busiest)
            self.boxes.append(box)
            grid.addWidget(box, 0, c)
            info = QLabel(f"<b>{r.lines}</b> lines, {r.on_screen / 60:.1f} min on screen"
                          + (f"<br>{r.name}" if r.name else "") + ("<br>forced" if r.forced else "") + reads)
            info.setTextFormat(Qt.RichText)
            if mode == "disc":
                grid.addWidget(info, 1, c)
            else:
                cell = QWidget()
                cl = QVBoxLayout(cell)
                cl.setContentsMargins(0, 0, 0, 0)
                cl.addWidget(info)
                cl.addWidget(self._language_box(r.language, suggest))
                grid.addWidget(cell, 1, c)
        for i, t in enumerate(moments, 2):
            grid.addWidget(QLabel(subcheck._clock(t)), i, 0, Qt.AlignTop)
            for c, r in enumerate(reports, 1):
                holder = QWidget()
                cell_lay = QVBoxLayout(holder)
                cell_lay.setContentsMargins(0, 0, 0, 0)
                cell = QLabel()
                cell.setMinimumWidth(self.SAMPLE_WIDTH)
                cell_lay.addWidget(cell)
                if vlc:
                    play = QPushButton("▶ VLC")
                    play.setToolTip(f"Play this moment in VLC with subtitle {r.number}")
                    play.setMaximumWidth(80)
                    play.clicked.connect(lambda _=False, t=t, n=r.number: self.play(t, n))
                    cell_lay.addWidget(play)
                    self.play_buttons.append((play, t, r.number))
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
                grid.addWidget(holder, i, c)
        scroll = QScrollArea()
        scroll.setWidget(grid_host)
        scroll.setWidgetResizable(True)
        lay.addWidget(scroll, 1)
        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.button(QDialogButtonBox.Ok).setText(
            {"queue": "Use for this disc's encodes", "disc": "Use for the next rip"}.get(
                mode, "Keep only the ticked tracks in the file"))
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        for box in self.boxes:
            box.toggled.connect(self._update_ok)
        lay.addWidget(self.bb)
        self._update_ok()

    def _language_box(self, tagged: str, suggest: str | None = None) -> QWidget:
        from discrip.tracks import _LANG_NAMES, lang_name
        from discrip.verify import norm_lang
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(QLabel("Really:"))
        box = QComboBox()
        box.setToolTip("When the text is in another language than the tag says (tagged Japanese, but it is "
                       "English), pick the right one: the track is re-tagged")
        tagged = norm_lang(tagged) if tagged not in ("", "und") else "und"
        box.addItem(f"as tagged ({lang_name(tagged)})", tagged)
        for code in sorted((c for c in _LANG_NAMES if c and c != tagged), key=lang_name):
            box.addItem(lang_name(code), code)
        if suggest and box.findData(suggest) < 0:
            box.addItem(lang_name(suggest), suggest)
        if suggest:
            box.setCurrentIndex(box.findData(suggest))      # the text says so: you only confirm it
        rl.addWidget(box, 1)
        self.lang_boxes.append(box)
        box.currentIndexChanged.connect(self._update_ok)
        return row

    def languages(self) -> dict[int, str]:
        """{subtitle number: language} for the tracks whose tag you corrected."""
        return {r.number: box.currentData() for r, box in zip(self.reports, self.lang_boxes) if box.currentIndex() > 0}

    def _update_ok(self):
        self.bb.button(QDialogButtonBox.Ok).setEnabled(bool(self.picks()))

    def play_whole(self):
        """The whole file in VLC with the first ticked subtitle (or the first track)."""
        if not self.vlc:
            return
        number = (self.picks() or [self.reports[0].number])[0]
        r = next((r for r in self.reports if r.number == number), None)
        in_file = r.play_number if r is not None and r.play_number else number
        self._play_whole(self.vlc, self.path, in_file, self.audio_box.currentData())

    def play(self, moment: float, subtitle: int):
        """The moment in VLC (from a little before it), with this subtitle and the chosen audio."""
        if self.vlc:
            r = next((r for r in self.reports if r.number == subtitle), None)
            in_file = r.play_number if r is not None and r.play_number else subtitle
            self._play(self.vlc, self.path, moment, in_file, self.audio_box.currentData())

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


def to_clipboard(text: str) -> bool:
    """Copied, and really there: another program can be holding the clipboard."""
    board = QApplication.clipboard()
    board.setText(text)
    return board.text().splitlines() == text.splitlines()


NOT_CUT = "Not cut: another program is using the clipboard. Nothing was removed; try again."


class NotesDialog(QDialog):
    """A little notepad for mistakes you spot while DiscRip works ("E04 is really Shindig"), to fix
    later. Saved by itself to notes.txt in DiscRip's data folder as you type; stays open beside the
    window. **Note the disc** puts the time and the disc that's in on a new line; **Copy all** copies
    every line, to paste to Claude; **Cut** copies them and empties the notes, and **Put back** undoes a cut.
    `changed(text)` is called at every change."""

    def __init__(self, path: Path, disc_text=None, parent=None, changed=None):
        from PySide6.QtWidgets import QPlainTextEdit
        super().__init__(parent)
        self.setWindowTitle("Notes")
        self.setModal(False)
        self.resize(460, 360)
        self.path = Path(path)
        self._disc_text = disc_text or (lambda: "")
        self._changed = changed or (lambda text: None)
        lay = QVBoxLayout(self)
        hint = QLabel("Write down anything that looks wrong, so you can fix it later. It is saved as you type.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: palette(placeholder-text);")
        lay.addWidget(hint)
        self.edit = QPlainTextEdit()
        try:
            self.edit.setPlainText(self.path.read_text(encoding="utf-8"))
        except OSError:
            pass
        self.edit.moveCursor(self.edit.textCursor().MoveOperation.End)
        lay.addWidget(self.edit, 1)
        row = QHBoxLayout()
        stamp = QPushButton("Note the disc")
        stamp.setToolTip("A new line with the time and the disc that's in the drive")
        stamp.clicked.connect(self.stamp)
        row.addWidget(stamp)
        self.copy_btn = QPushButton("Copy all")
        self.copy_btn.setToolTip("Copies everything written here, so you can paste it to Claude")
        self.copy_btn.clicked.connect(self.copy_all)
        self.copy_btn.setEnabled(bool(self.edit.toPlainText().strip()))
        row.addWidget(self.copy_btn)
        self.cut_btn = QPushButton("Cut")
        self.cut_btn.setToolTip("Copies everything written here, so you can paste it to Claude, and empties the "
                                "notes. Put back brings it back.")
        self.cut_btn.clicked.connect(self.cut_all)
        self.cut_btn.setEnabled(self.copy_btn.isEnabled())
        row.addWidget(self.cut_btn)
        self.back_btn = QPushButton("Put back")
        self.back_btn.clicked.connect(self.put_back)
        row.addWidget(self.back_btn)
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        row.addWidget(close)
        self.saved = QLabel("")
        self.saved.setStyleSheet("color: palette(placeholder-text);")
        self.saved.setWordWrap(True)
        lay.addWidget(self.saved)
        lay.addLayout(row)
        self._show_back()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(800)                      # saved a moment after you stop typing
        self._timer.timeout.connect(self.save)
        self.edit.textChanged.connect(self._timer.start)
        self.edit.textChanged.connect(self._text_changed)

    def _text_changed(self):
        text = self.edit.toPlainText()
        self.copy_btn.setText("Copy all")                 # what was copied is no longer all of it
        self.copy_btn.setEnabled(bool(text.strip()))
        self.cut_btn.setEnabled(bool(text.strip()))
        self._changed(text)

    def copy_all(self):
        """All the notes on the clipboard, however long; the button says so until you type again."""
        QApplication.clipboard().setText(self.edit.toPlainText())
        self.copy_btn.setText("Copied")

    def _show_back(self):
        """Put back is there while there is a cut to put back."""
        from discrip import cutnotes
        cut = cutnotes.last(self.path.parent)
        self.back_btn.setVisible(cut is not None)
        if cut:
            start = " ".join(cut["text"].split())
            self.back_btn.setToolTip(f"Puts what you cut {cut.get('when', '')} back in the notes: "
                                     f"{start[:80]}{'…' if len(start) > 80 else ''}")

    def _replace(self, text: str):
        """All of the text changed in one step that Ctrl+Z undoes, and saved at once."""
        c = self.edit.textCursor()
        c.select(c.SelectionType.Document)
        c.insertText(text)
        self._timer.stop()
        return self.save()

    def cut_all(self):
        """Everything on the clipboard and out of the notes. They are emptied only once the text is on the
        clipboard and also kept in notes_cut.json."""
        from discrip import cutnotes
        text = self.edit.toPlainText()
        if not text.strip():
            return
        if not to_clipboard(text):
            self.saved.setText(NOT_CUT)
            return
        try:
            cutnotes.add(self.path.parent, text)
        except (OSError, ValueError) as exc:
            self.saved.setText(f"Copied, but not removed from here, because a spare copy couldn't be saved: {exc}")
            return
        if self._replace(""):
            self.saved.setText("Cut. Paste it to Claude with Ctrl+V. Put back brings it back here.")
        self._show_back()

    def put_back(self):
        """The newest cut in the notes again, above what was written since; once more: the one before it."""
        from discrip import cutnotes
        cut = cutnotes.last(self.path.parent)
        if cut is None:
            return
        since = self.edit.toPlainText()
        back = cut["text"]
        if since.strip():
            back += ("" if back.endswith("\n") else "\n") + since
        if not self._replace(back):
            return                                        # not saved: the cut is kept
        try:
            cutnotes.drop_last(self.path.parent)
        except (OSError, ValueError) as exc:
            log.warning("The cut notes weren't tidied: %s", exc)
        self.saved.setText("Put back.")
        self._show_back()

    def stamp(self):
        """A new line: '2026-11-30 21:40 · Firefly, FIREFLYUS_D1: ' and the cursor after it."""
        import time
        disc = self._disc_text()
        text = self.edit.toPlainText()
        line = time.strftime("%Y-%m-%d %H:%M") + (f" · {disc}" if disc else "") + ": "
        self.edit.moveCursor(self.edit.textCursor().MoveOperation.End)
        self.edit.insertPlainText(("\n" if text and not text.endswith("\n") else "") + line)
        self.edit.setFocus()

    def save(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(self.edit.toPlainText(), encoding="utf-8")
            self.saved.setText(f"Saved in {self.path}")
            return True
        except OSError as exc:
            self.saved.setText(f"Not saved: {exc}")
            return False

    def closeEvent(self, event):
        self._timer.stop()
        self.save()
        super().closeEvent(event)


class AboutDialog(QDialog):
    """File → About DiscRip: what DiscRip is, its version, who made it, where its files are, what it
    is built on."""

    def __init__(self, config_path: Path, parent=None):
        super().__init__(parent)
        self.path = Path(config_path)
        self.setWindowTitle("About DiscRip")
        self.resize(620, 380)
        import platform
        from html import escape
        from discrip import __version__, config
        try:
            import PySide6
            qt = PySide6.__version__
        except (ImportError, AttributeError):
            qt = "?"
        repo = "https://github.com/mikk720h/dshbn"
        v = QVBoxLayout(self)
        title = QLabel(f"DiscRip {__version__}")
        f = title.font()
        f.setPointSizeF(f.pointSizeF() * 1.8)
        f.setBold(True)
        title.setFont(f)
        v.addWidget(title)
        text = QLabel(
            "<p>Put in a Blu-ray or DVD, get a properly named movie or TV episode out. DiscRip rips the disc "
            "with MakeMKV, keeps the languages you want, compresses it with your own HandBrake preset and "
            "files it the way Plex and Jellyfin like.</p>"
            "<p><b>Made by</b> jesper (mikk720h on GitHub)</p>"
            f"<p><a href='{repo}'>Project page</a> &nbsp;·&nbsp; <a href='{repo}/releases'>New versions</a>"
            f" &nbsp;·&nbsp; <a href='{repo}/issues'>Report a problem</a></p>"
            "<p><b>Built on</b> MakeMKV, HandBrake, MKVToolNix, TheDiscDB, TMDB, Wikidata and IMDb data, "
            f"Python {escape(platform.python_version())} and Qt (PySide6 {escape(qt)}).</p>"
            "<p><b>Your files</b><br>"
            f"Settings: {escape(str(self.path))}<br>"
            f"Queue, sessions and posters: {escape(str(config.user_config_dir()))}</p>")
        text.setTextFormat(Qt.RichText)
        text.setWordWrap(True)
        text.setOpenExternalLinks(True)
        text.setTextInteractionFlags(Qt.TextBrowserInteraction)
        v.addWidget(text)
        row = QHBoxLayout()
        open_btn = QPushButton("Open the data folder")
        open_btn.clicked.connect(lambda: __import__("os").startfile(str(config.user_config_dir()))
                                 if hasattr(__import__("os"), "startfile") else None)
        copy_btn = QPushButton("Copy version info")
        info = (f"DiscRip {__version__} · Python {platform.python_version()} · PySide6 {qt} · "
                f"{platform.system()} {platform.release()}")
        copy_btn.setToolTip(info)
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(info))
        row.addWidget(open_btn)
        row.addWidget(copy_btn)
        row.addStretch()
        v.addLayout(row)
        v.addStretch()
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.about_text = text


class SettingsDialog(QDialog):
    """Edits config.toml in place (comments are kept); validates before saving."""

    def __init__(self, config_path: Path, parent=None, state_dir: Path | None = None, about_preset=None):
        super().__init__(parent)
        self.path = Path(config_path)
        self.state_dir, self.about_preset = state_dir, about_preset
        self.normal: dict = {}           # (section, key) -> the normal value, for the little arrows
        self.names: dict = {}            # (section, key) -> the setting's name in the window
        self.arrows: dict = {}
        self.setWindowTitle(f"Settings — {self.path}")
        self.resize(860, 640)
        raw = tomllib.loads(self.path.read_text(encoding="utf-8"))
        g = lambda sec, key, default="": raw.get(sec, {}).get(key, default)  # noqa: E731
        self.fields: dict[tuple[str, str], object] = {}
        tabs = QTabWidget()

        self._row_of: dict = {}          # a row's widget -> its setting

        def made(sec, key, default, widget):
            self._row_of[widget] = (sec, key)
            if default not in ("", None):
                self.normal[(sec, key)] = default

        def line(sec, key, default="", browse=None, filt=""):
            e = QLineEdit(str(g(sec, key, default)))
            self.fields[(sec, key)] = e
            made(sec, key, default, e)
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
            self._row_of[w] = (sec, key)
            return w

        def check(sec, key, default):
            c = QCheckBox()
            c.setChecked(bool(g(sec, key, default)))
            self.fields[(sec, key)] = c
            made(sec, key, default, c)
            return c

        def combo(sec, key, default, choices):
            c = QComboBox()
            c.addItems(choices)
            c.setCurrentText(str(g(sec, key, default)))
            self.fields[(sec, key)] = c
            made(sec, key, default, c)
            return c

        def spin(sec, key, default, lo, hi):
            s = QSpinBox()
            s.setRange(lo, hi)
            s.setValue(int(g(sec, key, default)))
            self.fields[(sec, key)] = s
            made(sec, key, default, s)
            return s

        def slider(sec, key, default, lo, hi, unit="", step=10):
            """A slider with its value beside it ("150 px")."""
            from PySide6.QtWidgets import QSlider
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            sl = QSlider(Qt.Horizontal)
            sl.setRange(lo, hi)
            sl.setSingleStep(step)
            sl.setPageStep(step * 5)
            sl.setValue(min(max(int(g(sec, key, default)), lo), hi))
            shown = QLabel()
            shown.setMinimumWidth(56)
            show = lambda v: shown.setText(f"{v} {unit}".strip())  # noqa: E731
            sl.valueChanged.connect(show)
            show(sl.value())
            h.addWidget(sl, 1)
            h.addWidget(shown)
            self.fields[(sec, key)] = sl
            made(sec, key, default, sl)
            self._row_of[w] = (sec, key)
            return w

        def langs(sec, key, default):
            e = QLineEdit(", ".join(g(sec, key, default)))
            e.setPlaceholderText("dan, eng")
            self.fields[(sec, key)] = ("langs", e)
            made(sec, key, default, e)
            return e

        def page(*rows):
            w = QWidget()
            f = QFormLayout(w)
            for label, widget in rows:
                if widget is None:
                    f.addRow(QLabel(f"<b>{label}</b>"))
                else:
                    setting = self._row_of.get(widget)
                    if setting:
                        self.names[setting] = label
                    f.addRow(label, self._with_arrow(setting, widget) if setting in self.normal else widget)
            from PySide6.QtWidgets import QFrame, QScrollArea
            area = QScrollArea()                      # a low screen scrolls the page; Save is always in view
            area.setWidget(w)
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.NoFrame)
            return area

        tabs.addTab(page(
            ("Raw rips (temporary)", line("paths", "rip_dir", browse="dir")),
            ("Movies", line("paths", "output_dir", browse="dir")),
            ("TV series", line("paths", "series_dir", browse="dir")),
            ("Programs (blank = auto-detect)", None),
            ("makemkvcon", line("paths", "makemkvcon", browse="file")),
            ("HandBrakeCLI", line("paths", "handbrake", browse="file")),
            ("mkvmerge", line("paths", "mkvmerge", browse="file")),
            ("ffprobe", line("paths", "ffprobe", browse="file")),
            ("Subtitle Edit", line("paths", "subtitleedit", browse="file")),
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
            ("Black-and-white films in grayscale (checked with VLC)", check("handbrake", "grayscale_for_bw", True)),
            ("Fix interlaced and telecined DVDs (only the frames that need it)",
             check("handbrake", "fix_interlaced_dvds", True)),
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
            ("Same-language subtitles", combo("languages", "duplicate_subtitles", "all", ["all", "first", "best", "most", "dub", "ask"])),
            ("Keep forced subtitles", check("languages", "keep_forced_subtitles", True)),
            ("Check DVD subtitle languages by reading them (Subtitle Edit)",
             check("languages", "check_subtitle_text", True)),
            ("Remove a \u201cThis film contains\u2026\u201d line at the start of subtitles (needs Tesseract)",
             check("languages", "drop_warning_line", True)),
            ("Keep commentary audio", check("languages", "keep_commentary", True)),
            ("Minimum movie length (s)", spin("makemkv", "min_length_seconds", 3600, 0, 36000)),
            ("Title choice", combo("makemkv", "title_mode", "longest", ["longest", "all", "ask"])),
            ("Drive", line("makemkv", "drive", "disc:0")),
            ("Restore my MakeMKV settings", check("makemkv", "restore_makemkv_settings", True)),
        ), "Ripping")
        tabs.addTab(page(
            ("Use TheDiscDB", check("thediscdb", "enabled", True)),
            ("Several cuts on a disc", combo("thediscdb", "preferred_cut", "ask", ["ask", "theatrical", "extended", "all"])),
            ("TheDiscDB API key (optional)", line("thediscdb", "api_key")),
            ("TMDB API key (episode titles)", line("tmdb", "api_key")),
            ("Use IMDb when TheDiscDB and TMDB don't know a film (250 MB download)",
             check("imdb", "enabled", True)),
            ("Translate subtitles with (only when you ask for a translation or Danish subtitles)",
             combo("translate", "engine", "google", ["google", "local", "deepl"])),
            ("Folder of the translator on this PC (for engine local; Set up this PC downloads it)",
             line("translate", "folder", browse="dir")),
            ("DeepL key (free at deepl.com/pro-api; for engine deepl)", line("translate", "deepl_key")),
            ("OpenSubtitles.com key (for Find Danish subtitles)", line("opensubtitles", "api_key")),
            ("OpenSubtitles.com username (more subtitles a day)", line("opensubtitles", "username")),
            ("OpenSubtitles.com password", self._opensubs_password()),
            ("Shortest episode (s)", spin("series", "min_episode_seconds", 900, 0, 36000)),
            ("Longest episode (s)", spin("series", "max_episode_seconds", 5400, 1, 36000)),
            ("Episode file name", line("series", "naming", "{show} - S{season:02}E{episode:02} - {episode_title}")),
            ("Episode titles from (imdb = original titles, e.g. Shito, Shuurai)",
             combo("series", "episode_titles", "thediscdb", ["thediscdb", "imdb", "imdb-english", "imdb-both"])),
            ("Episode order (dvd = as on the discs; aired = as shown on TV)",
             combo("series", "episode_order", "dvd", ["dvd", "aired"])),
            ("Rip extras", check("series", "rip_extras", False)),
            ("Remember track choices per show", check("series", "remember_tracks", True)),
            ("A Season 01 folder per season (off: every episode in the show's folder)",
             check("series", "season_folders", False)),
        ), "Identify && series")
        tabs.addTab(page(
            ("Movie file name", line("behavior", "naming", "{title} ({year})")),
            ("IMDb + TMDB ids in the film and show folders (jellyfin: [imdbid-tt0078748] [tmdbid-348], plex: {imdb-…} {tmdb-…})",
             combo("behavior", "folder_ids", "jellyfin", ["jellyfin", "plex", "none"])),
            ("Delete raw rip after a verified encode", check("behavior", "delete_raw_after_encode", True)),
            ("Eject when done", check("behavior", "eject_when_done", True)),
            ("Sound when a disc is done", check("behavior", "sound_when_done", True)),
            ("Your own done sound (.wav; blank = DiscRip's, windows = Windows' own)", line("behavior", "done_sound", browse="file", filt="Sounds (*.wav)")),
            ("How loud the done sound is", slider("behavior", "done_volume", 75, 0, 100, "%", 5)),
            ("Hear the done sound as loud as that", self._play_button()),
            ("Quiet at night from (for example 22:00; blank = never)", line("behavior", "quiet_from")),
            ("Quiet at night until (for example 8:00)", line("behavior", "quiet_to")),
            ("Window look", combo("behavior", "theme", "auto", ["auto", "light", "dark"])),
            ("Link to my server on the main page (blank = none)", line("behavior", "server_link")),
            ("Films and shows I already have: DiscRip asks Jellyfin and tells you before one is ripped again", None),
            ("Jellyfin's address (blank = don't ask)", line("jellyfin", "address")),
            ("Jellyfin user made for DiscRip (not an administrator)", line("jellyfin", "username")),
            ("That user's password", self._jellyfin_password()),
            ("Or the folder the films are in, which DiscRip only looks in (used when Jellyfin is blank)",
             line("behavior", "server_films", browse="dir")),
            ("My server's Movies folder, for movies in shows (only opened when you press the button there)",
             line("behavior", "server_movies_folder", browse="dir")),
            ("My server's TV folder (DiscRip makes links in it, only when you press the button)",
             line("behavior", "server_tv_folder", browse="dir")),
            ("Poster size", slider("behavior", "poster_size", 150, 80, 400, "px")),
            ("Encode while still ripping", check("behavior", "encode_while_ripping", False)),
            ("Test the disc for scratches before a rip (30 seconds at most)", check("behavior", "read_test", True)),
            ("Track names in Danish (\"Dansk tale\")", check("behavior", "danish_track_names", False)),
            ("Encode the shortest first", check("behavior", "shortest_first", False)),
            ("Keep the PC awake while ripping/encoding", check("behavior", "keep_awake", True)),
            ("Check each encode plays (start, middle, end; needs VLC)", check("behavior", "check_playback", True)),
            ("Check which episode each file is (reads its subtitles; needs Tesseract)",
             check("behavior", "check_episodes", True)),
            ("Look for tool updates once a week", check("behavior", "check_updates", True)),
            ("Update DiscRip by itself when nothing is going on", check("behavior", "auto_update", True)),
            ("XXX warning video (joined onto the start of adult films and films you mark XXX)",
             line("behavior", "xxx_warning_video", browse="file", filt="Videos (*.mp4 *.mkv *.m4v *.mov)")),
            ("XXX warning length in seconds, with a burning countdown (5 or more; 0 = your video as it is)",
             spin("behavior", "xxx_warning_seconds", 20, 0, 120)),
            ("Keep my column widths, pane sizes and text size (Ctrl + scroll); off: they go back to "
             "normal when you switch tab", check("behavior", "keep_sizes", False)),
            ("Rip bonus short films as films of their own (e.g. Paperman on Wreck-It Ralph; needs TMDB)",
             check("behavior", "find_short_films", True)),
            ("Portable (settings and data next to the program)", self._portable_box()),
            ("E-mail when the encodes are done", None),
            ("Send the e-mail", check("email", "enabled", False)),
            ("Address (sent to itself)", line("email", "address", "")),
            ("Password", self._password_row()),
            ("Mail server", line("email", "smtp_host", "smtp.gmail.com")),
            ("Port (STARTTLS)", spin("email", "smtp_port", 587, 1, 65535)),
        ), "Behaviour")
        self.fields[("behavior", "server_link")].setPlaceholderText("for example http://192.168.1.10:8096")
        self.fields[("jellyfin", "address")].setPlaceholderText("for example http://192.168.1.10:8096")
        self.fields[("behavior", "server_films")].setPlaceholderText(r"for example \\SERVER\Movies")
        self.tabs = tabs

        lay = QVBoxLayout(self)
        lay.addWidget(tabs)
        self.clash_box = QWidget()                      # two settings that work against each other
        self.clash_rows = QVBoxLayout(self.clash_box)
        self.clash_rows.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.clash_box)
        self._clashes = None
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        note = QLabel("Settings are used as soon as you press Save. A disc or encode that is running now finishes with "
                      "the old ones. Only Portable needs DiscRip to be started again.")
        note.setWordWrap(True)
        lay.addWidget(note)
        if self.state_dir is not None:
            log_btn = bb.addButton("What I changed…", QDialogButtonBox.ActionRole)
            log_btn.clicked.connect(self._show_changes)
        lay.addWidget(bb)
        self._before = self.changes()
        self._clash_timer = QTimer(self)
        self._clash_timer.setSingleShot(True)
        self._clash_timer.setInterval(300)              # not at every letter
        self._clash_timer.timeout.connect(self._show_clashes)
        for field in self.fields.values():
            field = field[1] if isinstance(field, tuple) else field
            for s in ("toggled", "valueChanged", "currentTextChanged", "textChanged"):
                if hasattr(field, s):
                    getattr(field, s).connect(lambda *_: self._clash_timer.start())
                    break
        self._show_clashes()

    def _play_button(self):
        b = QPushButton("Play")
        b.setToolTip("Plays the done sound as loud as the slider says")
        b.clicked.connect(self._play_sound)
        self.play_btn = b
        return b

    def _play_sound(self) -> None:
        """The done sound with what is in the window now, saved or not."""
        from types import SimpleNamespace
        from discrip import config, sounds
        chosen = SimpleNamespace(done_sound=self.value(("behavior", "done_sound")),
                                 done_volume=self.value(("behavior", "done_volume")))
        try:
            sounds.play_done(SimpleNamespace(behavior=chosen, state_dir=self.state_dir or config.user_config_dir()))
        except Exception as exc:  # noqa: BLE001 - no sound card, or not Windows
            QMessageBox.warning(self, "Done sound", f"The sound couldn't be played: {exc}")

    def _show_clashes(self) -> None:
        """Under the tabs: each pair of settings that don't go together, with a button for the pair that does."""
        from discrip import settingsfit
        found = settingsfit.clashes(lambda s, k: self.value((s, k)) if (s, k) in self.fields else None)
        if found == self._clashes:
            return
        self._clashes = found
        while self.clash_rows.count():
            old = self.clash_rows.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        for c in found:
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            label = QLabel(f"⚠ {c.text}")
            label.setWordWrap(True)
            button = QPushButton(c.offer)
            button.clicked.connect(lambda _=False, change=c.change: self._fit(change))
            h.addWidget(label, 1)
            h.addWidget(button)
            self.clash_rows.addWidget(row)
        self.clash_box.setVisible(bool(found))

    def _fit(self, change: dict) -> None:
        for setting, value in change.items():
            self.set_value(setting, value)
        QTimer.singleShot(0, self._show_clashes)

    # -- back to normal, one setting at a time
    def _with_arrow(self, setting, widget):
        """The setting with a small arrow beside it, shown while it isn't at its normal value."""
        from PySide6.QtWidgets import QToolButton
        from discrip.settingslog import words
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        b = QToolButton()
        b.setText("↺")
        b.setAutoRaise(True)
        b.setToolTip(f"Back to normal: {words(self.normal[setting])}")
        b.clicked.connect(lambda: self.set_value(setting, self.normal[setting]))
        keep = b.sizePolicy()
        keep.setRetainSizeWhenHidden(True)             # the row doesn't jump
        b.setSizePolicy(keep)
        h.addWidget(widget, 1)
        h.addWidget(b)
        self.arrows[setting] = b
        field = self.fields[setting]
        field = field[1] if isinstance(field, tuple) else field
        signal = next(getattr(field, s) for s in ("toggled", "valueChanged", "currentTextChanged", "textChanged")
                      if hasattr(field, s))
        signal.connect(lambda *_: self._show_arrow(setting))
        self._show_arrow(setting)
        return w

    def value(self, setting):
        """What the window holds for a setting now."""
        w = self.fields[setting]
        if isinstance(w, tuple):
            return [x.strip().lower() for x in w[1].text().replace(";", ",").split(",") if x.strip()]
        if isinstance(w, QCheckBox):
            return w.isChecked()
        if isinstance(w, QSpinBox) or type(w).__name__ == "QSlider":
            return w.value()
        if isinstance(w, QComboBox):
            text = w.currentText()
            return "" if w.property("blank_label") and text.strip() == w.property("blank_label") else text
        return w.text().strip()

    def set_value(self, setting, value) -> None:
        w = self.fields[setting]
        if isinstance(w, tuple):
            w[1].setText(", ".join(value))
        elif isinstance(w, QCheckBox):
            w.setChecked(bool(value))
        elif isinstance(w, QSpinBox) or type(w).__name__ == "QSlider":
            w.setValue(int(value))
        elif isinstance(w, QComboBox):
            w.setCurrentText(value or w.property("blank_label") or "")
        else:
            w.setText(str(value))

    def _show_arrow(self, setting) -> None:
        self.arrows[setting].setVisible(self.value(setting) != self.normal[setting])

    # -- what you changed
    def _show_changes(self) -> None:
        """Every change with its date, newest first; Put back sets one to what it was (Save keeps it)."""
        from PySide6.QtWidgets import QListWidget, QListWidgetItem
        from discrip import settingslog
        d = QDialog(self)
        d.setWindowTitle("What I changed in the settings")
        d.resize(620, 380)
        lay = QVBoxLayout(d)
        rows = QListWidget()
        for e in reversed(settingslog.read(self.state_dir)):
            it = QListWidgetItem(f"{e['when']}   {settingslog.line(e)}")
            it.setData(Qt.UserRole, e)
            rows.addItem(it)
        if not rows.count():
            rows.addItem("Nothing yet. Changes you make from now on are listed here.")
        lay.addWidget(rows)
        box = QDialogButtonBox(QDialogButtonBox.Close)
        back = box.addButton("Put back", QDialogButtonBox.ActionRole)
        back.setEnabled(False)

        def can():
            e = rows.currentItem().data(Qt.UserRole) if rows.currentItem() else None
            back.setEnabled(bool(e) and not e.get("secret") and (e["section"], e["key"]) in self.fields)

        def put():
            e = rows.currentItem().data(Qt.UserRole)
            self.set_value((e["section"], e["key"]), e["old"])
            rows.currentItem().setText(f"{rows.currentItem().text()}   (put back: press Save to keep it)")
            back.setEnabled(False)
        rows.currentItemChanged.connect(lambda *_: can())
        back.clicked.connect(put)
        box.rejected.connect(d.reject)
        lay.addWidget(box)
        d.exec()

    def _preset_combo(self, sec, file_key, name_key, g, blank_label: str = ""):
        """Editable dropdown listing the presets inside the chosen preset file. With blank_label, the
        first entry shows that text (e.g. "Auto (by disc type)") and is saved as blank."""
        box = QComboBox()
        box.setEditable(True)
        self.__dict__.setdefault("_presets", {})[box] = {}       # name -> the preset, for the plain words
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
            self._presets.setdefault(box, {}).clear()
            if names:
                self._presets[box].update({p.get("PresetName"): p for p in _walk(data.get("PresetList", []))})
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
        if self.about_preset is None:
            return box
        w = QWidget()                                 # under it: what the preset does, in plain words
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        about = QLabel("")
        about.setWordWrap(True)
        about.setStyleSheet("color: palette(placeholder-text);")
        v.addWidget(box)
        v.addWidget(about)

        def tell(*_):
            preset = self._presets[box].get(box.currentText())
            about.setText(self.about_preset(preset, box.currentText()) if preset else "")
            about.setVisible(bool(preset))
        box.currentTextChanged.connect(tell)
        file_edit.textChanged.connect(tell)
        tell()
        box.setProperty("about", about)
        self._row_of[w] = (sec, name_key)
        return w

    def changes(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for sec, key in self.fields:
            out.setdefault(sec, {})[key] = self.value((sec, key))
        return out

    def _portable_box(self):
        from discrip import config
        self.portable_box = QCheckBox()
        self.portable_box.setChecked(config.is_portable())
        self.portable_box.setToolTip(f"Keeps config, queue and sessions in {config.program_dir() / 'data'} "
                                     "(e.g. on a USB stick). Takes effect when DiscRip starts again.")
        return self.portable_box

    def _password_row(self):
        from discrip import config, mailer
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.Password)
        saved = mailer.password_path(config.user_config_dir()).is_file()
        self.password_edit.setPlaceholderText("saved (type to replace)" if saved else
                                              "for Gmail: an app password (myaccount.google.com/apppasswords)")
        self.password_edit.setToolTip("Saved encrypted for your Windows user (mail-password.bin), never in config.toml")
        h.addWidget(self.password_edit)
        test = QPushButton("Send test")
        test.clicked.connect(self._send_test_mail)
        h.addWidget(test)
        return w

    def _opensubs_password(self):
        from discrip import config, mailer, opensubs
        self.opensubs_edit = QLineEdit()
        self.opensubs_edit.setEchoMode(QLineEdit.Password)
        if mailer.password_path(config.user_config_dir(), opensubs.PASSWORD_FILE).is_file():
            self.opensubs_edit.setPlaceholderText("saved (type to replace)")
        self.opensubs_edit.setToolTip(f"Saved encrypted for your Windows user ({opensubs.PASSWORD_FILE}), never in "
                                      "config.toml")
        return self.opensubs_edit

    def _jellyfin_password(self):
        from discrip import config, jellyfin, mailer
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        self.jellyfin_edit = QLineEdit()
        self.jellyfin_edit.setEchoMode(QLineEdit.Password)
        if mailer.password_path(config.user_config_dir(), jellyfin.PASSWORD_FILE).is_file():
            self.jellyfin_edit.setPlaceholderText("saved (type to replace)")
        self.jellyfin_edit.setToolTip(f"Saved encrypted for your Windows user ({jellyfin.PASSWORD_FILE}), never in "
                                      "config.toml")
        h.addWidget(self.jellyfin_edit)
        self.jellyfin_try = QPushButton("Try it")
        self.jellyfin_try.clicked.connect(self._try_jellyfin)
        h.addWidget(self.jellyfin_try)
        return w

    def _try_jellyfin(self):
        """Log in with what the window holds now and say what DiscRip sees. Nothing is saved."""
        from discrip import config, jellyfin, mailer
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            password = self.jellyfin_edit.text().strip() or mailer.load_password(config.user_config_dir(),
                                                                                 jellyfin.PASSWORD_FILE)
            said, show = jellyfin.try_it(self.value(("jellyfin", "address")), self.value(("jellyfin", "username")),
                                         password), QMessageBox.information
        except Exception as exc:  # noqa: BLE001 - said in the window
            said, show = str(exc), QMessageBox.warning
        finally:
            QApplication.restoreOverrideCursor()
        show(self, "Jellyfin", said)

    def _store_password(self) -> None:
        from discrip import config, jellyfin, mailer, opensubs
        if self.jellyfin_edit.text().strip():
            mailer.save_password(config.user_config_dir(), self.jellyfin_edit.text(), jellyfin.PASSWORD_FILE)
            self.jellyfin_edit.clear()
            self.jellyfin_edit.setPlaceholderText("saved (type to replace)")
        if self.opensubs_edit.text().strip():
            mailer.save_password(config.user_config_dir(), self.opensubs_edit.text(), opensubs.PASSWORD_FILE)
            self.opensubs_edit.clear()
            self.opensubs_edit.setPlaceholderText("saved (type to replace)")
        if self.password_edit.text().strip():
            mailer.save_password(config.user_config_dir(), self.password_edit.text())
            self.password_edit.clear()
            self.password_edit.setPlaceholderText("saved (type to replace)")

    def _send_test_mail(self):
        from types import SimpleNamespace
        from discrip import config, mailer
        ch = self.changes()["email"]
        cfg = SimpleNamespace(email=SimpleNamespace(**ch), state_dir=config.user_config_dir())
        try:
            self._store_password()
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                mailer.send(cfg, "DiscRip test", "This is how DiscRip tells you the encodes are done.")
            finally:
                QApplication.restoreOverrideCursor()
        except mailer.MailError as exc:
            QMessageBox.warning(self, "E-mail not sent", str(exc))
            return
        QMessageBox.information(self, "E-mail sent", f"Sent a test e-mail to {ch['address']}.")

    def _save(self):
        from discrip import config
        if self.portable_box.isChecked() != config.is_portable():
            try:
                where = config.set_portable(self.portable_box.isChecked())
            except OSError as exc:
                QMessageBox.warning(self, "Portable mode", f"Could not switch: {exc}")
                return
            QMessageBox.information(self, "Portable mode", f"From the next start DiscRip uses {where}.")
        try:
            self._store_password()
        except Exception as exc:  # noqa: BLE001 - say why, keep the dialog open
            QMessageBox.warning(self, "Password not saved", str(exc))
            return
        text = update_toml(self.path.read_text(encoding="utf-8"), self.changes())
        try:
            parse_config(tomllib.loads(text), self.path.parent)
        except (ConfigError, tomllib.TOMLDecodeError) as exc:
            QMessageBox.warning(self, "Settings not saved", str(exc))
            return
        self.path.write_text(text, encoding="utf-8")
        if self.state_dir is not None:
            from discrip import settingslog
            now = self.changes()
            settingslog.note(self.state_dir, [(sec, key, self._before[sec][key], value, self.names.get((sec, key), key))
                                              for sec, part in now.items() for key, value in part.items()
                                              if self._before[sec][key] != value])
        self.accept()
