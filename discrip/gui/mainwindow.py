"""The main window: drive status, movie/series toggle, rip + encode progress, queue, series, log."""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (QSizePolicy, QFileDialog, QSpinBox, QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QGridLayout, QGroupBox,
                               QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLayout, QMainWindow, QMenu, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QSystemTrayIcon,
                               QTableWidget, QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from discrip import discplatform, makemkv, pipeline, power, proc, series, sounds
from discrip.config import Config, load_config
from discrip.gui.bridge import Bridge, GuiUI, QtLogHandler, Request
from discrip.gui.autoupdate import AutoUpdate
from discrip.gui.seriesrun import SeriesRun
from discrip.gui.showfilms import ShowFilms
from discrip.gui.helpers import WindowHelpers, next_disc_text
from discrip.gui.dialogs import (AddFilesDialog, EpisodeReviewDialog, ExtraLanguageDialog, SettingsDialog, SubtitleCheckDialog,
                                 RipLaterDialog, StartSessionDialog, TitlePickerDialog, EditionsDialog,
                                 SubtitleLanguageDialog, TrackPickerDialog, TranslateDialog)
from discrip.jobqueue import DONE, FAILED, PENDING, RUNNING, EncodeQueue, EncodeWorker
from discrip.logsetup import log
from discrip.config import describe_extra
from discrip.progress import EtaEstimator, fmt_duration
from discrip.robot import DRIVE_LOADING
from discrip.tools import ToolNotFound, detect_tools

STATUS_COLORS = {DONE: "#2e9d42", FAILED: "#d23f3f", RUNNING: "#3b82f6", PENDING: "#888", "cancelled": "#888", "held": "#b08a00"}
DONE_BAR_STYLE = ("QProgressBar { border: 1px solid #888; border-radius: 3px; text-align: center; }"
                  "QProgressBar::chunk { background-color: #2e9d42; }")
RIP_STUCK_SECONDS = 10 * 60      # no rip progress this long: it looks stuck (bars red)
REREAD_RED_SECONDS = 60           # the drive on one bad spot this long: rip bar red, Skip this title / Stop
ENC_STUCK_SECONDS = 5 * 60
SUSPECT_BAR_STYLE = ("QProgressBar { border: 1px solid #888; border-radius: 3px; text-align: center; }"
                     "QProgressBar::chunk { background-color: #d23f3f; }")
# the studio window: rounded cards, quiet headings, a blue Rip disc button
STUDIO_STYLE = """
QFrame#card { border: 1px solid palette(mid); border-radius: 10px; }
QFrame#studioHeader { border-bottom: 1px solid palette(mid); }
QLabel#logTail { border-top: 1px solid palette(mid); font-family: Consolas, monospace; font-size: 9pt; }
QLabel[role="head"] { color: palette(placeholder-text); font-weight: bold; letter-spacing: 1px; }
QPushButton#primary { background-color: #3b82f6; color: white; border: none; border-radius: 6px;
                      padding: 6px 18px; font-weight: bold; }
QPushButton#primary:hover { background-color: #2f6fe0; }
QPushButton#primary:disabled { background-color: #9bb8ea; }
QPushButton#needdrive { background-color: transparent; color: #e5534b; border: 2px solid #e5534b;
    border-radius: 6px; font-weight: bold; font-size: 15px; padding: 5px 14px; }
QPushButton#needdrive:hover { background-color: rgba(229, 83, 75, 40); }
QFrame#tile, QLabel#tile { background-color: palette(alternate-base); border-radius: 8px; }
QLabel#chip { border: 1px solid palette(mid); border-radius: 6px; padding: 3px 10px;
              color: palette(placeholder-text); }
QToolButton#menu { padding: 4px 10px; }
QToolButton#menu::menu-indicator { image: none; width: 0px; }
"""


def poster_key(job):
    """(name, year, kind) to look a job's poster up by, from its label; None when there is no name."""
    import re
    label = (job.label or Path(job.dst).stem).strip()
    if job.kind in ("episode", "cut"):
        m = re.match(r"^(.*?)\s+S\d+E\d+", label, re.IGNORECASE)
        name = (m.group(1) if m else label).strip()
        return (name, None, "tv") if name else None
    m = re.match(r"^(.*?)\s*\((\d{4})\)", label)
    if m:
        return m.group(1).strip(), int(m.group(2)), "movie"
    return (label, None, "movie") if label and job.kind == "movie" else None


class QueueTable(QTableWidget):
    """The encode list: drag rows to change the order; files dropped on it go to the window."""
    moved = Signal(list, int)                       # job ids, new row

    def __init__(self, *a):
        super().__init__(*a)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)

    def _own(self, event) -> bool:
        return event.source() is self

    def dragEnterEvent(self, event):
        if self._own(event):
            event.acceptProposedAction()
        else:
            event.ignore()                          # the window takes files

    def dragMoveEvent(self, event):
        if self._own(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        if not self._own(event):
            event.ignore()
            return
        pos = event.position().toPoint()
        row = self.rowAt(pos.y())
        if row < 0:
            row = self.rowCount()
        elif pos.y() > self.visualRect(self.model().index(row, 0)).center().y():
            row += 1
        ids = [self.item(r, 0).data(Qt.UserRole) for r in sorted({i.row() for i in self.selectedIndexes()})]
        event.setDropAction(Qt.IgnoreAction)        # the list is redrawn from the queue, not moved by Qt
        event.accept()
        self.moved.emit(ids, row)


ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)     # what Windows asks for at the usual screen scales


def _disc_pixmap(size: int) -> QPixmap:
    """DiscRip's icon at one size: a shiny disc on a blue tile, with an arrow taking the film off it
    (the arrow is left out where it would only be a smudge)."""
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtGui import QConicalGradient, QLinearGradient, QPen, QPolygonF
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 100, size / 100)                    # drawn on a 100 x 100 sheet
    small = size < 32
    p.setPen(Qt.NoPen)
    tile = QLinearGradient(0, 0, 100, 100)
    tile.setColorAt(0, QColor("#4f8dfd"))
    tile.setColorAt(1, QColor("#5b35d5"))
    p.setBrush(tile)
    p.drawRoundedRect(QRectF(2, 2, 96, 96), 22, 22)

    c, r = QPointF(50, 50), 41 if small else 38
    shine = QConicalGradient(c, 35)
    for at, colour in ((0, "#ffffff"), (.10, "#cfe3ff"), (.22, "#b9c4ea"), (.34, "#e9d5ff"), (.5, "#ffffff"),
                       (.60, "#cfe3ff"), (.72, "#b9c4ea"), (.84, "#ffd9ec"), (1, "#ffffff")):
        shine.setColorAt(at, QColor(colour))
    p.setBrush(shine)
    p.drawEllipse(c, r, r)
    if not small:                                      # the clear ring round the hole
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(70, 80, 150, 90), 2))
        p.drawEllipse(c, 17, 17)
        p.setPen(Qt.NoPen)
    p.setBrush(QColor("#4a48cf"))
    hole = 13 if small else 9
    p.drawEllipse(c, hole, hole)

    if not small:
        b = QPointF(75, 75)
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(b, 23, 23)
        p.setBrush(QColor("#1f6bff"))
        p.drawEllipse(b, 19.5, 19.5)
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(QRectF(71.5, 63, 7, 13), 1.5, 1.5)
        p.drawPolygon(QPolygonF([QPointF(64, 74), QPointF(86, 74), QPointF(75, 87)]))
    p.end()
    return pm


def disc_icon(size: int | None = None) -> QIcon:
    """DiscRip's icon, drawn so no image files have to be shipped: one size, or every size Windows uses."""
    icon = QIcon()
    for s in (size,) if size else ICON_SIZES:
        icon.addPixmap(_disc_pixmap(s))
    return icon


def save_icon(path: Path) -> Path:
    """DiscRip's icon as an .ico file with every size Windows uses."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from discrip.shortcut import ico_bytes
    pngs = {}
    for size in ICON_SIZES:
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.WriteOnly)
        _disc_pixmap(size).save(buf, "PNG")
        pngs[size] = bytes(data)
    ico = ico_bytes(pngs)
    if not path.is_file() or path.read_bytes() != ico:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(ico)
    return path


class _LetTextShrink(QObject):
    """Long text (a file path, a log line, an episode name) never makes the window wider than the screen.

    A label or tick box asks for room for all of its text, and a window that can't give it grows by itself.
    Every label and tick box in the window may shrink instead: its text is cut at the edge when the window
    is too narrow, and the window keeps the size the user gave it."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Polish and isinstance(obj, (QLabel, QCheckBox, QRadioButton)):
            try:
                if obj.window() is self.win and obj.minimumWidth() == 0:
                    obj.setMinimumWidth(1)
            except RuntimeError:                     # deleted while the event was on its way
                pass
        return False


class MainWindow(AutoUpdate, SeriesRun, ShowFilms, WindowHelpers, QMainWindow):
    def __init__(self, cfg: Config, start_encoder: bool = True):
        super().__init__()
        self.cfg = cfg
        self.bridge = Bridge()
        self.stop = threading.Event()             # cancels the current rip
        self.rip_thread: threading.Thread | None = None
        self._polling = False
        self.scan_thread: threading.Thread | None = None      # the scan of a disc that was just put in
        self._arrived: dict[str, int] = {}        # drive letter Windows says got a disc -> looks at it so far
        self._left: set[str] = set()              # ... and the ones a disc came out of during a rip
        self._scanned_name: str | None = None     # that scan's disc, for arrivals Windows told of meanwhile
        self._drives_failed = False               # ... or it couldn't say (an error)
        self._drives_known = False                # MakeMKV has said which drives there are (maybe none)
        self._was_busy = False
        self._quitting = False
        self.drives = []
        self.queue = EncodeQueue(cfg.state_dir / "queue.json")
        self.queue.recover()
        self.tools = detect_tools(cfg)
        self.worker: EncodeWorker | None = None

        self.setWindowTitle("DiscRip")
        self.setWindowIcon(disc_icon())
        self.resize(1440, 920)
        self._build_ui()
        self._restore_window()
        self._build_tray()
        self._connect()
        self._log_handler = QtLogHandler(self.bridge)
        log.addHandler(self._log_handler)
        if log.getEffectiveLevel() > logging.INFO:   # the Log tab shows INFO and up
            log.setLevel(logging.INFO)

        # No checking the drive on a timer while idle: every check spins the disc up (a scan sound every few
        # seconds). The drive is checked at start, after a rip, after Settings, and when Windows says a
        # disc went in or came out, or a drive was plugged in (nativeEvent).
        self.poll_timer = QTimer(self)
        self.poll_timer.setSingleShot(True)
        self.poll_timer.timeout.connect(self.poll_drives)
        self.delay_timer = QTimer(self)
        self.delay_timer.timeout.connect(self._tick_rip_later)
        self.delay_timer.start(1000)
        self.queue_timer = QTimer(self)
        self.queue_timer.timeout.connect(self.refresh_queue)
        self.queue_timer.start(2000)
        self.step_timer = QTimer(self)                          # the copy into the library, twice a second
        self.step_timer.timeout.connect(self._tick_step)
        self.step_timer.start(500)
        QTimer.singleShot(0, self.poll_drives)
        QTimer.singleShot(8000, self.check_updates)             # at most once a week, quietly
        self._self_update = None                                # a newer DiscRip on GitHub (selfupdate.Update)
        from discrip import power
        self._restart_guard = power.RestartGuard()              # asks Windows to wait with a restart
        self._opens_again = False                               # Windows opens DiscRip after a restart (encodes wait)
        self._windows_ends = float("-inf")                      # when Windows last asked to restart or shut down
        self._start_auto_update()
        self._version_checked = False                           # GitHub answered: this is the newest, or there's more
        self._show_version()
        self._update_on_quit = False                            # update DiscRip's folder when it closes
        self.restart_after = False                              # start DiscRip again once it has closed
        self._started_on = None                                 # the commit this DiscRip was started from
        threading.Thread(target=self._note_commit, name="commit", daemon=True).start()
        self._server_timer = QTimer(self)                       # films on your server, and notes that are done
        self._server_timer.setInterval(20 * 60 * 1000)
        self._server_timer.timeout.connect(self._look_at_server)
        self._server_timer.start()
        QTimer.singleShot(5000, self._look_at_server)
        self.self_update_timer = QTimer(self)
        self.self_update_timer.timeout.connect(self._look_at_key)
        self.self_update_timer.start(3 * 3600 * 1000)          # every 3 hours
        QTimer.singleShot(15000, self._look_at_key)
        QTimer.singleShot(4000, self._put_shows_away)
        QTimer.singleShot(3000, self._prune_posters)            # posters older than a day go
        QTimer.singleShot(30000, self._names_catch_up)          # episode checks that were cut off, old warnings
        if cfg.imdb.enabled:                                    # IMDb data files, in the background
            QTimer.singleShot(20000, lambda: __import__("discrip.imdb").imdb.ensure_index(self.cfg.cache_dir))
        self.refresh_queue()
        self.refresh_session()
        self._series_on_again()
        if start_encoder:
            self.start_encoder()
        self._report_tools()

    # ------------------------------------------------------------------ layout
    HOW_TO_RIP = ("<b>How to rip:</b> put a disc in the drive, wait for <i>Disc inserted</i>, then press "
                  "<b>Rip disc</b>. Encoding starts by itself and the finished file lands in your Movies (or TV) "
                  "folder.")
    HOW_NO_DRIVE = ("<b>No disc drive:</b> plug one in and it is found by itself. You can also drop an ISO file or a "
                    "disc folder on this window to rip that.")

    # The side panes' standard widths (the owner's pick, on a screen 1536 wide); the middle takes the rest. A
    # wider screen gives them the same share of the window, a smaller one never makes them narrower than this.
    PANES = [210, 1022, 260]

    def _build_ui(self):
        from PySide6.QtWidgets import QFrame, QScrollArea
        central = QWidget()
        root = self._build_studio_frame(central)    # the middle pane; header and side panes around it

        g = self._build_studio_disc()
        top = self._studio_disc_card
        self.drive_combo = QComboBox()
        self.drive_combo.setMinimumWidth(220)
        self.drive_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.drive_combo.setMinimumContentsLength(24)       # a long drive name is cut, not the window
        self.drive_status = QLabel("Looking for drives…")
        self.drive_status.setWordWrap(True)
        g.addWidget(QLabel("Drive:"), 0, 0)
        g.addWidget(self.drive_combo, 0, 1)
        g.addWidget(self.drive_status, 0, 2, 1, 3)
        g.addWidget(QLabel("Disc is a:"), 1, 0)
        from discrip.gui.resizing import FlowLayout
        modes = FlowLayout(spacing=10)              # "Episodes on disc" goes under the modes when narrow
        self.mode_group = QButtonGroup(self)
        for i, (key, text) in enumerate((("auto", "Detect"), ("movie", "Movie"), ("series", "Series"))):
            rb = QRadioButton(text)
            rb.setProperty("mode", key)
            self.mode_group.addButton(rb, i)
            modes.addWidget(rb)
            if key == "auto":
                rb.setChecked(True)
        eps_box = QWidget()
        eps = QHBoxLayout(eps_box)
        eps.setContentsMargins(16, 0, 0, 0)
        eps_label = QLabel("Episodes on disc:")
        eps_label.setMinimumWidth(eps_label.sizeHint().width())
        eps.addWidget(eps_label)
        self.episodes_spin = QSpinBox()
        self.episodes_spin.setRange(0, 60)
        self.episodes_spin.setSpecialValueText("find out")
        self.episodes_spin.setToolTip("Series: when you know how many episodes the disc has, the play-all title is "
                                      "cut into that many (if they aren't separate titles). Next rip only.")
        eps.addWidget(self.episodes_spin)
        modes.addWidget(eps_box)
        self.film_only_btn = QPushButton("Film only")
        self.film_only_btn.setCheckable(True)
        self.film_only_btn.setToolTip("Pressed in: no bonus films, short films or extras from this disc, just the film "
                                      "(or the episodes), and no questions about the rest. Next rip only.")
        modes.addWidget(self.film_only_btn)
        g.addLayout(modes, 1, 1, 1, 4)
        self.rip_btn = QPushButton("Rip disc")
        self._make_series_button()
        self.need_drive_btn = QPushButton("Need disc drive")     # in place of the rip buttons without a drive
        self.need_drive_btn.setVisible(False)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setEnabled(False)
        self.cancel_btn.setToolTip("Stop ripping, encoding or both. What is ripped already is kept")
        self._make_side_menus()
        # One-time extra language (e.g. a German disc): only for the next "Rip disc".
        self.extra_languages: list[str] = []
        g.addWidget(QLabel("Languages:"), 2, 0)
        langs = QHBoxLayout()                     # the buttons keep their size; the languages' text may be cut
        self.lang_label = QLabel()
        self.lang_label.setTextFormat(Qt.RichText)
        self.lang_label.setMinimumWidth(1)
        langs.addWidget(self.lang_label, 1)
        self.extra_lang_btn = QPushButton("Extra language…")
        self.extra_lang_btn.setToolTip("Keep one more language (audio + subtitles) on the next rip only")
        langs.addWidget(self.extra_lang_btn)
        self.clear_lang_btn = QPushButton("Clear")
        self.clear_lang_btn.setToolTip("Back to the languages and subtitle rules from Settings")
        langs.addWidget(self.clear_lang_btn)
        self.subtitle_pick: list[int] = []
        self.disc_subs_btn = QPushButton("Check subtitles on disc…")
        self.disc_subs_btn.setToolTip("Rip a 4-minute sample, look at every subtitle track (and play it in VLC), "
                                      "then pick the one the next rip keeps")
        langs.addWidget(self.disc_subs_btn)
        g.addLayout(langs, 2, 1, 1, 4)
        # Rip later: start at a clock time or after a wait
        self.rip_at = None
        self.rip_later_label = QLabel()
        self.rip_later_label.setMinimumWidth(1)
        g.addWidget(self.rip_later_label, 3, 0, 1, 2)
        self.rip_later_btn = QPushButton("Rip later…")
        self.rip_later_btn.setToolTip("Rip the disc in the drive at a time you choose, or after a wait")
        self._show_languages()
        g.setColumnStretch(2, 0)
        # "Finish setting up" checklist: only visible while something required is missing.
        self.setup_box = QGroupBox("Finish setting up")
        self.setup_box.setStyleSheet("QGroupBox { font-weight: bold; }")
        sl = QVBoxLayout(self.setup_box)
        self.setup_label = QLabel()
        self.setup_label.setTextFormat(Qt.RichText)
        self.setup_label.setWordWrap(True)
        sl.addWidget(self.setup_label)
        sb = QHBoxLayout()
        self.setup_settings_btn = QPushButton("Open Settings…")
        self.setup_recheck_btn = QPushButton("Check again")
        self.setup_hide_btn = QPushButton("Don't show again")
        self.setup_hide_btn.clicked.connect(self._hide_missing_tools)
        sb.addWidget(self.setup_settings_btn)
        sb.addWidget(self.setup_recheck_btn)
        sb.addWidget(self.setup_hide_btn)
        sb.addStretch()
        sl.addLayout(sb)
        root.addWidget(self.setup_box)
        root.addWidget(top)
        self.help_label = QLabel(self.HOW_TO_RIP)
        self.help_label.setWordWrap(True)
        root.addWidget(self.help_label)

        prog = QGroupBox("")
        pg = QGridLayout(prog)
        self.timeline_label = QLabel("Put a disc in and press <b>Rip disc</b>.")
        self.timeline_label.setTextFormat(Qt.RichText)
        big = self.timeline_label.font()
        big.setPointSizeF(big.pointSizeF() * 1.35)
        self.timeline_label.setFont(big)
        self.rip_label = QLabel("Ripping: idle")
        self.rip_bar = QProgressBar()
        self.rip_bar.setMinimumHeight(26)
        self.enc_label = QLabel("Encoding: idle")
        self.enc_bar = QProgressBar()
        self.enc_bar.setMinimumHeight(26)
        self.total_label = QLabel("")
        self.total_label.setMinimumWidth(1)
        # posters: the disc being ripped next to the rip bar, the title being encoded next to the encode bar
        self.rip_poster = QLabel()
        self._plain_palette = None             # the window's colours before the poster tint
        self._poster_colour = None
        self._show_choice = None               # Wrong show, picked while a disc rips
        self._skip_title = pipeline.SkipTitle()  # Skip this title, on a bad disc
        self._rip_trouble = ""                 # the drive stuck on a bad spot (rip bar red)
        self._reread_since = None              # when the drive started re-reading the spot it is on
        self.enc_poster = QLabel()
        for lab in (self.rip_poster, self.enc_poster):
            lab.setFixedWidth(80)
            lab.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        self.poster_label = self.rip_poster
        self._enc_poster_for = None        # (name, year, kind) the encode poster shows
        self._bar_done = {}                # bar -> finished (green)
        self._rip_suspect = ""             # why the last rip may have gone wrong (both bars red)
        self._enc_suspect = ""             # why an encode of this disc may have gone wrong
        self._stuck = ""                   # "looks stuck" note, worked out on each queue refresh
        self._rip_moved = None             # (fraction, monotonic time it last changed) of the running rip
        self._enc_moved = None             # (job id, fraction, time) of the running encode
        self._enc_fraction = ("", None)    # (job id, how far) of the running encode
        for lab in (self.rip_label, self.enc_label):
            f = lab.font()
            f.setPointSizeF(f.pointSizeF() * 1.15)
            lab.setFont(f)
        self._prog_box = prog
        self._build_progress_new(pg)
        self.set_poster_size(self.cfg.behavior.poster_size)
        root.addWidget(prog)
        self._disc = None                  # timeline of the current/last disc
        self._add_titles = None            # what you add to the disc that rips (addtitles.AddTitles)
        self._disc_rows = []               # the rows of the This disc tab
        self._disc_plans = []              # the episode review's plans of that disc (This disc tab)
        self._info = {}                    # what the info card shows of that disc (film facts, episode list)
        self._rip_fraction = 0.0
        self._enc_rate = None              # encoding seconds per second of video, from the running encode
        self._enc_seen: dict = {}          # job id -> (start time, first fraction)
        self._enc_eta = None
        self._rip_eta = EtaEstimator()     # guesses the time left of the running rip
        self.setAcceptDrops(True)

        self.tabs = QTabWidget()
        # queue tab
        qw = QWidget()
        ql = QVBoxLayout(qw)
        self.queue_table = QueueTable(0, len(self.QUEUE_COLUMNS))
        self.queue_table.moved.connect(self._move_jobs)
        self.queue_table.setHorizontalHeaderLabels(self.QUEUE_COLUMNS)
        self.queue_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.queue_table.verticalHeader().hide()
        hh = self.queue_table.horizontalHeader()
        for c in range(5):                     # Status, Name, Length, Size, Encoded fit their text
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.Stretch)      # Destination takes the rest
        from discrip.gui.queueinfo import COLUMNS_FILE, ColumnChooser
        self.queue_columns = ColumnChooser(self.queue_table, "queue", self.cfg.state_dir / COLUMNS_FILE)
        ql.addLayout(self._build_queue_filter())
        ql.addWidget(self.queue_table)
        from discrip.gui.resizing import FlowLayout
        qb = FlowLayout()                       # the buttons go on in a second row in a narrow window
        self.add_files_btn = QPushButton("Add files…")
        self.add_files_btn.setToolTip("Encode video files you already have (a folder: File > Add a folder…). "
                                      "You can also drop files or folders on the window.")
        self.add_files_btn.clicked.connect(self.add_files_clicked)
        self.retry_btn = QPushButton("Retry failed")
        self.fix_btn = QPushButton("Try again")          # a failed row is selected: the button that fixes it
        self.fix_btn.setVisible(False)
        self.clear_failed_btn = QPushButton("Clear failed")
        self.clear_failed_btn.setToolTip("Remove failed encodes from the list (raw files that are left stay on disk)")
        self.clear_btn = QPushButton("Clear finished")
        self.rename_job_btn = QPushButton("Rename…")
        self.rename_job_btn.setToolTip("Change the file name of the selected encode")
        self.undo_rename_btn = QPushButton("Undo rename")
        self.undo_rename_btn.setToolTip("Give the selected encode the name it had before you renamed it")
        self.undo_rename_btn.setVisible(False)           # only for an encode you renamed
        self.xxx_job_btn = QPushButton("Add XXX warning")
        self.xxx_job_btn.setToolTip("Join your XXX warning video onto the start of the selected film(s), and "
                                    "put \" - XXX\" after the name (right after the encode, or now if it's done)")
        self.xxx_job_btn.clicked.connect(lambda: self.add_xxx(self.selected_jobs()))
        self.remove_job_btn = QPushButton("Remove")
        self.remove_job_btn.setToolTip("Remove the selected encode from the list (no files are deleted)")
        for b in (self.add_files_btn, self.fix_btn, self.retry_btn, self.clear_failed_btn, self.clear_btn, self.rename_job_btn,
                  self.undo_rename_btn,
                  self.xxx_job_btn, self.remove_job_btn):
            qb.addWidget(b)
        self.queue_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.shutdown_box = QCheckBox("Shut down the PC when everything is done")
        self.shutdown_box.setToolTip("When the rip and every encode are finished, Windows shuts down after a "
                                     "60-second warning (you can cancel it).")
        self._work_seen = False
        self._shutdown_until = 0.0             # the countdown to the shutdown runs until then
        self._shutdown_again = 0.0             # Windows didn't take it: asked again then
        self._shutdown_tries = 0
        self.notes_btn = QPushButton("Notes…")
        self.notes_btn.setToolTip("A little notepad for mistakes you spot, to fix later (saved as you type)")
        self.notes_btn.clicked.connect(self.show_notes)
        self._notes = None
        from discrip.gui.newview import PopMark
        self.notes_mark = PopMark()                     # in the top bar while there is something in the notes
        self.notes_mark.clicked.connect(self._open_marked)
        self._marked = {"yours": False, "discrip": False}
        self.discrip_notes_btn = QPushButton("DiscRip's notes")
        self.discrip_notes_btn.setToolTip("What DiscRip has for you to do yourself, for example a DVD version to "
                                          "delete now that you have the film from Blu-ray")
        self.discrip_notes_btn.clicked.connect(self.show_discrip_notes)
        self._discrip_notes = None
        self.mail_box = QCheckBox("E-mail me when the encodes are done")
        self.mail_box.setToolTip("One e-mail when every encode in the queue has finished (address and app "
                                 "password: Settings > Behaviour). Stays on until you untick it.")
        self.mail_box.setChecked(self.cfg.email.enabled)
        self.mail_box.toggled.connect(self.toggle_mail)
        ql.addLayout(qb)
        self.tabs.addTab(qw, "Encode queue")
        # series tab
        sw = QWidget()
        sl = QVBoxLayout(sw)
        self.session_label = QLabel()
        self.session_label.setTextFormat(Qt.RichText)
        self.session_label.setAlignment(Qt.AlignTop)
        self.session_label.setWordWrap(True)
        session_scroll = QScrollArea()             # a long season scrolls here; it never makes the window wider
        session_scroll.setWidget(self.session_label)
        session_scroll.setWidgetResizable(True)
        session_scroll.setFrameShape(QFrame.NoFrame)
        session_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sl.addWidget(session_scroll, 1)
        from discrip.gui.resizing import FlowLayout
        sb = FlowLayout()
        self.start_session_btn = QPushButton("Start session…")
        self.continue_session_btn = QPushButton("Continue a show…")
        self.continue_session_btn.setToolTip("Carry on with a show you ripped before: see which episodes are "
                                             "missing from your library and which disc they are on")
        self.end_session_btn = QPushButton("End session")
        self.rename_session_btn = QPushButton("Rename…")
        self.rename_session_btn.setToolTip("Change the show name or season of this session")
        self.review_btn = QPushButton("Review waiting discs…")
        for b in (self.start_session_btn, self.continue_session_btn, self.rename_session_btn, self.end_session_btn, self.review_btn):
            sb.addWidget(b)
        sl.addLayout(sb)
        self.tabs.addTab(sw, "Series")
        # log tab
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.tabs.addTab(self.log_view, "Log")
        self._build_new_tabs()
        for i in range(self.tabs.count()):         # a tab you aren't looking at has no say in the window's width
            self.tabs.widget(i).setMinimumWidth(1)
        root.addWidget(self.tabs, 1)
        self._fill_studio_panes()
        self.setCentralWidget(central)
        self._make_resizable()
        self._fit_width()
        QTimer.singleShot(2000, self._prepare_xxx_card)
        self._let_shrink = _LetTextShrink(self)
        QApplication.instance().installEventFilter(self._let_shrink)
        # The window keeps the size the user gave it: what's inside never makes it grow by itself.
        self.layout().setSizeConstraint(QLayout.SetNoConstraint)
        self._smallest()

        menu = self.menuBar().addMenu("&File")
        act = QAction("Check &subtitles in a file…", self)
        act.triggered.connect(lambda: self.check_subtitles())
        menu.addAction(act)
        act = QAction("&Translate subtitles in a file…", self)
        act.setToolTip("English subtitles to Danish, or Danish to English, as a new track in the file")
        act.triggered.connect(lambda: self.translate_subtitles())
        menu.addAction(act)
        act = QAction("&Add files to encode…", self)
        act.triggered.connect(self.add_files_clicked)
        menu.addAction(act)
        act = QAction("Add a &folder to encode…", self)
        act.triggered.connect(self.add_folder_clicked)
        menu.addAction(act)
        act = QAction("&Undo last show change…", self)
        act.setToolTip("Wrong poster? picked the wrong show: every file gets its old name back")
        act.triggered.connect(lambda: self.undo_show_change())
        menu.addAction(act)
        self.undo_show_act = act
        act = QAction("&Settings…", self)
        act.triggered.connect(self.open_settings)
        menu.addAction(act)
        act = QAction("Check for tool &updates…", self)
        act.triggered.connect(lambda: self.check_updates(quiet=False))
        menu.addAction(act)
        act = QAction("Set up this &PC…", self)
        act.setToolTip("Install or update MakeMKV, HandBrake and the rest, and load the presets")
        act.triggered.connect(self.setup_pc)
        menu.addAction(act)
        act = QAction("&Continue a show…", self)
        act.triggered.connect(self.continue_show)
        menu.addAction(act)
        self.continue_act = act
        act = QAction("&Notes…", self)
        act.triggered.connect(self.show_notes)
        menu.addAction(act)
        menu.addSeparator()
        act = QAction("A&bout DiscRip…", self)
        act.triggered.connect(self.show_about)
        menu.addAction(act)
        self.about_act = act
        act = QAction("&Quit", self)
        act.triggered.connect(self.quit_app)
        menu.addAction(act)
        self._build_studio_menus()
        self._make_shortcuts()

    def _build_studio_menus(self):
        """The studio window's menus (File, Disc, Queue, Settings, Help) sit in its top bar, by the name,
        instead of a menu bar of their own."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtWidgets import QToolButton
        bar = self.menuBar()

        def add(title, items):
            m = bar.addMenu(title)
            for text, slot in items:
                if text is None:
                    m.addSeparator()
                    continue
                a = QAction(text, self)
                a.triggered.connect(slot)
                m.addAction(a)
            return m
        add("&Disc", (("&Rip disc\tCtrl+R", self.rip_btn.click),
                      ("&Start / stop a series", self.series_btn.click),
                      ("&Pause / Resume both\tCtrl+P", self._press_pause),
                      ("Rip &later…", self.rip_later_btn.click),
                      (None, None), ("&Continue a show…", self.continue_show),
                      (None, None), ("Films and shows on my &server…", self.show_server_films),
                      ("&Movies in shows…", self.show_films_in_shows),
                      (None, None), ("&Extra language…", self.extra_lang_btn.click),
                      ("Check &subtitles on disc…", self.disc_subs_btn.click),
                      ("Copy disc &info for help", self.copy_disc_info)))
        queue_menu = add("&Queue", (("&Add files…", self.add_files_clicked), ("Add a &folder…", self.add_folder_clicked),
                       (None, None), ("&Retry failed", self.retry_btn.click),
                       ("Clear &failed", self.clear_failed_btn.click), ("Clear fi&nished", self.clear_btn.click)))
        self.undo_forget_act = QAction("&Undo Forget this disc", self)
        self.undo_forget_act.triggered.connect(self.undo_forget)
        queue_menu.addAction(self.undo_forget_act)
        queue_menu.aboutToShow.connect(lambda: self.undo_forget_act.setEnabled(
            pipeline.forgotten_disc(self.cfg) is not None))
        queue_menu.addSeparator()
        act = QAction("Encode the &shortest first", self)
        act.setCheckable(True)
        act.setChecked(self.cfg.behavior.shortest_first)
        act.setToolTip("Many episodes are finished early, instead of one long film first")
        act.toggled.connect(self.set_shortest_first)
        queue_menu.addAction(act)
        self.shortest_act = act
        add("&Settings", (("&Settings…\tCtrl+,", self.open_settings),
                          ("Check for tool &updates…", lambda: self.check_updates(quiet=False)),
                          ("Set up this &PC…", self.setup_pc), (None, None),
                          ("Save everything for a &new PC…", self.save_for_new_pc),
                          ("&Read everything from another PC…", self.read_other_pc)))
        repo = "https://github.com/mikk720h/dshbn"
        add("&Help", (("&Guide\tF1", self.show_guide), (None, None),
                      ("&Project page", lambda: QDesktopServices.openUrl(QUrl(repo))),
                      ("&New versions", lambda: QDesktopServices.openUrl(QUrl(repo + "/releases"))),
                      ("&Report a problem", lambda: QDesktopServices.openUrl(QUrl(repo + "/issues"))),
                      (None, None), ("&Close and install new things", self.install_new_things),
                      ("Put DiscRip on the &desktop", self.put_on_desktop),
                      (None, None), ("&Keyboard shortcuts…", self.show_shortcuts)))
        # greyed out without a disc drive (_show_need_drive)
        self._drive_actions = [a for a in bar.actions()[1].menu().actions()
                               if a.text().startswith(("&Rip disc", "&Start / stop", "Rip &later", "Check &subtitles"))]
        self.studio_menu_buttons = []
        at = self._studio_header.indexOf(self._title_box) + 1
        for i, a in enumerate(bar.actions()):
            b = QToolButton()
            b.setText(a.text())
            b.setMenu(a.menu())
            b.setPopupMode(QToolButton.InstantPopup)
            b.setAutoRaise(True)
            b.setObjectName("menu")
            self._studio_header.insertWidget(at + i, b)
            self.studio_menu_buttons.append(b)
        self._studio_header.insertSpacing(at, 12)
        bar.hide()                                       # the menus are in the top bar now

    # Keys that work anywhere in the window (shown in the menus too). A plain letter would go off while you type
    # in a box, so they all hold Ctrl; Delete only works while the encode queue has the focus.
    SHORTCUTS = (("F1", "The guide"), ("Ctrl+R", "Rip disc"), ("Ctrl+P", "Pause / Resume both"),
                 ("Ctrl+,", "Settings"), ("Ctrl+N", "Notes"), ("Ctrl+1 … Ctrl+6", "Go to a tab"),
                 ("Ctrl+F", "Search the encode queue"),
                 ("Delete", "Remove the selected encode from the queue"), ("Ctrl+Q", "Quit"))

    def _press_pause(self):
        if self.pause_btn.isEnabled():
            self.toggle_pause()

    def _make_shortcuts(self):
        from PySide6.QtGui import QKeySequence, QShortcut

        def key(keys, slot, parent=self, context=Qt.WindowShortcut):
            sc = QShortcut(QKeySequence(keys), parent, activated=slot)
            sc.setContext(context)
            return sc

        def press(button):
            if button.isEnabled():                      # a greyed-out button stays greyed out
                button.click()

        key("Ctrl+R", lambda: press(self.rip_btn))
        key("Ctrl+P", self._press_pause)
        key("Ctrl+,", self.open_settings)
        key("Ctrl+N", self.show_notes)
        key("Ctrl+Q", self.quit_app)
        key("F1", self.show_guide)
        key("Ctrl+F", self._focus_queue_search)
        for n in range(1, 10):
            key(f"Ctrl+{n}", lambda i=n - 1: self.tabs.setCurrentIndex(i) if i < self.tabs.count() else None)
        key(QKeySequence.Delete, lambda: press(self.remove_job_btn), self.queue_table,
            Qt.WidgetWithChildrenShortcut)

    def _focus_queue_search(self):
        self.tabs.setCurrentWidget(self.queue_table.parentWidget())
        self.queue_search.setFocus()
        self.queue_search.selectAll()

    def show_shortcuts(self):
        rows = "".join(f"<tr><td><b>{k}</b>&nbsp;&nbsp;</td><td>{what}</td></tr>" for k, what in self.SHORTCUTS)
        QMessageBox.information(self, "Keyboard shortcuts", f"<table>{rows}</table>")

    def show_notes(self):
        """The notepad for mistakes to fix later; one window, brought to the front when open already."""
        from discrip.gui.dialogs import NotesDialog
        if self._notes is None:
            def disc():
                d = getattr(self, "_disc", None) or {}
                return d.get("name") or d.get("label") or ""
            self._notes = NotesDialog(self.cfg.state_dir / "notes.txt", disc, self, self._mark_notes)
        self._notes.show()
        self._notes.raise_()
        self._notes.activateWindow()

    def _mark_notes(self, text: str | None = None):
        """The question mark in the top bar pops in and out as long as there is something in your notes."""
        if text is None:
            try:
                text = (self.cfg.state_dir / "notes.txt").read_text(encoding="utf-8")
            except (OSError, ValueError):
                text = ""
        self._show_mark("yours", bool(text.strip()))

    def _show_mark(self, whose: str, on: bool):
        """The question mark is there for your notes, for DiscRip's notes, or for both."""
        self._marked[whose] = on
        names = [name for name, there in (("your notes", self._marked["yours"]),
                                          ("DiscRip's notes", self._marked["discrip"])) if there]
        self.notes_mark.setToolTip(f"There is something in {' and in '.join(names)}. Click to open; Cut there copies "
                                   "it and empties the notes.")
        self.notes_mark.setVisible(bool(names))

    def _open_marked(self):
        """The window with something in it; both when both have something."""
        both = dict(self._marked)
        if both["discrip"]:
            self.show_discrip_notes()
        if both["yours"]:
            self.show_notes()

    def _put_shows_away(self):
        """Seasons that ended a while ago go into one archive file, so DiscRip has less to read."""
        try:
            n = self._store().put_away()
        except Exception as exc:  # noqa: BLE001 - only tidying
            log.debug("sessions weren't put away: %s", exc)
            return
        if n:
            log.info("%d finished season%s put away (still there when you continue the show)", n, "s" if n > 1 else "")

    def show_discrip_notes(self):
        """DiscRip's own notes to you, beside your notepad."""
        from discrip.gui.discripnotes import DiscripNotesDialog
        if self._discrip_notes is None:
            self._discrip_notes = DiscripNotesDialog(self.cfg.state_dir, self._count_notes, self)
        self._discrip_notes.fill()
        self._discrip_notes.show()
        self._discrip_notes.raise_()
        self._discrip_notes.activateWindow()

    def _subtitle_note(self, lang, candidates):
        """A DVD whose subtitle languages can't be told: the rip goes on with all of them, and you get a note."""
        from discrip import notes
        from discrip.tracks import lang_name
        d = self._disc or {}
        notes.add(self.cfg.state_dir, f"{d.get('name') or d.get('label') or 'A disc'}: DiscRip couldn't tell which "
                  f"subtitle is the {lang_name(lang)} one, so it kept all {len(candidates)}. File, Check subtitles "
                  "shows them.")

    def _count_notes(self):
        """How many notes wait, on the button."""
        from discrip import notes
        n = len(notes.load(self.cfg.state_dir))
        self.discrip_notes_btn.setText(f"DiscRip's notes ({n})" if n else "DiscRip's notes")
        self._show_mark("discrip", bool(n))
        if self._discrip_notes is not None and self._discrip_notes.isVisible() \
                and len(self._discrip_notes.boxes) != n:
            QTimer.singleShot(0, self._discrip_notes.fill)       # not while one of its boxes is being ticked

    def show_server_films(self):
        """The films and shows on your server and what each is from. A list to read: nothing on the server is changed."""
        from discrip.gui.serverfilmsdialog import ServerFilmsDialog
        from discrip import serverfilms
        if not serverfilms.source(self.cfg):
            QMessageBox.information(self, "Films and shows on my server", "DiscRip doesn't know what is on your server. "
                                    "Fill in Jellyfin's address and login in Settings, Behaviour, or choose the "
                                    "folder they are in. DiscRip only reads the list. It never changes, moves or "
                                    "deletes anything.")
            return
        d = ServerFilmsDialog(self.cfg, self)
        d.setAttribute(Qt.WA_DeleteOnClose)
        d.show()

    def _look_at_server(self):
        """The list of films on the server is brought up to date in the background, and notes about DVD versions
        you have deleted go away."""
        import threading
        from discrip import serverfilms
        cfg, bridge, queue = self.cfg, self.bridge, self.queue

        def work():
            serverfilms.films(cfg)
            serverfilms.tidy_notes(cfg)
            try:
                from discrip import nameslater
                nameslater.look_again(cfg, queue)        # films ripped while TMDB was away
            except Exception as exc:  # noqa: BLE001 - tried again in an hour
                log.debug("names weren't looked up again: %s", exc)
            try:
                bridge.queue_changed.emit()
            except RuntimeError:                         # the window is closed
                pass
        threading.Thread(target=work, name="server-films", daemon=True).start()

    def put_on_desktop(self):
        """Help → Put DiscRip on the desktop: a shortcut with DiscRip's icon."""
        from discrip import shortcut
        try:
            problem = shortcut.make(shortcut.icon_file(save_icon))
        except OSError as exc:
            problem = str(exc)
        if problem:
            QMessageBox.warning(self, "Put DiscRip on the desktop", f"The shortcut couldn't be made: {problem}")
        else:
            QMessageBox.information(self, "Put DiscRip on the desktop",
                                    "Start DiscRip is on your desktop. Double-click it to open DiscRip.")

    def make_start_file(self):
        """Start DiscRip with the icon, in DiscRip's own folder (in the background, at every start)."""
        from discrip import shortcut
        if sys.platform != "win32" or shortcut.target() is None or getattr(sys, "frozen", False):
            return
        try:
            icon = shortcut.icon_file(save_icon)
        except OSError as exc:
            log.info("DiscRip's icon couldn't be saved: %s", exc)
            return
        from discrip.gui import taskbar
        taskbar.set_pin(int(self.winId()), shortcut.target(), icon)
        threading.Thread(target=shortcut.beside_program, args=(icon,), name="shortcut", daemon=True).start()

    def show_guide(self):
        """Help → Guide (F1): the whole guide in a window, with chapters and search."""
        from discrip.gui.guide import GuideWindow
        if getattr(self, "_guide", None) is None:
            self._guide = GuideWindow(self)
        self._guide.show()
        self._guide.raise_()
        self._guide.activateWindow()
        self._guide.search.setFocus()

    def show_about(self):
        from discrip.gui.dialogs import AboutDialog
        AboutDialog(self.cfg.source, self).exec()

    def _build_progress_new(self, pg):
        """Ripping on the left, encoding on the right, each with its own poster; the disc's steps
        and the time it should all be done underneath."""
        from PySide6.QtWidgets import QFrame
        from discrip.gui.newview import StepStrip
        self.timeline_label.hide()                 # still kept up to date; the step strip shows it
        self.rip_title = QLabel("Put a disc in")
        self.enc_title = QLabel("Nothing to encode")
        self.rip_sub, self.enc_sub = QLabel(""), QLabel("")
        for t in (self.rip_title, self.enc_title):
            f = t.font()
            f.setPointSizeF(f.pointSizeF() * 1.3)
            f.setBold(True)
            t.setFont(f)
            t.setWordWrap(True)
        for t in (self.rip_sub, self.enc_sub):
            t.setStyleSheet("color: palette(placeholder-text);")
            t.setWordWrap(True)
        self._poster_boxes = []
        sides = QHBoxLayout()
        self._sides = sides                       # Ripping beside Encoding; above it in a narrow window
        for head, poster, title, sub, label, bar in (
                ("Ripping", self.rip_poster, self.rip_title, self.rip_sub, self.rip_label, self.rip_bar),
                ("Encoding", self.enc_poster, self.enc_title, self.enc_sub, self.enc_label, self.enc_bar)):
            box = QFrame()
            box.setFrameShape(QFrame.StyledPanel)
            box.setAutoFillBackground(True)
            if head == "Ripping":
                self.rip_box = box
            v = QVBoxLayout(box)
            h = QLabel(f"<b>{head}</b>")
            h.setStyleSheet("color: palette(placeholder-text);")
            top = QHBoxLayout()
            top.addWidget(h)
            top.addStretch()
            v.addLayout(top)
            row = QHBoxLayout()
            if head == "Ripping":                   # you can see on the poster that it's the wrong show
                self.wrong_btn = QPushButton("Wrong poster?")
                self.wrong_btn.setToolTip("Not this disc's show? Pick the right one from a list of five. Names, "
                                          "episode titles and files change to it; the rip goes on.")
                self.wrong_btn.clicked.connect(self.wrong_show)
                self.wrong_btn.setVisible(False)
                top.addWidget(self.wrong_btn)       # by the heading: the poster has the whole height
                poster.mousePressEvent = lambda _e: self.wrong_btn.isVisible() and self.wrong_show()
            row.addWidget(poster, 0, Qt.AlignTop)
            texts = QVBoxLayout()
            texts.addWidget(title)
            texts.addWidget(sub)
            label.setWordWrap(True)
            texts.addWidget(label)
            texts.addStretch()
            texts.addWidget(bar)                        # the bar beside the poster, not across it
            from discrip.gui.newview import StatRow
            if head == "Ripping":                       # Speed · Time left · Re-reads · Started
                self.rip_stats = StatRow(["Speed", "Time left", "Re-reads", "Started"])
                self.rip_stats.values["Time left"].setToolTip("For the title being ripped now")
                self.rip_disc_left = QLabel("")         # a line of its own: a fifth number made the window too wide
                self.rip_disc_left.setToolTip("Everything still to be ripped from this disc. The time is a guess "
                                              "from the speed so far.")
                self.rip_disc_left.setMinimumWidth(1)
                self.rip_disc_left.setVisible(False)
                texts.addWidget(self.rip_stats)
                texts.addWidget(self.rip_disc_left)
            else:                                       # Speed · Time left · Size · Started
                self.enc_stats = StatRow(["Speed", "Time left", "Size", "Started"])
                self.enc_stats.values["Started"].setToolTip("When this encode began")
                texts.addWidget(self.enc_stats)
            if head == "Ripping":                       # shown while the rip bar is red (a bad disc)
                self.trouble_row = QWidget()
                tr = QHBoxLayout(self.trouble_row)
                tr.setContentsMargins(0, 0, 0, 0)
                self.skip_btn = QPushButton("Skip for now")
                self.skip_btn.setToolTip("Leave this title for now and go on with the next one. Put the disc in again later "
                                         "and only this title is ripped again")
                self.skip_btn.clicked.connect(self.skip_title)
                self.stop_rip_btn = QPushButton("Stop ripping")
                self.stop_rip_btn.setToolTip("Stop this disc; what is ripped already is still encoded")
                self.stop_rip_btn.clicked.connect(self.stop_ripping)
                tr.addWidget(self.skip_btn)
                tr.addWidget(self.stop_rip_btn)
                tr.addStretch()
                self.trouble_row.setVisible(False)
                texts.addWidget(self.trouble_row)
            row.addLayout(texts, 1)
            v.addLayout(row)
            self._poster_boxes.append(box)
            sides.addWidget(box, 1)
        bottom = QHBoxLayout()
        self.steps = StepStrip()
        bottom.addWidget(self.steps)
        bottom.addStretch()
        bottom.addWidget(self.total_label)
        pg.addLayout(bottom, 0, 0)
        pg.addLayout(sides, 1, 0)
        pg.setColumnStretch(0, 1)
        from discrip.gui.newview import RUN_BAR_STYLE
        for bar in (self.rip_bar, self.enc_bar):      # working = blue (green only once it is done)
            bar.setStyleSheet(RUN_BAR_STYLE)

    # ------------------------------------------------------------------ studio window
    def _build_studio_frame(self, central):
        """A bar of buttons along the top; under it the drives and queue (left), the disc (middle)
        and its files, encode settings and season (right). Returns the middle pane's layout."""
        from PySide6.QtWidgets import QFrame
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        bar = QFrame()
        bar.setObjectName("studioHeader")
        self._studio_header = QHBoxLayout(bar)
        self._studio_header.setContentsMargins(14, 8, 14, 8)
        outer.addWidget(bar)
        from PySide6.QtWidgets import QSplitter
        body = QSplitter(Qt.Horizontal)               # drag the gaps to make a pane wider
        body.setContentsMargins(10, 10, 10, 10)
        body.setHandleWidth(12)
        body.setChildrenCollapsible(False)
        from PySide6.QtWidgets import QScrollArea
        from discrip.gui.resizing import FitHeight
        panes, self._studio_panes = [], []
        # Each pane scrolls when the window is too small for it, instead of squeezing its buttons and
        # boxes on top of each other (a window that isn't full screen).
        for width in (250, 0, 300):
            w = QWidget() if width else FitHeight()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(0, 0, 0, 0)
            area = QScrollArea()
            area.setWidget(w)
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.NoFrame)
            area.viewport().setAutoFillBackground(False)
            w.setAutoFillBackground(False)
            if width:
                area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                area.setMinimumWidth(width - 40)
                w.setMinimumWidth(width - 60)           # room for the pane's own scroll bar
            body.addWidget(area)
            body.setStretchFactor(body.count() - 1, 0 if width else 1)
            panes.append(lay)
            self._studio_panes.append(area)
        body.setSizes(self.PANES)
        self._studio_left, root, self._studio_right = panes
        self.studio_splitter = body
        outer.addWidget(body, 1)
        self.log_tail = QLabel("")                  # the log's last three lines; click: the Log tab
        self.log_tail.setObjectName("logTail")
        self.log_tail.setTextFormat(Qt.RichText)
        self.log_tail.setContentsMargins(14, 4, 14, 6)
        self.log_tail.setCursor(Qt.PointingHandCursor)
        self.log_tail.setToolTip("The log's last lines: click to see all of it")
        self.log_tail.mousePressEvent = lambda e: self.tabs.setCurrentWidget(self.log_view)
        outer.addWidget(self.log_tail)
        central.setStyleSheet(STUDIO_STYLE)
        return root

    def _make_resizable(self):
        """Drag columns wider, drag the panes, Ctrl + scroll (or Ctrl +/-/0) for bigger text: back to
        normal on another tab, unless Settings keeps the sizes."""
        from PySide6.QtGui import QKeySequence, QShortcut
        from discrip.gui.resizing import Resizer
        self.resizer = Resizer(self, self.tabs, lambda: self.cfg.behavior.keep_sizes,
                               self.cfg.state_dir / "layout.json", getattr(self, "studio_splitter", None),
                               split_default=self.PANES)
        for keys, step in (("Ctrl++", 1), ("Ctrl+=", 1), ("Ctrl+-", -1), ("Ctrl+0", 0)):
            QShortcut(QKeySequence(keys), self, activated=lambda s=step: self.resizer.step(None, s))

    def _build_studio_disc(self):
        """The disc card: the live disc with its progress ring, the show's name, then the controls.
        Returns the grid the controls go in."""
        from PySide6.QtWidgets import QFrame
        from discrip.gui.newview import WORK_C, RingDisc
        card = QFrame()
        card.setObjectName("card")
        self._studio_disc_card = card
        outer = QHBoxLayout(card)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(18)
        col = QVBoxLayout()
        self.disc_spin = RingDisc(132)          # turns while the drive reads; the ring = how much is done
        self.disc_pct = QLabel("")
        self.disc_pct.setAlignment(Qt.AlignHCenter)
        self.disc_pct.setStyleSheet(f"color: {WORK_C};")
        col.addWidget(self.disc_spin, 0, Qt.AlignHCenter)
        col.addWidget(self.disc_pct)
        col.addStretch()
        outer.addLayout(col)
        right = QVBoxLayout()
        right.setSpacing(6)
        self.disc_name = QLabel("Put a disc in")
        f = self.disc_name.font()
        f.setPointSizeF(f.pointSizeF() * 1.9)
        f.setBold(True)
        self.disc_name.setFont(f)
        self.disc_name.setWordWrap(True)
        self.disc_note = QLabel("")
        self.disc_note.setStyleSheet("color: palette(placeholder-text);")
        self.disc_note.setWordWrap(True)
        head = QHBoxLayout()
        head.addWidget(self.disc_name, 1)
        self.studio_wrong_btn = QPushButton("Wrong show?")
        self.studio_wrong_btn.setToolTip("Not this disc's show? Pick the right one from a list of five")
        self.studio_wrong_btn.clicked.connect(self.wrong_show)
        self.studio_wrong_btn.setVisible(False)
        head.addWidget(self.studio_wrong_btn, 0, Qt.AlignTop)
        self.studio_xxx_btn = QPushButton("Add XXX warning")
        self.studio_xxx_btn.setToolTip("Join your XXX warning video onto the start of this film, and put "
                                       "\" - XXX\" after its name (Settings → Behaviour: the video)")
        self.studio_xxx_btn.clicked.connect(self.xxx_this_disc)
        self.studio_xxx_btn.setVisible(False)
        head.addWidget(self.studio_xxx_btn, 0, Qt.AlignTop)
        self.studio_danish_btn = QPushButton("Find Danish subtitles")
        self.studio_danish_btn.setToolTip("When the encode is done, DiscRip looks for Danish subtitles on OpenSubtitles.com. "
                                          "If none fit, a computer translates the English ones. They are put in a file next "
                                          "to the movie. Press again to cancel.")
        self.studio_danish_btn.clicked.connect(self.danish_this_disc)
        self.studio_danish_btn.setVisible(False)
        head.addWidget(self.studio_danish_btn, 0, Qt.AlignTop)
        right.addLayout(head)
        self.next_disc_label = QLabel("")          # after an eject: which disc goes in now
        self.next_disc_label.setTextFormat(Qt.PlainText)
        f = self.next_disc_label.font()
        f.setPointSizeF(f.pointSizeF() * 2.4)
        f.setBold(True)
        self.next_disc_label.setFont(f)
        self.next_disc_label.setWordWrap(True)
        self.next_disc_label.setVisible(False)
        right.addWidget(self.next_disc_label)
        right.addWidget(self.disc_note)
        self.disc_sure = QLabel("")                # how sure DiscRip is of the name, and why (sure.py)
        self.disc_sure.setTextFormat(Qt.RichText)
        self.disc_sure.setWordWrap(True)
        self.disc_sure.setVisible(False)
        right.addWidget(self.disc_sure)
        boxes = QHBoxLayout()                    # Found by · Episodes on disc · Original language · Format
        boxes.setSpacing(8)
        self.disc_boxes = {}
        for key, title in (("found", "Found by"), ("episodes", "On the disc"), ("language", "Original language"),
                           ("format", "Format")):
            box = QFrame()
            box.setObjectName("tile")
            bl = QVBoxLayout(box)
            bl.setContentsMargins(10, 6, 10, 6)
            bl.setSpacing(2)
            t = QLabel(title)
            t.setStyleSheet("color: palette(placeholder-text);")
            v = QLabel("")
            v.setWordWrap(True)
            f = v.font()
            f.setBold(True)
            v.setFont(f)
            bl.addWidget(t)
            bl.addWidget(v)
            box.setVisible(False)
            boxes.addWidget(box, 1)
            self.disc_boxes[key] = (box, v)
        right.addLayout(boxes)
        g = QGridLayout()
        right.addLayout(g)
        self.disc_skipped = QLabel("")           # Skip for now on an earlier disc of the show
        self.disc_skipped.setObjectName("tile")
        self.disc_skipped.setTextFormat(Qt.RichText)
        self.disc_skipped.setWordWrap(True)
        self.disc_skipped.setContentsMargins(10, 6, 10, 6)
        self.disc_skipped.setVisible(False)
        right.addWidget(self.disc_skipped)
        self.disc_becomes = QLabel("")
        self.disc_becomes.setObjectName("tile")
        self.disc_becomes.setTextFormat(Qt.RichText)
        self.disc_becomes.setWordWrap(True)
        self.disc_becomes.setContentsMargins(10, 6, 10, 6)
        self.disc_becomes.setVisible(False)
        right.addWidget(self.disc_becomes)
        right.addStretch()
        outer.addLayout(right, 1)
        self._disc_details = {}
        return g

    def _fill_studio_panes(self):
        """Put the buttons in the top bar and fill the two side panes (once every widget exists)."""
        from PySide6.QtWidgets import QFrame

        def head(text):
            lab = QLabel(text.upper())
            lab.setProperty("role", "head")
            return lab

        def rich():
            lab = QLabel("")
            lab.setTextFormat(Qt.RichText)
            lab.setWordWrap(True)
            lab.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            return lab
        from discrip.gui.newview import CpuMeter
        h = self._studio_header
        icon = QLabel()
        icon.setPixmap(disc_icon().pixmap(24, 24))
        icon.setFixedWidth(24)
        h.addWidget(icon)
        name = QLabel("DiscRip")
        f = name.font()
        f.setPointSizeF(f.pointSizeF() * 1.35)
        f.setBold(True)
        name.setFont(f)
        self._studio_name = name
        self.version_btn = QPushButton("")               # which DiscRip this is; the menus go right after it
        self.version_btn.setFlat(True)
        self.version_btn.setCursor(Qt.PointingHandCursor)
        self.version_btn.setStyleSheet(self.VERSION_STYLE % "2px 4px")
        self.version_btn.clicked.connect(self._version_clicked)
        self._title_box = QWidget()                       # in a narrow window the version goes under the name
        self._title_lay = QHBoxLayout(self._title_box)
        self._title_lay.setContentsMargins(0, 0, 0, 0)
        self._title_lay.setSpacing(h.spacing())
        self._title_lay.addWidget(name)
        self._title_lay.addWidget(self.version_btn)
        h.addWidget(self._title_box)
        h.addStretch()
        h.addWidget(self.notes_mark)
        self._mark_notes()
        self.studio_status = QLabel("")                  # Ripping from E: / Encoding / Idle
        self.studio_status.setObjectName("chip")
        self.studio_status.setTextFormat(Qt.RichText)
        self.studio_cpu = QLabel("")
        self.studio_cpu.setObjectName("chip")
        self.studio_cpu.setToolTip("How busy the processor is (encoding uses all of it)")
        self._cpu = CpuMeter()
        for chip in (self.studio_status, self.studio_cpu):
            h.addWidget(chip)
        h.addSpacing(8)
        self.rip_btn.setObjectName("primary")
        for b in (self.rip_btn, self.series_btn, self.pause_btn, self.cancel_btn):
            h.addWidget(b)
        line = QFrame()
        line.setFrameShape(QFrame.VLine)
        h.addWidget(line)
        self._header_line = line
        h.addWidget(self.rip_later_btn)
        self._add_helper_buttons(h)
        self.need_drive_btn.setObjectName("needdrive")
        self.need_drive_btn.setMinimumHeight(self.rip_btn.sizeHint().height() + 6)
        self.need_drive_btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        h.addWidget(self.need_drive_btn, 100)            # takes all the room the buttons leave

        left = self._studio_left
        left.setSpacing(6)
        self.server_head = head("My server")            # Settings → Behaviour: the link to your server
        self.server_btn = QPushButton("")
        self.server_btn.setCursor(Qt.PointingHandCursor)
        self.server_btn.setMinimumWidth(1)              # a long address is cut, not the pane made wider
        self.server_btn.clicked.connect(self.open_server)
        self.server_box = QWidget()
        sv = QVBoxLayout(self.server_box)
        sv.setContentsMargins(0, 0, 0, 10)              # the same gap to Drives as between the others
        sv.setSpacing(6)
        sv.addWidget(self.server_head)
        sv.addWidget(self.server_btn)
        left.addWidget(self.server_box)
        self._show_server_link()
        self.studio_drives, self.studio_queue, self.studio_recent = rich(), rich(), rich()
        for title, lab in (("Drives", self.studio_drives), ("Encode queue", self.studio_queue),
                           ("Recent", self.studio_recent)):
            left.addWidget(head(title))
            left.addWidget(lab)
            if lab is self.studio_drives:              # a card per drive, like the design
                self._drive_cards_layout = QVBoxLayout()
                self._drive_cards_layout.setSpacing(6)
                left.addLayout(self._drive_cards_layout)
                self._drive_cards: list = []
            left.addSpacing(10)
        left.addStretch()
        space, sl, _ = self._studio_card("Storage")   # like Explorer: icon, name, bar, free
        self._space_layout = sl
        self._space_rows: list = []
        self.studio_space = QLabel("Looking…")
        self.studio_space.setStyleSheet("color: palette(placeholder-text);")
        sl.addWidget(self.studio_space)
        left.addWidget(space)

        from PySide6.QtWidgets import QScrollArea
        from discrip.gui.newview import TonightLanes
        right = self._studio_right
        right.setSpacing(12)
        card, lay, top = self._studio_card("Encode settings")
        self.studio_preset_chip = QLabel("")
        self.studio_preset_chip.setObjectName("chip")
        self.studio_preset_chip.setMaximumWidth(112)       # a long preset name is cut short, not the title
        top.addWidget(self.studio_preset_chip)
        self.studio_preset_grid = QGridLayout()
        self.studio_preset_grid.setHorizontalSpacing(14)
        self.studio_preset_grid.setVerticalSpacing(4)
        lay.addLayout(self.studio_preset_grid)
        self.studio_preset = QLabel("")                 # other presets (DVD, series), when set
        self.studio_preset.setStyleSheet("color: palette(placeholder-text);")
        self.studio_preset.setWordWrap(True)
        lay.addWidget(self.studio_preset)
        right.addWidget(card)

        card, lay, _ = self._studio_card("Files it will make")
        self.studio_files = QLabel("")
        self.studio_files.setTextFormat(Qt.RichText)
        self.studio_files.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.studio_files.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        mono = self.studio_files.font()
        mono.setFamilies(["Consolas", "Cascadia Mono", "DejaVu Sans Mono", "monospace"])
        self.studio_files.setFont(mono)
        files_scroll = QScrollArea()                    # long names scroll sideways, like the design
        files_scroll.setWidget(self.studio_files)
        files_scroll.setWidgetResizable(True)
        files_scroll.setFrameShape(QFrame.NoFrame)
        files_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        files_scroll.setMinimumHeight(40)
        files_scroll.setMaximumHeight(150)
        self.studio_files_scroll = files_scroll
        lay.addWidget(files_scroll)
        right.addWidget(card)

        card, lay, top = self._studio_card("Tonight")
        self.studio_done_at = QLabel("")
        self.studio_done_at.setTextFormat(Qt.RichText)
        self.studio_done_at.setStyleSheet("color: palette(placeholder-text);")
        top.addWidget(self.studio_done_at)
        self.tonight = TonightLanes()
        lay.addWidget(self.tonight)
        self.tonight_card = card
        right.addWidget(card)

        card, lay, top = self._studio_card("Season")
        self.season_title = card.findChild(QLabel, "cardTitle")
        self.season_count = QLabel("")
        self.season_count.setStyleSheet("color: palette(placeholder-text);")
        top.addWidget(self.season_count)
        self.box_squares.columns = 7                    # big squares, seven to a row, like the design
        self.box_squares.cell = 36
        self.box_label.hide()                           # the card's title says it
        lay.addWidget(self.box_squares)
        self.box_next.setStyleSheet("color: palette(placeholder-text);")
        lay.addWidget(self.box_next)
        self.season_card = card
        right.addWidget(card)
        right.addSpacing(6)
        both = QHBoxLayout()
        both.addWidget(self.notes_btn)
        both.addWidget(self.discrip_notes_btn)
        both.addStretch(1)
        right.addLayout(both)
        self._count_notes()
        self.shutdown_box.setText("Shut down the PC when done")
        self.mail_box.setText("E-mail me when encodes finish")
        right.addWidget(self.shutdown_box)
        right.addWidget(self.mail_box)
        right.addWidget(self.on_top_box)
        right.addWidget(self.wait_box)
        from discrip.gui.infocard import InfoText
        card, lay, _ = self._studio_card("About this disc")     # the film's facts, or the season's episodes
        self.info_text = InfoText()
        self.info_text.label.linkActivated.connect(self._open_info_episode)
        lay.addWidget(self.info_text)
        card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)     # the room that is left, up to its text
        self.info_card = card
        right.addWidget(card, 1)
        right.addStretch()
        self._space_at = None                           # when the free space was last looked up
        self._space = None
        self._preset_seen = None                        # (file, name, mtime) the settings card shows
        self._show_studio_drives()
        self._refresh_studio()

    def _show_studio_drives(self):
        """A card per drive: the disc in it, 'E: BD-RE drive', 'FIREFLYUS_D2 · DVD' and 'Reading at 6.1×'."""
        from discrip.gui.newview import WAIT_C, WORK_C, DriveCard, drive_kind, fmt_speed, times_speed
        reading = getattr(self.disc_spin, "state", "") == "spinning"
        drives = list(self.drives)
        self.studio_drives.setText("" if drives else f"<span style='color:{WAIT_C}'>{self.no_drive_text if self.no_drive else 'Looking for drives…'}</span>")
        self.studio_drives.setVisible(not drives)
        while len(self._drive_cards) < len(drives):
            card = DriveCard()
            self._drive_cards_layout.addWidget(card)
            self._drive_cards.append(card)
        fmt = getattr(self, "_disc_details", {}).get("format", "")
        for card, d in zip(self._drive_cards, drives):
            title = f"{d.device.rstrip(chr(92)) + ' ' if d.device else ''}{drive_kind(d.drive_name)}"
            here = d.source == self.source and (self.rip_thread is not None or self.scanning())
            if not d.has_disc:
                card.show_drive(title, "", "No disc", "empty")
                card.setToolTip(d.drive_name)
                continue
            sub = " · ".join(x for x in (d.disc_name or "(no label)", fmt.split(" · ")[0] if here and fmt else "") if x)
            if here and reading:
                speed = getattr(self, "_rip_speed", None)
                bps = speed.points and speed.sample() if speed is not None else None
                times = times_speed(bps, fmt)
                state = f"Reading at {times}" if times else ("Reading" + (f", {fmt_speed(bps)}" if bps else ""))
                card.show_drive(title, sub, state, "spinning", WORK_C)
            else:
                card.show_drive(title, sub, "Disc in" if not here else "Waiting", "still")
            card.setToolTip(d.drive_name)
        for card in self._drive_cards[len(drives):]:
            card.hide()
        for card in self._drive_cards[:len(drives)]:
            card.show()

    def _show_studio_status(self, jobs):
        """The chips in the top bar: what DiscRip is doing, and how busy the processor is."""
        from discrip.gui.newview import WAIT_C, WORK_C
        here = next((d for d in self.drives if d.source == self.source), None)
        drive = (here.device or here.drive_name) if here is not None else ""
        drive = getattr(self, "_rip_file", "") or drive or self.source
        reading = (getattr(self, "_disc", None) or {}).get("stage") == "rip" and not proc.user_paused(proc.RIP)
        rips, encodes = self.rip_thread is not None or self.scanning(), any(j.status == RUNNING for j in jobs)
        held = [side for side, on in ((proc.RIP, rips), (proc.ENCODE, encodes)) if proc.user_paused(side)]
        going = [side for side, on in ((proc.RIP, rips), (proc.ENCODE, encodes)) if on and side not in held]
        if held:                                         # "Ripping, encoding paused": one goes on, the other stands still
            text = f"{going[0].capitalize()}, {held[0]} paused" if going else \
                "Paused" if len(held) == 2 else f"{held[0].capitalize()} paused"
            colour = WORK_C if going else WAIT_C
        elif self.rip_thread is not None:
            text, colour = f"Ripping from {drive}", WORK_C
        elif self.scanning():
            text, colour = f"Scanning the disc in {drive}", WORK_C
        elif any(j.status == RUNNING for j in jobs):
            text, colour = "Encoding", WORK_C
        else:
            text, colour = "Idle", WAIT_C
        if reading and self.rip_thread is not None:   # how fast the drive reads
            from discrip.gui.newview import RipSpeed, fmt_speed
            if getattr(self, "_rip_speed", None) is None:
                self._rip_speed = RipSpeed(self.cfg.paths.rip_dir, progress=self._ripped_bytes)
            speed = fmt_speed(self._rip_speed.sample())
            if speed:
                text += f" · {speed}"
        elif getattr(self, "_rip_speed", None) is not None:
            self._rip_speed.reset()
        self.studio_status.setText(f"<span style='color:{colour}'>●</span> {text}")
        cpu = self._cpu.sample()
        self.studio_cpu.setText(f"CPU {cpu:.0f}%" if cpu is not None else "")
        self.studio_cpu.setVisible(cpu is not None and self.width() >= self.NARROW
                                   and not self.need_drive_btn.isVisibleTo(self))

    def _studio_names(self):
        """The show's name over the disc card: the same as over the Ripping side."""
        self.disc_name.setText(self.rip_title.text())
        self.disc_note.setText(self.rip_sub.text())

    def _refresh_studio(self, jobs=None):
        """The side panes: queue, recent encodes, the disc's files, encode settings, free space."""
        from html import escape
        from discrip.gui.newview import BAD_C, DONE_C, WAIT_C, WORK_C
        jobs = list(jobs if jobs is not None else self.queue.jobs)
        label = lambda j: escape(j.label or Path(j.dst).stem)  # noqa: E731
        self._studio_names()
        self._show_studio_drives()
        self._show_studio_status(jobs)
        enc_id, enc_f = getattr(self, "_enc_fraction", ("", None))
        lines = []
        for j in (j for j in jobs if j.status == RUNNING):
            pct = f" {enc_f * 100:.0f}%" if enc_id == j.id and enc_f is not None else ""
            lines.append(f"<span style='color:{WORK_C}'>●</span> {label(j)}<span style='color:{WORK_C}'>{pct}</span>")
        waiting = [j for j in jobs if j.status in (PENDING, "held")]
        for j in waiting[:6]:
            lines.append(f"<span style='color:{WAIT_C}'>○</span> {label(j)}")
        if len(waiting) > 6:
            lines.append(f"<span style='color:{WAIT_C}'>+{len(waiting) - 6} more</span>")
        self.studio_queue.setText("<br>".join(lines) or f"<span style='color:{WAIT_C}'>Nothing to encode</span>")
        done = sorted((j for j in jobs if j.status in (DONE, FAILED) and getattr(j, "finished", "")),
                      key=lambda j: j.finished, reverse=True)[:5]
        self.studio_recent.setText("<br>".join(
            (f"<span style='color:{DONE_C}'>✓</span> " if j.status == DONE else f"<span style='color:{BAD_C}'>✗</span> ")
            + f"{label(j)} <span style='color:{WAIT_C}'>{escape(j.finished[11:16])}</span>" for j in done)
            or f"<span style='color:{WAIT_C}'>Nothing finished yet</span>")
        mine = self._disc_jobs(jobs) if self._disc else []
        if mine:
            colour = {DONE: DONE_C, RUNNING: WORK_C, FAILED: BAD_C, "cancelled": WAIT_C}
            folders = []
            for j in mine:
                folder = str(Path(j.dst).parent)
                if folder not in folders:
                    folders.append(folder)
            parts = []
            for folder in folders:
                parts.append(f"<b>{escape(folder)}</b>")
                parts += [f"<span style='color:{colour.get('cancelled' if getattr(j, 'cancelled', False) else j.status, WAIT_C)}'>{escape(Path(j.dst).name)}</span>"
                          for j in mine if str(Path(j.dst).parent) == folder]
            self.studio_files.setText("<br>".join(parts))
        else:
            self.studio_files.setText(f"<span style='color:{WAIT_C}'>The file names show here<br>once a disc "
                                      "is ripping.</span>")
        bar = self.studio_files_scroll.horizontalScrollBar().sizeHint().height()
        self.studio_files_scroll.setFixedHeight(min(150, self.studio_files.sizeHint().height() + bar + 2))
        self._show_preset()
        self._show_disc_boxes()
        self._show_tonight(jobs)
        self._show_season(jobs)
        self._show_info()
        self._show_space()

    def _studio_card(self, title):
        """A rounded card with a bold title; returns (card, its layout, the title row to add to)."""
        from PySide6.QtWidgets import QFrame
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(6)
        top = QHBoxLayout()
        name = QLabel(title)
        name.setObjectName("cardTitle")
        f = name.font()
        f.setBold(True)
        name.setFont(f)
        name.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)   # the title is never squeezed by a chip
        card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)  # cards don't stretch taller
        top.addWidget(name)
        top.addStretch()
        lay.addLayout(top)
        return card, lay, top

    def _show_preset(self):
        """Encode settings: Video, Size, Audio and Container, read from your HandBrake preset."""
        from discrip import handbrake
        from discrip.config import handbrake_gui_presets
        hb = self.cfg.handbrake
        disc_kind = getattr(self, "_disc_details", {}).get("disc_kind") if self._disc else None
        series = (self._disc or {}).get("kind") == "tv"
        pf, name = hb.series_preset(disc_kind) if series else hb.movie_preset(disc_kind)
        path = pf or handbrake_gui_presets()
        try:
            seen = (str(path), name, disc_kind, series, Path(path).stat().st_mtime)
        except (OSError, TypeError):
            seen = (str(path), name, disc_kind, series, None)
        if seen == self._preset_seen:
            return
        self._preset_seen = seen
        try:
            rows = handbrake.describe_preset(handbrake.load_preset(path, name))
        except Exception:  # noqa: BLE001 - a missing preset is shown, not raised
            rows = [("Preset", "not found: check Settings → HandBrake")]
        grid = self.studio_preset_grid
        while grid.count():
            w = grid.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        for r, (what, how) in enumerate(rows):
            key = QLabel(what)
            key.setStyleSheet("color: palette(placeholder-text);")
            val = QLabel(how)
            val.setWordWrap(True)
            grid.addWidget(key, r, 0, Qt.AlignTop)
            grid.addWidget(val, r, 1)
        grid.setColumnStretch(1, 1)
        chip = name or "HandBrake preset"
        self.studio_preset_chip.setText(self.studio_preset_chip.fontMetrics().elidedText(chip, Qt.ElideRight, 88))
        self.studio_preset_chip.setToolTip(f"{chip}\n{path}")    # the whole name, if the chip cut it short
        # The card shows the preset this disc is encoded with; the others are named underneath.
        more = [f"{what}: {other}" for what, other in (("Blu-ray", hb.preset_name), ("DVDs", hb.dvd_preset_name),
                                                     ("Series", hb.series_preset_name))
                if other and other != name]
        if disc_kind in ("dvd", "bluray"):
            more.insert(0, "for this " + ("DVD" if disc_kind == "dvd" else "Blu-ray") + (" series" if series else ""))
        self.studio_preset.setText(" · ".join(more))
        self.studio_preset.setVisible(bool(more))

    def _show_tonight(self, jobs):
        """Tonight: the rip and the encodes of this disc on one clock, and when it should all be done."""
        from datetime import datetime
        d = self._disc
        now = time.time()

        def stamp(text):
            try:
                return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timestamp()
            except (TypeError, ValueError):
                return None
        start = stamp((d or {}).get("since")) if d else None
        left = getattr(self, "_all_left", None)              # seconds until every encode is done
        if start is None:
            mine = [j for j in jobs if j.status in (RUNNING, PENDING)]
            starts = [t for t in (stamp(getattr(j, "started", "")) for j in jobs if j.status == RUNNING) if t]
            if not mine or not starts:
                self.tonight_card.setVisible(False)
                return
            start = min(starts)
        self.tonight_card.setVisible(True)
        mine = self._disc_jobs(jobs) if d else []
        if d is not None and d.get("stage") in ("scan", "rip"):
            eta = getattr(self, "_disc_left", (0, None))[1] or getattr(self, "_rip_left", None)
            rip_end = now + eta if eta else None
        else:
            made = [t for t in (stamp(getattr(j, "created", "")) for j in mine) if t]
            rip_end = max(made) if made else now
        started = [t for t in (stamp(getattr(j, "started", "")) for j in mine) if t]
        enc_start = min(started) if started else None
        end = now + left if left else max(now, rip_end or now)
        if rip_end and rip_end > end:
            end = rip_end
        self.tonight.set_times(start, now, rip_end, enc_start, end)
        when = datetime.fromtimestamp(end).strftime("%H:%M")
        self.studio_done_at.setText(f"all done ~ <b>{when}</b>" if left or rip_end else "")

    def _show_season(self, jobs):
        """Season card: the show's season, how many episodes are in your library, the squares."""
        from discrip.gui import newview
        s = self._store().active()
        squares, nxt = newview.box_states(s, jobs, self._library_have(s))
        self.season_card.setVisible(bool(squares))
        if not squares:
            return
        self.season_title.setText(f"Season {s.season}" if s.season else "Season")
        self.season_title.setToolTip(s.show)
        self.box_squares.set_squares(squares)
        self.box_squares.setVisible(True)
        done = sum(state == "done" for _, state in squares)
        self.season_count.setText(f"{done} / {len(squares)}")
        self.box_next.setText(nxt[:1].upper() + nxt[1:] if nxt else "")

    def _show_info(self):
        """About this disc: the film's facts, or the season's episode list with this disc's episodes first."""
        from discrip.gui import infocard
        info = self._info
        if info.get("season"):
            season = info["season"]
            s = self._store().active()
            mine = s is not None and (s.show, s.season) == (season["show"], season["season"])
            html = infocard.season_html(season, info.get("plans"), info.get("overviews") or {},
                                        (self._library_have(s) if mine else None) or set(),
                                        info.get("opened", ""))
        elif info.get("film"):
            html = infocard.film_html(info["film"])
        elif info.get("scanned"):
            html = infocard.scanned_html(*info["scanned"])
        else:
            html = f"<span style='color:#888888'>{infocard.SCANNING if info.get('scanning') else infocard.IDLE}</span>"
        self.info_text.show_html(html)

    def _open_info_episode(self, code):
        """An episode clicked in the list: its summary opens, or closes again."""
        self._info["opened"] = "" if self._info.get("opened") == code else code
        self._show_info()

    def _look_up_info(self, key, work, name):
        """`work()` in the background; its answer goes in the info card as `name`, unless the disc (or what
        it is taken for) has changed since."""
        info, box = self._info, {}
        info["key"] = key

        def run():
            try:
                box["r"] = work()
            except Exception:  # noqa: BLE001 - facts are extra, never in the way
                log.debug("info card", exc_info=True)
        t = threading.Thread(target=run, name="disc-info", daemon=True)
        t.start()

        def poll():
            if self._quitting or info is not self._info or info.get("key") != key:
                return
            if t.is_alive():
                QTimer.singleShot(200, poll)
                return
            if box.get("r"):
                info[name] = box["r"]
                self._show_info()
        QTimer.singleShot(100, poll)

    def _info_film(self, name, year):
        from discrip import discinfo
        if self._info.get("season"):               # a film in a series box: the episode list stays
            return
        self._info["film"] = discinfo.FilmFacts(name, year)     # its name at once, the rest when TMDB answers
        cfg = self.cfg
        self._look_up_info(("movie", name, year), lambda: discinfo.film_facts(cfg, name, year), "film")
        self._show_info()

    def _info_other_show(self, session):
        """Wrong show, or its undo: the same disc with the other show's episode names."""
        from discrip.discinfo import season_list
        if self._info.get("season"):
            for p in self._info.get("plans") or []:
                if p.title_from != "user":
                    p.episode_title = p.title_from = ""        # the other show's
            series.apply_known_titles(self._info.get("plans") or [], session)
            self._info_season(season_list(session))

    def _info_season(self, season, plans=None):
        from discrip import discinfo
        info = self._info
        info["season"] = season
        if plans is not None:
            info["plans"] = plans
        key = ("tv", season["show"], season["season"], season["tmdb_id"], len(season["titles"]))
        if info.get("key") != key:
            info["overviews"] = {}
            cfg = self.cfg
            self._look_up_info(key, lambda: discinfo.season_overviews(cfg, season), "overviews")
        self._show_info()

    def _show_space(self):
        """The drives your rips, films and shows are on, like Explorer shows them: icon, name, a bar
        and how much is free. Looked up in the background once a minute (a NAS can be slow to wake)."""
        from discrip.gui.newview import DriveRow, drive_space
        now = time.monotonic()
        if self._space_at is None or now - self._space_at > 60:
            self._space_at = now
            p = self.cfg.paths
            folders = [("Rips", p.rip_dir), ("Movies", p.output_dir), ("TV", p.series_dir)]

            def work():
                self._space = drive_space(folders)
            threading.Thread(target=work, name="free-space", daemon=True).start()
        if not self._space:
            return
        self.studio_space.hide()
        while len(self._space_rows) < len(self._space):
            row = DriveRow()
            self._space_layout.addWidget(row)
            self._space_rows.append(row)
        for row, d in zip(self._space_rows, self._space):
            row.show_drive(d)
            row.show()
        for row in self._space_rows[len(self._space):]:
            row.hide()

    def wrong_show(self):
        """The poster shows another show than this disc's: pick the right one from a list of five.
        A film disc: Wrong film (wrong_film)."""
        from discrip import series
        from discrip.gui.newview import WrongShowDialog
        if (self._disc or {}).get("kind") == "movie":
            return self.wrong_film()
        s = self._store().active()
        if s is None:
            QMessageBox.information(self, "Wrong show", "There is no series session to change.")
            return
        if not self.cfg.tmdb.api_key:
            QMessageBox.information(self, "Wrong show", "Finding the other shows needs a TMDB key "
                                    "(File -> Settings). You can rename the session on the Series tab.")
            return
        cfg = self.cfg

        def find(query):
            try:
                return pipeline.other_shows(cfg, s, query)
            except Exception as exc:  # noqa: BLE001 - shown as "TMDB didn't answer"
                log.info("Wrong show list: %s", exc)
                return None
        guessed = s.show + (f" ({s.year})" if s.year else "")
        dlg = WrongShowDialog(guessed, find, series.tmdb_image, self)
        if dlg.exec() != QDialog.Accepted or dlg.choice() is None:
            return
        self.use_show(dlg.choice())

    def wrong_film(self):
        """A film disc named wrong (or after its label, 'Jd Mtm Euro'): search for the right film, or
        type its name. The disc's film files get the name now, or as soon as they are queued."""
        from discrip import series
        from discrip.gui.newview import WrongShowDialog
        from discrip.naming import format_name
        d = self._disc or {}
        old = d.get("name") or ""
        if not old:
            return
        cfg = self.cfg

        def find(query, minutes=None):
            try:
                return pipeline.film_candidates(cfg, query, minutes=minutes)
            except Exception as exc:  # noqa: BLE001 - shown as nothing found
                log.info("Wrong film list: %s", exc)
                return []
        guessed = old + (f" ({d['year']})" if d.get("year") else "")
        dlg = WrongShowDialog(guessed, find, series.tmdb_image, self, kind="movie")
        if dlg.exec() != QDialog.Accepted or dlg.choice() is None:
            return
        choice = dlg.choice()
        log.info("Wrong film: it is %s (%s)", choice["name"], choice.get("year") or "year unknown")
        old_display = format_name(cfg.behavior.naming, old, d.get("year"))
        self._film_choice = (old_display, choice, set(d.get("jobs") or []), d.get("since"))
        self._picked_by_you()
        self._on_identified(choice["name"], choice.get("year"), "movie", d.get("note", ""))
        self._apply_film_choice()

    def _picked_by_you(self):
        """Wrong film / Wrong show was used: the name is sure now."""
        from discrip.sure import PICKED
        self._disc_details = {**getattr(self, "_disc_details", {}), "sure": PICKED.word, "sure_why": PICKED.why}
        self._show_disc_boxes()

    def _apply_film_choice(self):
        """The film picked under Wrong film, given to this disc's film jobs that still have the old
        name; kept until the rip is over, so a film queued later is renamed too."""
        from discrip.naming import safe_name
        pick = getattr(self, "_film_choice", None)
        if pick is None:
            return
        old_display, choice, ids, since = pick
        for job in list(self.queue.jobs):
            mine = job.id in ids if ids else bool(since and job.created >= since)
            if mine and job.kind in ("movie", "extra") and job.label.startswith(safe_name(old_display)):
                try:
                    log.info("  %s", pipeline.rename_film(self.cfg, self.queue, job, old_display, choice))
                    if job.kind == "movie":
                        pipeline.remember_film(self.cfg, job, choice)
                except (OSError, ValueError) as exc:
                    log.warning("Wrong film: %s not renamed: %s", job.label, exc)
        if self.rip_thread is None:
            self._film_choice = None
        self.refresh_queue()

    def use_show(self, choice):
        """The show picked under Wrong poster: handed to the running rip, or applied now. Picking
        DiscRip's guess itself takes back a pick that is still waiting."""
        if choice.get("mark") == "now":
            if self._show_choice is not None and self._show_choice.take():
                log.info("Wrong show: keeping %s; the show picked before is dropped", choice["name"])
            self._load_poster(choice["name"], choice.get("year"), "tv", self.rip_poster)
            self._pending_show_text = ""
            self._refresh_new()
            return
        if not self._ok_to_rename(choice):
            return
        log.info("Wrong show: it is %s (%s)", choice["name"], choice.get("year") or "year unknown")
        self._picked_by_you()
        self._load_poster(choice["name"], choice.get("year"), "tv", self.rip_poster)
        if self.rip_thread is not None and self._show_choice is not None:
            self._show_choice.set(choice)               # the rip takes it before it queues the next title
            log.info("  the titles ripped so far are renamed as soon as this title is done")
            self._pending_show_text = (f"Becomes {choice['name']} ({choice.get('year') or '?'}) after this title; "
                                       "Wrong poster? again to change it")
            self._refresh_new()
        else:
            self._switch_show_now(choice)

    def _ok_to_rename(self, choice) -> bool:
        """Files already in your library are renamed only when you say so."""
        s = self._store().active()
        if s is None:
            return True
        try:
            n = pipeline.show_change_preview(self.cfg, self.queue, s)
        except Exception:  # noqa: BLE001
            return True
        if not n["done"]:
            return True
        more = n["encoding"] + n["waiting"]
        text = (f"This renames {n['done']} file(s) in {n['folder']} to {choice['name']}"
                + (f" ({choice['year']})" if choice.get("year") else "")
                + (f", and {more} still to encode" if more else "")
                + ". It can be undone with File → Undo last show change.\n\nContinue?")
        return QMessageBox.question(self, "Wrong show", text) == QMessageBox.Yes

    def undo_show_change(self):
        """File → Undo last show change: every file of the last show change back to its old name."""
        if self.rip_thread is not None:
            QMessageBox.information(self, "Undo show change", "Wait until the rip is done, then undo.")
            return
        found = pipeline.last_show_change(self.cfg)
        if found is None:
            QMessageBox.information(self, "Undo show change", "There is no show change to undo.")
            return
        _, data = found
        n = len(data.get("jobs", []))
        text = (f"Change {data.get('to')} season {data.get('season')} back to {data.get('from')}"
                f" (made {data.get('when')})? {n} file(s) get their old names back, and the season's "
                "notes go back to how they were before the change.")
        if QMessageBox.question(self, "Undo show change", text) != QMessageBox.Yes:
            return
        try:
            msgs = pipeline.undo_show_change(self.cfg, self.queue, self._store(), self.tools)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Undo show change", f"Not undone: {exc}")
            return
        for m in msgs:
            log.info("  %s", m)
        s = self._store().active()
        if s is not None and self._disc is not None:
            self._on_identified(s.show, s.year, "tv", self._disc.get("note", ""))
            self._info_other_show(s)
        self.refresh_session()
        self.refresh_queue()

    def _switch_show_now(self, choice):
        """No rip running: rename the session and its episodes in the background."""
        store, cfg, queue, tools = self._store(), self.cfg, self.queue, self.tools
        s = store.active()
        if s is None:
            return
        box = {}

        def work():
            try:
                box["r"] = pipeline.switch_show(cfg, queue, store, s, choice, tools=tools)
            except (ValueError, OSError) as exc:
                box["error"] = exc
        t = threading.Thread(target=work, name="wrong-show", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(200, poll)
                return
            if "error" in box:
                QMessageBox.warning(self, "Wrong show", f"Not changed: {box['error']}")
                return
            session, msgs = box["r"]
            for m in msgs:
                log.info("  %s", m)
            self._on_identified(session.show, session.year, "tv", (self._disc or {}).get("note", ""))
            self._info_other_show(session)
            self.refresh_session()
            self.refresh_queue()
        QTimer.singleShot(200, poll)

    QUEUE_COLUMNS = ["Status", "Name", "Length", "Size", "Encoded", "Destination", "Info", "Took"]
    DISC_COLUMNS = ["Rip", "Title", "Becomes", "Length", "Size", "Encoded", "Chapters", "Audio", "Status"]

    def _build_new_tabs(self):
        """This disc (first) and Library (before Log)."""
        from PySide6.QtWidgets import QFrame, QScrollArea
        from discrip.gui.newview import BoxSquares, LibraryTab, TrackCard, make_pill_delegate
        dw = QScrollArea()                              # scrolls when the window is low; never overlaps
        dw.setWidgetResizable(True)
        dw.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        dw.setWidget(inner)
        dl = QVBoxLayout(inner)
        head = QHBoxLayout()
        self.disc_head = QLabel("<b>Titles on this disc</b>")
        self.disc_head.setTextFormat(Qt.RichText)
        self.disc_show_all = QPushButton("Show all")
        self.disc_show_all.setCheckable(True)
        self.disc_show_all.setToolTip("Also show the titles left out: short clips, duplicates, play-all")
        self.disc_show_all.toggled.connect(lambda _: self._refresh_disc_tab())
        head.addWidget(self.disc_head, 1)
        self.copy_info_btn = QPushButton("Copy disc info")
        self.copy_info_btn.setToolTip("The disc's name, its titles and its part of the log, to paste when you ask for help")
        self.copy_info_btn.clicked.connect(self.copy_disc_info)
        head.addWidget(self.copy_info_btn)
        head.addWidget(self.disc_show_all)
        dl.addLayout(head)
        self.disc_tree = QTreeWidget()
        self.disc_tree.setHeaderLabels(self.DISC_COLUMNS)
        self.disc_tree.setRootIsDecorated(False)
        self.disc_tree.setAlternatingRowColors(False)
        self.disc_tree.setUniformRowHeights(True)
        self.disc_tree.setItemDelegateForColumn(len(self.DISC_COLUMNS) - 1, make_pill_delegate(self.disc_tree))
        self.disc_tree.setStyleSheet("QTreeView::item { padding: 4px 2px; }")
        self.disc_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.disc_tree.customContextMenuRequested.connect(self._disc_menu)
        self.disc_tree.setMinimumHeight(170)            # about five titles before it scrolls
        self.disc_empty = QLabel("Put a disc in and press <b>Rip disc</b>: its titles show up here, each with "
                                 "its own status from ripping to <i>In library</i>.")
        self.disc_empty.setWordWrap(True)
        dl.addWidget(self.disc_empty)
        dl.addWidget(self.disc_tree, 1)
        cards = QHBoxLayout()                           # Audio kept · Subtitles kept (of the main title)
        self.audio_card = TrackCard("Audio kept")
        self.subs_card = TrackCard("Subtitles kept")
        cards.addWidget(self.audio_card, 1)
        cards.addWidget(self.subs_card, 1)
        self.track_cards = QWidget()
        self.track_cards.setLayout(cards)
        cards.setContentsMargins(0, 0, 0, 0)
        self.track_cards.setVisible(False)
        dl.addWidget(self.track_cards)
        self.box_label = QLabel("")
        self.box_squares = BoxSquares()
        self.box_next = QLabel("")
        self.tabs.insertTab(0, dw, "This disc")
        self.library_tab = LibraryTab(self.cfg, {"translate": self.translate_subtitles, "danish": self.find_danish,
                                                 "subtitles": lambda p: self.check_subtitles(path=p),
                                                 "play": self.play_file, "disc": self.which_disc})
        self.tabs.insertTab(self.tabs.indexOf(self.log_view), self.library_tab, "Library")
        self.tabs.setCurrentIndex(0)

    def _disc_jobs(self, jobs):
        """The encode jobs of the current disc: its own, or (while it rips) the ones queued since it started."""
        d = self._disc or {}
        ids = set(d.get("jobs") or [])
        if ids:
            return [j for j in jobs if j.id in ids]
        since = d.get("since")
        return [j for j in jobs if since and j.created >= since] if since else []

    def _kept_streams(self, title):
        """The audio and subtitle streams of `title` that the file keeps (this disc's languages)."""
        from discrip import tracks
        langs = getattr(self, "_disc_details", {}).get("langs") or self.cfg.languages
        try:
            return tracks.kept_streams(title, langs)
        except Exception:                               # an odd title must never break the window
            log.debug("kept tracks of title %s", getattr(title, "id", "?"), exc_info=True)
            return {"audio": [], "subtitle": []}

    def _refresh_disc_tab(self, jobs=None):
        if not hasattr(self, "disc_tree"):
            return
        from discrip import pipeline as pl
        from discrip.gui import newview
        jobs = list(jobs if jobs is not None else self.queue.jobs)
        enc_id, enc_f = getattr(self, "_enc_fraction", ("", None))
        ripping = self.rip_thread is not None and (self._disc or {}).get("stage") == "rip"
        titles = list(getattr(self, "_disc_details", {}).get("titles") or [])
        show_all = self.disc_show_all.isChecked()
        rows = newview.disc_rows(self._disc_plans, self._disc_jobs(jobs), ripping, self._rip_fraction,
                                 enc_id, enc_f, key=pl.title_key, show_all=show_all,
                                 titles=titles, scanned=bool((self._disc or {}).get("ready")),
                                 film_titles=self._disc_details.get("film_titles") if self._disc_details else None,
                                 added=self._add_titles.titles() if self._add_titles else ()) if self._disc else []
        all_rows = newview.disc_rows(self._disc_plans, [], False, show_all=True, titles=titles) \
            if self._disc and self._disc_plans else rows
        picked = sum(r["pick"] for r in all_rows)
        total = max(len(titles), len(all_rows))
        left = total - picked
        why = " · short clips and duplicates left out" if left else ""
        count = f"{picked} of {total} picked{why}"
        if (self._disc or {}).get("ready"):
            count, left = f"{total} found, nothing ripped yet", 0
        self.disc_head.setText(f"<b>Titles on this disc</b>&nbsp;&nbsp;<span style='color:{newview.WAIT_C}'>"
                               f"{count}</span>" if rows else "<b>Titles on this disc</b>")
        self.disc_show_all.setText("Picked only" if show_all else f"Show all {total}" if total else "Show all")
        self.disc_show_all.setVisible(bool(rows) and (left > 0 or show_all))
        self.disc_empty.setVisible(not rows)
        self._disc_rows = rows                          # for the right-click menu
        can_add = self._can_add_titles()
        self.disc_tree.setVisible(bool(rows))
        if self.disc_tree.topLevelItemCount() != len(rows):
            self.disc_tree.clear()
            for _ in rows:
                self.disc_tree.addTopLevelItem(QTreeWidgetItem())
        mono = QFont("Consolas")
        text_c = self.palette().text().color()
        for i, r in enumerate(rows):
            it = self.disc_tree.topLevelItem(i)
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)      # the tick shows what is ripped
            it.setCheckState(0, Qt.Checked if r["pick"] else Qt.Unchecked)
            becomes = r["becomes"] + (f"   [{r['note']}]" if r["note"] else "")
            audio = newview.audio_short(self._kept_streams_of(r) if r["pick"] else r["audio_streams"])
            for c, v in enumerate(("", r["tid"], becomes, r["length"], r["size"], r.get("encoded", ""),
                                   r["chapters"], audio, r["status"])):
                it.setText(c, v)
                it.setForeground(c, QColor(newview.WAIT_C) if r["state"] == "skip" else text_c)
            for c in (1, 3, 4, 5, 6, 7):
                it.setFont(c, mono)
            it.setData(8, Qt.UserRole, r["state"])
            tip = r.get("why", "") or r["title"]
            if can_add and r["state"] == "skip" and r["disc_title"] is not None:
                tip = "\n".join(x for x in (tip, "Right-click to add it to the queue") if x)
            it.setToolTip(2, tip)
            it.setToolTip(5, r.get("encoded_tip", ""))
        for c in range(len(self.DISC_COLUMNS)):
            self.disc_tree.resizeColumnToContents(c)
        self._show_track_cards(rows, titles)
        done = newview.disc_progress(rows, self._rip_fraction, enc_f) \
            if self._disc and not self._disc.get("ready") else None
        self.disc_spin.set_progress(done)
        self.disc_pct.setText(f"{done * 100:.0f}% of the disc done" if done is not None else "")
        active = self._store().active()
        squares, nxt = newview.box_states(active, jobs, self._library_have(active))
        self.box_label.setText("Box set" if squares else "")
        self.box_squares.set_squares(squares)
        self.box_squares.setVisible(bool(squares))
        self.box_next.setText(nxt if squares else "")

    def _can_add_titles(self) -> bool:
        """A disc is ripping, and its titles are settled: one left out can still be added."""
        return (self._add_titles is not None and self.rip_thread is not None and not self.stop.is_set()
                and (self._disc or {}).get("stage") == "rip"
                and bool(self._disc_plans or self._disc_details.get("film_titles")))

    def _disc_menu(self, pos):
        """Right-click on a title in This disc: add it to the queue while the disc rips."""
        row = self.disc_tree.indexOfTopLevelItem(self.disc_tree.itemAt(pos)) if self.disc_tree.itemAt(pos) else -1
        if 0 <= row < len(self._disc_rows):
            menu = QMenu(self)
            self._fill_disc_menu(menu, self._disc_rows[row])
            menu.exec(self.disc_tree.viewport().mapToGlobal(pos))

    def _fill_disc_menu(self, menu, row: dict) -> None:
        title = row["disc_title"]

        def only_say(text):
            menu.addAction(text).setEnabled(False)
        if not self._can_add_titles():
            only_say("Add to the queue (only while the disc rips)")
        elif title is not None and any(a.title.id == title.id for a in self._add_titles.waiting()):
            menu.addAction("Take it out of the queue again").triggered.connect(lambda: self._take_title_out(title))
        elif row["state"] != "skip" or title is None:
            only_say("It is in the queue already")
        elif str(row.get("why", "")).startswith("already"):
            only_say("It is ripped already")
        elif not self._disc_plans:
            menu.addAction("Add to the queue").triggered.connect(lambda: self._add_title(title))
        else:
            menu.addAction("Add to the queue as an extra of this season").triggered.connect(lambda: self._add_title(title))
            menu.addAction("Add to the queue as an extra of the whole show").triggered.connect(
                lambda: self._add_title(title, whole_show=True))
            menu.addAction("Add to the queue as an episode…").triggered.connect(
                lambda: self._add_title(title, as_episode=True))

    def _add_title(self, title, as_episode: bool = False, whole_show: bool = False) -> None:
        """Rip `title` too, when the disc's own titles are done."""
        adds, plans = self._add_titles, self._disc_plans
        episode, season = None, 1
        if plans:
            eps = [p for p in plans if p.include and p.kind == "episode"]
            session = self._store().active()
            season = eps[0].season if eps else session.season if session else plans[0].season
            if as_episode:
                episode = self._ask_episode(title, season, [n for p in eps if p.season == season for n in p.numbers])
                if episode is None:
                    return
        if adds is None or adds is not self._add_titles or not self._can_add_titles():      # it ended meanwhile
            added = False
        elif plans:
            added = adds.add_to_series(plans, title, season, episode, whole_show)
        else:
            added = adds.add_film_title(title)
        if added:
            log.info("Title %d is added to the queue: it is ripped after the disc's other titles", title.id)
        else:
            QMessageBox.information(self, "DiscRip", "The disc is done ripping, so the title couldn't be added.")
        self._show_disc_boxes()
        self._refresh_disc_tab()

    def _ask_episode(self, title, season: int, taken: list[int]) -> int | None:
        """Which episode of the season is this title? Not one that another title of the disc already is."""
        number, why = max(taken, default=0) + 1, ""
        while True:
            number, ok = QInputDialog.getInt(
                self, "Add to the queue", f"{why}Which episode of season {season} is title {title.id} "
                f"({fmt_duration(title.duration)})?", number, 1, 999)
            if not ok:
                return None
            if number not in taken:
                return number
            why = f"Another title on this disc is already episode {number}.\n"

    def _take_title_out(self, title) -> None:
        if self._add_titles is None or not self._add_titles.undo(title.id, self._disc_plans):
            QMessageBox.information(self, "DiscRip", "The title is being ripped already. Skip for now or Cancel "
                                                     "stops it.")
        else:
            log.info("Title %d is taken out of the queue again", title.id)
        self._show_disc_boxes()
        self._refresh_disc_tab()

    def _kept_streams_of(self, row):
        """The kept audio of a row's title (its streams when the title isn't known)."""
        plan = next((p for p in self._disc_plans if f"t{p.title.id:02d}" == row["tid"]), None) if row["tid"] else None
        if plan is None:
            return row["audio_streams"]
        return self._kept_streams(plan.title)["audio"]

    def _show_track_cards(self, rows, titles):
        """Audio kept / Subtitles kept: every track of the disc's main title, ticked when it is kept."""
        from discrip.gui import newview
        main = next((p.title for p in self._disc_plans if getattr(p, "include", False)
                     and hasattr(getattr(p, "title", None), "streams")), None)
        if main is None and titles:
            main = max(titles, key=lambda t: t.duration)
        if main is None or not self._disc:
            self.track_cards.setVisible(False)
            return
        kept = self._kept_streams(main)
        kept_ids = {id(s) for k in kept.values() for s in k}
        orig = getattr(self, "_disc_details", {}).get("language_code", "")
        from discrip.verify import norm_lang
        for kind, card in (("audio", self.audio_card), ("subtitle", self.subs_card)):
            items, dropped = [], []
            for s in main.streams:
                if s.type != kind:
                    continue
                tag = "original" if kind == "audio" and orig and norm_lang(s.lang) == norm_lang(orig) \
                    and not s.commentary else ""
                if id(s) in kept_ids or tag:
                    items.append((newview.track_text(s), id(s) in kept_ids, tag))
                else:
                    dropped.append(s)
            if len(dropped) <= 2:
                items += [(newview.track_text(s), False, "") for s in dropped]
            else:                                       # a disc with 15 subtitle languages: one line
                from discrip.tracks import lang_name
                names = list(dict.fromkeys(lang_name(s.lang) if s.lang else "Untagged" for s in dropped))
                more = ", ".join(names[:5]) + (", …" if len(names) > 5 else "")
                items.append((f"{len(dropped)} more not kept: {more}", False, ""))
            card.show_tracks(items, key=(main.id, len(main.streams), orig, tuple(x[1] for x in items)))
        self.track_cards.setVisible(True)

    def _refresh_new(self, jobs=None):
        """Names over both sides, the step strip, This disc."""
        from discrip.gui import newview
        jobs = list(jobs if jobs is not None else self.queue.jobs)
        d = self._disc
        if d is not None and d.get("name"):
            self.rip_title.setText(d["name"])
            pending = getattr(self, "_pending_show_text", "")
            self.rip_sub.setText(" · ".join(x for x in (d.get("note", ""), pending) if x))
        elif d is not None and (self.rip_thread is not None or self.scanning()):
            self.rip_title.setText(d["label"])                 # no name yet: the disc's or the file's own
        elif self.rip_thread is None:
            here = next((x for x in self.drives if x.source == self.source and x.has_disc), None)
            self.rip_title.setText(self.no_drive_text if self.no_drive else
                                   (here.disc_name or "A disc without a name") if here and d is None
                                   else "Put a disc in")
            s = self._store().active()
            self.rip_sub.setText(f"{s.show} season {s.season}: next episode {s.next_episode}" if s else "")
        current = (self.worker.current if self.worker else None) or next((j for j in jobs if j.status == RUNNING), None)
        waiting = sum(j.status == PENDING for j in jobs)
        if current is not None:
            self.enc_title.setText(current.label or Path(current.dst).stem)
            self.enc_sub.setText(f"{waiting} more waiting after this" if waiting else "the last one")
        else:
            self.enc_title.setText("Nothing to encode" if not waiting else f"{waiting} waiting")
            self.enc_sub.setText("")
        self.steps.set_steps(newview.disc_steps(d, jobs))
        self._refresh_disc_tab(jobs)
        self._studio_names()

    def _build_tray(self):
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self._tray_count = 0
        self.tray = QSystemTrayIcon(disc_icon(), self)
        self.tray.setToolTip("DiscRip")
        m = QMenu()
        m.addAction("Show DiscRip", self.show_normal)
        m.addAction("Quit", self.quit_app)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda reason: self.show_normal() if reason == QSystemTrayIcon.Trigger else None)
        self.tray.show()

    def _connect(self):
        b = self.bridge
        b.log_line.connect(self.append_log)
        b.rip_label.connect(self.rip_label.setText)
        b.rip_progress.connect(self.on_rip_progress)
        b.rip_eta.connect(self.on_rip_eta)
        b.rip_sizes.connect(self.on_rip_sizes)
        b.encode_progress.connect(self.on_encode_progress)
        b.queue_changed.connect(self.refresh_queue)
        b.request.connect(self.on_request)
        b.drives.connect(self.on_drives)
        b.scanned.connect(self.on_scanned)
        b.rip_finished.connect(self.on_rip_finished)
        b.disc_ripped.connect(self._on_disc_ripped)
        b.identified.connect(self._on_identified)
        b.details.connect(self._on_details)
        b.notify.connect(self.notify)
        self.rip_btn.clicked.connect(lambda: self.start_rip())
        self.need_drive_btn.clicked.connect(self.look_for_drive)
        self.extra_lang_btn.clicked.connect(self.pick_extra_language)
        self.clear_lang_btn.clicked.connect(lambda: (self.set_extra_languages([]), self.set_subtitle_pick([])))
        self.disc_subs_btn.clicked.connect(self.check_disc_subtitles)
        self.rip_later_btn.clicked.connect(self.rip_later_clicked)
        self.fix_btn.clicked.connect(self.fix_job)
        self.retry_btn.clicked.connect(lambda: (self.queue.retry_failed(), self.refresh_queue()))
        self.clear_btn.clicked.connect(lambda: (self.queue.clear_done(), self.refresh_queue()))
        self.clear_failed_btn.clicked.connect(self.clear_failed)
        self.rename_job_btn.clicked.connect(lambda: self.rename_job())
        self.undo_rename_btn.clicked.connect(lambda: self.undo_rename())
        self.remove_job_btn.clicked.connect(lambda: self.remove_job())
        self.queue_table.customContextMenuRequested.connect(self.queue_menu)
        self.queue_table.cellClicked.connect(self._season_clicked)
        self.queue_table.cellDoubleClicked.connect(lambda row, col: self._play_row(row))
        self.queue_table.itemSelectionChanged.connect(self._update_queue_buttons)
        self.rename_session_btn.clicked.connect(self.rename_session)
        self.start_session_btn.clicked.connect(self.start_session)
        self.continue_session_btn.clicked.connect(self.continue_show)
        self.session_label.linkActivated.connect(self._session_link)
        self.end_session_btn.clicked.connect(self.end_session)
        self.review_btn.clicked.connect(self.review_pending)
        self.setup_settings_btn.clicked.connect(self.open_settings)
        self.setup_recheck_btn.clicked.connect(self._recheck)

    # ------------------------------------------------------------------ helpers
    @property
    def mode(self) -> str:
        return self.mode_group.checkedButton().property("mode")

    @property
    def source(self) -> str:
        data = self.drive_combo.currentData()
        return data or self.cfg.makemkv.drive

    def busy(self) -> bool:
        return (self.rip_thread is not None and self.rip_thread.is_alive()) or getattr(self, "_sampling", False)

    def _set_busy(self, busy: bool):
        missing = getattr(self, "setup_missing", [])
        why = "Finish setting up first: " + ", ".join(i.name for i in missing) if missing else ""
        self.rip_btn.setEnabled(not busy and not missing)
        self.rip_btn.setToolTip(why or "Rip the disc in the drive, then encode and file it")
        self._update_pause_button()
        self._show_need_drive()
        if self._was_busy and not busy:
            self.poll_timer.start(1500)            # one look at the drive now the rip is over
        self._was_busy = busy

    def nativeEvent(self, event_type, message):
        """Windows tells every window when a disc goes in or comes out: check the drive once then,
        instead of asking MakeMKV every few seconds (which spins the disc)."""
        if sys.platform == "win32" and bytes(event_type) == b"windows_generic_MSG":
            try:
                import ctypes
                from ctypes import wintypes
                msg = wintypes.MSG.from_address(int(message))
                # WM_DEVICECHANGE, DBT_DEVICEARRIVAL / DBT_DEVICEREMOVECOMPLETE, a volume (DBT_DEVTYP_VOLUME)
                if msg.message == 0x0011:
                    self._windows_ends = time.monotonic()      # Windows restarts: DiscRip opens again after it
                if msg.message == 0x0011 and self._windows_asks(int(msg.lParam or 0)):    # WM_QUERYENDSESSION: not now
                    return True, 0
                if msg.message == 0x0219 and msg.wParam == 0x0007 and self.no_drive:   # DBT_DEVNODES_CHANGED:
                    self.poll_timer.start(3000)        # something was plugged in; maybe the missing drive
                if msg.message == 0x0219 and msg.wParam in (0x8000, 0x8004) and msg.lParam:
                    if ctypes.c_uint32.from_address(msg.lParam + 4).value == 2:
                        # DEV_BROADCAST_VOLUME.dbcv_unitmask: bit 0 is A:, bit 1 is B: ...
                        mask = ctypes.c_uint32.from_address(msg.lParam + 12).value
                        self._disc_event(msg.wParam == 0x8000, [chr(65 + i) for i in range(26) if mask >> i & 1])
                        self.poll_timer.start(2000)    # a moment for the drive to settle; repeats coalesce
            except Exception:  # noqa: BLE001 - never let a stray message break the window
                pass
        return False, 0                                # Qt handles the message as usual

    def _disc_event(self, arrived: bool, letters: list[str]):
        """Windows: a disc (or a USB stick) went in or came out of these drive letters. A disc that went in
        is scanned once the drive is looked at (on_drives). While a disc rips, only one that came out first
        counts: reading a disc can make Windows announce the same one again."""
        log.debug("Windows: a disc %s %s", "went in" if arrived else "came out of", ", ".join(letters))
        for x in letters:
            if not arrived:
                self._arrived.pop(x, None)
                self._left.add(x)
                if not self.busy() and x == self._drive_letter():
                    self._disc_done = ""
            elif not self.busy() or x in self._left:
                self._arrived[x] = 0
                self._left.discard(x)

    def _report_tools(self):
        """Refresh the setup checklist; Rip disc only works once everything required is there."""
        from discrip.setupcheck import missing_required, setup_items
        items = setup_items(self.cfg, self.tools)
        self.setup_missing = missing_required(items)
        rows = []
        for i in items:
            if i.ok:
                rows.append(f"<span style='color:#2e7d32'>✔</span> {i.name}")
            else:
                mark = "<span style='color:#c62828'>✘</span>" if i.required else "<span style='color:#8d6e00'>•</span>"
                rows.append(f"{mark} <b>{i.name}</b> — {i.hint}")
        costs = [] if self.setup_missing else self._new_missing_tools()
        if costs:                                    # DiscRip works, but not all of it
            rows = [f"<b>{name}</b> isn't on this PC: {cost}." for name, cost in costs]
            names = [name for name, _ in costs if name != "Tesseract"]
            if names:
                rows.append(f"Settings → Set up this PC installs {' and '.join(names)}.")
            if len(names) < len(costs):
                rows.append("Subtitle Edit gets Tesseract by itself the first time it reads a picture subtitle.")
        self.setup_box.setTitle("Finish setting up" if self.setup_missing else "Some parts don't work yet")
        self.setup_label.setText("<br>".join(rows))
        self.setup_hide_btn.setVisible(bool(costs))
        self.setup_box.setVisible(bool(self.setup_missing or costs))
        for i in self.setup_missing:
            log.warning("Setup: %s — %s", i.name, i.hint)
        self._set_busy(self.busy())

    QUICK = {"shortest_first": "Encode the shortest first", "season_on_one_line": "A season on one line in the queue",
             "stay_on_top": "Stay on top"}
    TOOLS_HIDDEN = "tools-hidden.json"

    def _new_missing_tools(self) -> list:
        """The optional programs that are missing, without those you don't want to hear about again."""
        from discrip.setupcheck import missing_costs
        try:
            hidden = json.loads((self.cfg.state_dir / self.TOOLS_HIDDEN).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            hidden = []
        return [(name, cost) for name, cost in missing_costs(self.tools) if name not in hidden]

    def _hide_missing_tools(self):
        from discrip.setupcheck import missing_costs
        try:
            self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
            (self.cfg.state_dir / self.TOOLS_HIDDEN).write_text(
                json.dumps([name for name, _ in missing_costs(self.tools)]), encoding="utf-8")
        except OSError as exc:
            log.warning("Couldn't remember that: %s", exc)
        self._report_tools()

    def append_log(self, text: str, level: int):
        if level >= logging.ERROR:
            text = f"ERROR: {text}"
        elif level >= logging.WARNING:
            text = f"WARNING: {text}"
        self.log_view.appendPlainText(text)
        if hasattr(self, "log_tail"):
            self._show_log_tail(text, level)

    LOG_TAIL = 3

    def _show_log_tail(self, text: str, level: int):
        """The studio window's bottom strip: the log's last three lines (trouble in red)."""
        from html import escape
        from discrip.gui.newview import BAD_C, WAIT_C
        tail = getattr(self, "_log_tail", [])
        line = escape(text.splitlines()[0] if text else "")
        if len(line) > 220:
            line = line[:220] + "…"
        stamp = "" if re.match(r"\d\d:\d\d:\d\d", text) else time.strftime("%H:%M:%S")   # the log has its own
        if level >= logging.WARNING:
            line = f"<span style='color:{BAD_C}'>{line}</span>"
        tail = (tail + [(f"<span style='color:{WAIT_C}'>{stamp}</span>&nbsp;&nbsp;" if stamp else "") + line])[-self.LOG_TAIL:]
        self._log_tail = tail
        self.log_tail.setText("<br>".join(tail))

    def notify(self, title: str, text: str):
        if self.tray and not sounds.quiet_now(self.cfg):
            self.tray.showMessage(title, text, disc_icon(), 8000)

    # ------------------------------------------------------------------ drives
    def poll_drives(self):
        if self._polling or self.busy() or self.scanning() or self.tools.makemkvcon is None:
            if self.tools.makemkvcon is None:
                self.drive_status.setText("makemkvcon not found (File → Settings)")
            return
        from discrip import ripmark
        if ripmark.others(self.cfg.state_dir):     # e.g. `discrip rip` in a terminal: leave its drive alone
            self.drive_status.setText("Another DiscRip is ripping a disc; the drive is checked again when it's done")
            return
        self._polling = True

        def run():
            try:
                result = makemkv.list_drives(self.tools.makemkvcon)
            except Exception as exc:  # noqa: BLE001
                result = exc
            try:
                self.bridge.drives.emit(result)
            except RuntimeError:      # the window closed while makemkvcon was still answering
                pass
        threading.Thread(target=run, name="drive-poll", daemon=True).start()

    def on_drives(self, drives):
        self._polling = False
        if isinstance(drives, Exception):
            self.drive_status.setText(f"Can't list drives: {drives}")
            log.warning("Can't list drives: %s", drives)
            self._drives_known = self._drives_failed = True      # a drive seen earlier still counts
            self._show_studio_drives()
            self._show_need_drive()
            self._refresh_new()
            self._studio_names()
            return
        current = self.source
        self.drives = drives
        self._drives_known, self._drives_failed = True, False
        self.drive_combo.blockSignals(True)
        self.drive_combo.clear()
        for d in drives:
            self.drive_combo.addItem(f"{d.drive_name or 'Drive'} ({d.device or d.source})", d.source)
        new = self._new_disc(drives, current)
        idx = self.drive_combo.findData(new.source if new else current)
        self.drive_combo.setCurrentIndex(max(0, idx))
        self.drive_combo.blockSignals(False)
        d = next((d for d in drives if d.source == self.source), None)
        if not drives:
            self.drive_status.setText("No optical drive found")
        elif d and d.has_disc:
            self.drive_status.setText(f"<b>Disc inserted:</b> {d.disc_name or '(no label)'}")
        elif d and getattr(d, "state", None) == DRIVE_LOADING:             # just put in: look again in a moment
            self.drive_status.setText("The disc is loading…")
            QTimer.singleShot(2000, self.poll_drives)
        else:
            self.drive_status.setText("No disc")
        self._show_next_disc(bool(d and (d.has_disc or getattr(d, "state", None) == DRIVE_LOADING)))
        if (self._disc or {}).get("ready") and not (d and d.has_disc):      # the scanned disc was taken out
            self._forget_scanned()
        if not (d and (d.has_disc or getattr(d, "state", None) == DRIVE_LOADING)):
            self._disc_done = ""
        if self._series_waking is not None and d and getattr(d, "state", None) != DRIVE_LOADING:
            if d.has_disc:
                self._series_wakes(d)
            else:
                self._series_waking = None
        if new is not None and not self.series_disc_in():           # Start a series: it is ripped at once
            self.scan_new_disc(new)
        self._update_disc_spin()
        self._show_studio_drives()
        self._show_need_drive()
        self._refresh_new()
        self._studio_names()

    # ------------------------------------------------------------------ the scan of a new disc
    LOOKS = 3            # a drive that says "no disc" right after Windows saw one is asked again this often

    def _new_disc(self, drives, current):
        """The drive with a disc Windows just told of, to scan now: the chosen drive, or another one when the
        chosen drive is empty. None when there is none (or something else uses the drive)."""
        same, self._scanned_name = self._scanned_name, None
        if not self._arrived or self.busy() or self.scanning():
            return None
        found, again = [], False
        for d in drives:
            letter = (d.device or "")[:1].upper()
            if letter not in self._arrived:
                continue
            if d.has_disc:
                del self._arrived[letter]
                if same is None or d.disc_name != same:      # not the disc that was scanned just now
                    found.append(d)
            elif getattr(d, "state", None) == DRIVE_LOADING:   # still loading: it takes the time it takes
                again = True
            elif self._arrived[letter] + 1 < self.LOOKS:
                self._arrived[letter] += 1
                again = True
            else:
                del self._arrived[letter]
        letters = {(d.device or "")[:1].upper() for d in drives}
        self._arrived = {k: v for k, v in self._arrived.items() if k in letters}      # a USB stick, not a disc
        if again:
            self.poll_timer.start(3000)
        chosen = next((d for d in drives if d.source == current), None)
        if chosen is not None and chosen.has_disc:
            return chosen if chosen in found else None
        return found[0] if found else None

    def scanning(self) -> bool:
        return self.scan_thread is not None

    def scan_new_disc(self, drive):
        """A disc went in: read what is on it and show that. Nothing is ripped or asked; Rip disc does that,
        and uses this scan again instead of making its own."""
        if self.busy() or self.scanning() or self.tools.makemkvcon is None:
            return
        from discrip import identify, ripmark
        self.stop.clear()
        log.info("New disc in %s: '%s'. Scanning it; press Rip disc to rip it.", drive.device or drive.source,
                 drive.disc_name or "no label")
        self._disc = {"label": drive.disc_name or "New disc", "stage": "scan", "jobs": []}
        self._disc_plans, self._disc_details, self._add_titles = [], {}, None
        self._info = {"scanning": True}
        cfg, tool, bridge, source = self.cfg, self.tools.makemkvcon, self.bridge, drive.source
        if self.extra_languages:                         # the same track rule as the rip, so it can use this scan
            from dataclasses import replace
            cfg = replace(cfg, languages=cfg.languages.with_extra(list(self.extra_languages)))

        def progress(fraction, step):
            if step.startswith("Scanning"):              # "Scanned before" isn't a step to show
                bridge.rip_progress.emit(fraction, step)

        def run():
            try:
                with ripmark.ripping(cfg.state_dir, source), makemkv.language_rule(cfg, tool) as extra:
                    result = identify.scan(cfg, tool, source, extra, on_progress=progress)
            except Exception as exc:  # noqa: BLE001 - shown in the window
                result = exc
            try:
                bridge.scanned.emit(drive.disc_name, result)
            except RuntimeError:                         # the window closed meanwhile
                pass
        self.scan_thread = threading.Thread(target=run, name="scan", daemon=True)
        self._mark_done(self.rip_bar, False)
        self._rip_suspect = ""
        self.rip_poster.clear()
        if hasattr(self, "wrong_btn"):                   # it was for the disc before
            self.wrong_btn.setVisible(False)
        self.rip_label.setText("Scanning the new disc…")
        self.rip_bar.setRange(0, 0)
        self.scan_thread.start()
        self._set_busy(self.busy())
        self._show_disc_boxes()
        self._show_info()
        self._show_timeline()

    def _wait_for_scan(self):
        """For a thread that needs the drive: until the new disc's scan is over."""
        t = self.scan_thread
        if t is not None:
            t.join()

    def on_scanned(self, disc_name: str, result):
        """The new disc's scan is over: show what is on it, unless a rip was started meanwhile."""
        self.scan_thread = None
        if self._quitting:
            return
        if self._arrived:                                # Windows told of a disc while this one was read
            self._scanned_name = disc_name
            self.poll_timer.start(1500)
        self._set_busy(self.busy())
        if self.rip_thread is not None or self.busy():
            return                                       # Rip disc was pressed: the window shows the rip
        self.rip_bar.setRange(0, 1000)
        self.rip_bar.setValue(0)
        self.rip_bar.setFormat("")
        if isinstance(result, Exception):
            cancelled = self.stop.is_set()
            self.rip_label.setText("Scan cancelled" if cancelled else f"The scan failed: {result}")
            if not cancelled:
                log.warning("Couldn't scan the new disc: %s", result)
            self._forget_scanned()
            self.poll_timer.start(1500)                  # is the disc still there?
            return
        sc, db = result, result.db
        name = (db.media_title if db else "") or sc.label or disc_name or "Disc"
        titles = list(sc.info.titles)
        self._disc = {"label": name, "name": name, "stage": "scan", "jobs": [], "identified": bool(db), "ready": True,
                      "note": sc.label if db and sc.label != name else ""}
        self._disc_details = {"format": pipeline.disc_format(sc), "disc_kind": sc.kind, "titles": titles,
                              "langs": self.cfg.languages}
        self._info = {"scanned": (name, self._disc_details["format"], [t.duration for t in titles])}
        self.rip_label.setText(f"{len(titles)} title{'s' if len(titles) != 1 else ''} on the disc. "
                               + (self.WAITS if self.series_waits else self.PRESS)
                               + (" The drive couldn't read part of it: clean the disc and put it in again."
                                  if sc.lost else ""))
        if db and db.media_type.lower() in ("movie", "series"):
            self._load_poster(name, db.year, "movie" if db.media_type.lower() == "movie" else "tv", self.rip_poster)
        self._show_disc_boxes()
        self._show_info()
        self._show_preset()
        self._show_timeline()
        self._show_studio_drives()

    def _forget_scanned(self):
        """Back to an empty window: the scanned disc was taken out, or couldn't be scanned."""
        if (self._disc or {}).get("ready"):
            self.rip_label.setText("")
        self._disc, self._disc_plans, self._disc_details, self._info = None, [], {}, {}
        self._add_titles = None
        self.rip_poster.clear()
        self.timeline_label.setText("Put a disc in and press <b>Rip disc</b>.")
        self._show_disc_boxes()
        self._show_info()
        self._refresh_new()

    @property
    def no_drive(self) -> bool:
        """MakeMKV has looked and there is no drive to use (False while it hasn't answered yet)."""
        return self._drives_known and not self.drives

    @property
    def no_drive_text(self) -> str:
        return "Can't check for a disc drive" if self._drives_failed else "No disc drive"

    def look_for_drive(self):
        """A press on Need disc drive: look again."""
        self.drive_status.setText("Looking for drives…")
        self.poll_drives()

    def _show_need_drive(self):
        """Without a disc drive there is nothing to rip: one wide Need disc drive takes the place of the top
        bar's buttons. A disc file dropped on the window still rips, with Pause and Cancel back for that long;
        they are there too while something encodes."""
        if not hasattr(self, "studio_cpu") or not hasattr(self, "_drive_actions"):
            return                                       # the window is still being built
        busy, none, wide = self.busy(), self.no_drive, self.width() >= self.NARROWER
        need = none and not busy
        self.need_drive_btn.setVisible(need)
        self.need_drive_btn.setText("Can't check for a disc drive: press to try again" if self._drives_failed
                                    else "Need disc drive")
        self.need_drive_btn.setToolTip("DiscRip can't see a disc drive. Plug one in and it is found by itself, or "
                                       "press here to look again.\nYou can also drop an ISO file or a disc folder "
                                       "on the window to rip that.")
        self.rip_btn.setVisible(not none)
        self.series_btn.setVisible(not none and (wide or self.series_on))      # else in the Disc menu
        self.cancel_btn.setVisible(not need or self.cancel_btn.isEnabled())
        self.pause_btn.setVisible(not need or self.pause_btn.isEnabled())
        planned = self.rip_at is not None                # a delayed start stays in view
        self.rip_later_btn.setVisible(planned or (wide and not none))
        self._header_line.setVisible(self.rip_later_btn.isVisibleTo(self))
        self.studio_status.setVisible(wide and not need)
        if need or not wide:
            self.studio_cpu.hide()                       # shown again by the next refresh when there's room
        for a in self._drive_actions:
            a.setEnabled(not none)
        self.disc_subs_btn.setEnabled(not none)
        self.help_label.setText(self.HOW_NO_DRIVE if none else self.HOW_TO_RIP)
        if self._disc is None:
            self.timeline_label.setText("Plug in a disc drive, or drop an ISO file or a disc folder here." if none
                                        else "Put a disc in and press <b>Rip disc</b>.")

    # ------------------------------------------------------------------ ripping
    def _ensure_tools(self, *names) -> bool:
        try:
            self.tools.require(*names)
            return True
        except ToolNotFound as exc:
            QMessageBox.warning(self, "Program missing", str(exc))
            return False

    # ------------------------------------------------------------------ one-time extra language
    def _show_languages(self):
        always = ", ".join(self.cfg.languages.audio)
        text = always
        if self.extra_languages:
            text += f" <b style='color:#1565c0'>+ {describe_extra(self.extra_languages)}</b>"
        picked = getattr(self, "subtitle_pick", [])
        if picked:
            text += f" · <b style='color:#1565c0'>subtitle {', '.join(map(str, picked))}</b>"
        if self.extra_languages or picked:
            text += " (next rip only)"
        self.lang_label.setText(text)
        self.clear_lang_btn.setVisible(bool(self.extra_languages or picked))

    def set_subtitle_pick(self, picks: list[int]):
        self.subtitle_pick = list(picks)
        self._show_languages()

    def check_disc_subtitles(self):
        """2-minute sample of the disc's main title -> the subtitle check -> a pick for the next rip."""
        from discrip import samplerip, subcheck, vlcplay
        if self.busy() or not self._ensure_tools("makemkvcon"):
            return
        if self.tools.mkvmerge is None:
            QMessageBox.warning(self, "Check subtitles", "Checking subtitles needs MKVToolNix (mkvmerge).")
            return
        cfg, tools, source, extra = self.cfg, self.tools, self.source, list(self.extra_languages)
        status = {"text": "Reading the disc…"}

        def work():
            from dataclasses import replace
            c = replace(cfg, languages=cfg.languages.with_extra(extra)) if extra else cfg
            self._wait_for_scan()
            sample = samplerip.rip_sample(c, tools, source, on_status=lambda t: status.update(text=t))
            status["text"] = "Reading the subtitles of the sample…"
            reports = samplerip.renumber(subcheck.check_file(tools.mkvmerge, sample.path), sample.numbers)
            moments = subcheck.sample_moments(reports, skip=samplerip.SKIP_OPENING)
            for r in reports:
                for t in moments:
                    e = subcheck.shown_at(r, t)
                    if e is not None:
                        e.render()
            return sample, reports, moments, subcheck.audio_tracks(tools.mkvmerge, sample.path), vlcplay.find_vlc()

        self._sampling = True                  # no drive polling / rips while MakeMKV samples the disc
        self._set_busy(True)
        self._background("Ripping a 4-minute sample of the disc…", work, self._show_disc_subtitles, status)

    def _show_disc_subtitles(self, result):
        from discrip import samplerip
        self._sampling = False
        self._set_busy(False)
        if isinstance(result, Exception):
            samplerip.remove_sample(self.cfg)          # nothing half-made left behind
            QMessageBox.warning(self, "Check subtitles", f"The disc check didn't work: {result}")
            return
        sample, reports, moments, audio, vlc = result
        try:
            if not reports:
                QMessageBox.information(self, "Check subtitles", "The disc's main title has no subtitle tracks "
                                        "in your languages.")
                return
            dlg = SubtitleCheckDialog(sample.path, reports, moments, "disc", self, audio=audio, vlc=vlc)
            dlg.setWindowTitle(f"Subtitles on {sample.label} (title {sample.title.id}, 4-minute sample)")
            if dlg.exec() == QDialog.Accepted:
                self.set_subtitle_pick(dlg.picks())
                log.info("The next rip keeps subtitle %s", ", ".join(map(str, dlg.picks())))
        finally:
            samplerip.remove_sample(self.cfg)

    def set_extra_languages(self, codes: list[str]):
        self.extra_languages = list(codes)
        self._show_languages()

    def pick_extra_language(self):
        dlg = ExtraLanguageDialog(self.cfg.languages.audio, self.extra_languages, self)
        if dlg.exec() == QDialog.Accepted:
            self.set_extra_languages(dlg.values() or [])

    def start_rip(self, source: str | None = None, series_only: bool = False):
        if self.busy() or (not source and self.no_drive) or not self._ensure_tools("makemkvcon", "handbrake"):
            return
        self.stop.clear()
        self._rip_disc_name = next((d.disc_name for d in self.drives if d.source == (source or self.source)), None)
        self._arrived.clear()                           # the rip reads whatever disc is in now
        self._left.clear()
        ui = GuiUI(self.bridge, self.stop, interactive=True)
        ui.later = self._subtitle_note
        ui.find_films = lambda query, minutes=None: pipeline.film_candidates(self.cfg, query, minutes=minutes)
        opts = pipeline.RipOptions(source=source or self.source, mode=self.mode,
                                   extra_languages=list(self.extra_languages), subtitle_pick=list(self.subtitle_pick),
                                   episodes=self.episodes_spin.value(), film_only=self.film_only_btn.isChecked(),
                                   show_choice=pipeline.ShowChoice(), skip_title=self._skip_title,
                                   series_only=series_only, in_turn=self.series_on, follows=self._series_follows)
        self._show_choice = opts.show_choice
        self._add_titles = opts.add_titles = pipeline.AddTitles()
        self.episodes_spin.setValue(0)                  # next rip only
        self.film_only_btn.setChecked(False)
        drive = next((d for d in self.drives if d.source == opts.source), None)
        file = Path(opts.source.split(":", 1)[1]).name if opts.source.startswith(("iso:", "file:")) else ""
        self._rip_file = file
        self._disc = {"label": (drive.disc_name if drive else "") or file or opts.source, "stage": "scan", "jobs": [],
                      "since": time.strftime("%Y-%m-%d %H:%M:%S")}
        self._disc_plans = []
        self._info = {"scanning": True}
        self._show_info()
        self._show_timeline()
        cfg, tools, queue, bridge = self.cfg, self.tools, self.queue, self.bridge

        def run():
            result, error = None, None
            try:
                self._wait_for_scan()                    # a disc just put in: its scan is used, not made twice
                if self.stop.is_set():
                    raise makemkv.MakeMKVError("Cancelled")
                result = pipeline.rip_disc(cfg, tools, queue, opts, ui)
                if (result.ripped or result.send_back) and cfg.behavior.eject_when_done and opts.source.startswith(("disc:", "dev:")):
                    discplatform.eject(discplatform._drive_for(tools.makemkvcon, opts.source), opts.source)
            except BaseException as exc:  # noqa: BLE001 - reported in the GUI
                error = exc
            bridge.rip_finished.emit(result, error)

        self.rip_thread = threading.Thread(target=run, name="rip", daemon=True)
        self._set_busy(True)
        self.rip_label.setText("Scanning disc…")
        self._rip_eta.reset()
        self._rip_suspect = ""
        self._rip_moved = (-1.0, time.monotonic())
        self._mark_done(self.rip_bar, False)
        self.rip_poster.clear()
        self.rip_bar.setRange(0, 0)  # busy indicator until the first progress
        self.rip_thread.start()
        self._update_pause_button()                     # Pause works from the start
        self._refresh_new()
        self._studio_names()

    def on_rip_eta(self, seconds):
        self._rip_known_eta = seconds

    def on_rip_progress(self, fraction: float, status: str):
        if fraction < 0:                    # a step after the rip with no progress of its own: say what it is
            self.rip_bar.setRange(0, 1000)
            self.rip_bar.setValue(1000)
            self.rip_bar.setFormat(f"Ripped  —  now: {status}")
            self.rip_label.setText(status)
            self._refresh_disc_tab()
            return
        if self._disc is not None and self._disc["stage"] == "scan" and not status.startswith("Scanning"):
            self._disc["stage"] = "rip"
            self._show_timeline()
        if self._rip_moved is None or fraction != self._rip_moved[0]:
            self._rip_moved = (fraction, time.monotonic())
        if self.rip_bar.maximum() == 0:
            self.rip_bar.setRange(0, 1000)
        self.rip_bar.setValue(int(fraction * 1000))
        left = ""
        if status.startswith("Scanning"):
            self._rip_eta.reset()
            self._rip_sizes, self._disc_left = (0, 0), (0, None)      # another disc
        else:
            eta = self._rip_eta.update(fraction)
            known = getattr(self, "_rip_known_eta", None)
            if known is not None:           # from the rip itself: drive pauses counted
                eta = known
            self._rip_left = eta            # this title
            self._count_disc_left(fraction, eta)
            if eta is not None and fraction < 1.0:
                from datetime import datetime, timedelta
                end = datetime.now() + timedelta(seconds=eta)
                left = f"  —  about {fmt_duration(eta)} left (done around {end:%H:%M})"
        from discrip.makemkv import is_pause_status
        rereading = is_pause_status(status)
        if rereading:                       # the drive is working on a hard spot: show it moving
            from discrip.progress import spinner
            status = f"{spinner(time.monotonic())} {status}"
        self._note_reread(rereading)
        self.rip_bar.setFormat(f"{fraction * 100:.1f}%{left}  {status}".rstrip())
        if hasattr(self, "rip_stats"):
            self._show_rip_stats(status, rereading)
        self._rip_fraction = fraction
        self._refresh_disc_tab()

    def on_rip_sizes(self, sizes):
        """A title starts: its size, and that of the titles after it on this disc."""
        self._rip_sizes, self._disc_left = tuple(sizes), (sum(sizes), None)

    def _count_disc_left(self, fraction: float, eta: float | None):
        """How much of the whole disc is left: (bytes, seconds or None). The titles still to come are
        expected to read as fast as this one."""
        now, after = getattr(self, "_rip_sizes", (0, 0))
        mine = now * (1 - max(0.0, min(1.0, fraction)))
        if eta and mine and 0.01 < fraction < 0.99:
            self._rip_pace = eta / mine                 # seconds per byte
        pace = getattr(self, "_rip_pace", None)
        known = eta if after == 0 else (eta or 0) + after * pace if pace and (eta or not mine) else None
        self._disc_left = (int(mine + after), known)

    def _disc_left_text(self) -> str:
        """'12.3 GB · 25 min': what is left of the whole disc ('' when its sizes aren't known)."""
        from discrip.gui.newview import fmt_size
        size, seconds = getattr(self, "_disc_left", (0, None))
        if not size:
            return ""
        return fmt_size(size) + (f" · about {fmt_duration(seconds)}" if seconds else "")

    def _ripped_bytes(self):
        """(title id, bytes read of it so far) for the title being ripped: MakeMKV's progress times the
        title's size. None when it isn't known (a film disc before its title is picked)."""
        from discrip import pipeline as pl
        if (self._disc or {}).get("stage") != "rip" or not self._disc_plans:
            return None
        have = {j.title_key for j in self._disc_jobs(self.queue.jobs) if j.title_key}
        from discrip.gui.newview import rip_order
        now = next(iter(rip_order(self._disc_plans, have, pl.title_key)), None)
        size = getattr(getattr(now, "title", None), "size_bytes", 0)
        if not size:
            return None
        return now.title.id, int(size * max(0.0, min(1.0, self._rip_fraction)))

    def _show_rip_stats(self, status: str, rereading: bool):
        """Under the rip bar: how fast the drive reads (and how many times the disc's 1x), the time
        left, how often the drive had to re-read a hard spot, and when the disc started."""
        from discrip.gui.newview import RipSpeed, fmt_speed, times_speed
        if "Scanning" in status[:12]:
            self._rereads, self._was_rereading = 0, False
        if rereading and not getattr(self, "_was_rereading", False):
            self._rereads = getattr(self, "_rereads", 0) + 1
        self._was_rereading = rereading
        if getattr(self, "_rip_speed", None) is None:
            self._rip_speed = RipSpeed(self.cfg.paths.rip_dir, progress=self._ripped_bytes)
        cutting = status.startswith("Cutting ")              # the disc is read: there is no drive to be slow or stalled
        if cutting:
            bps, speed = None, "cutting"
            self.rip_label.setText(status)                   # not "Finding the chapter marks" any more
        else:
            bps = self._rip_speed.sample() if (self._disc or {}).get("stage") == "rip" else None
            speed = fmt_speed(bps)
            self._watch_speed(bps)
        times = times_speed(bps, getattr(self, "_disc_details", {}).get("format", ""))
        left = getattr(self, "_rip_left", None)
        since = (self._disc or {}).get("since", "")
        disc_left = self._disc_left_text()
        self.rip_disc_left.setText(f"Left on the disc: {disc_left}")
        self.rip_disc_left.setVisible(bool(disc_left))
        self.rip_stats.show_values({"Speed": speed + (f" · {times}" if times else ""),
                                    "Time left": fmt_duration(left) if left else "",
                                    "Re-reads": str(getattr(self, "_rereads", 0)),
                                    "Started": since[11:] if len(since) > 11 else since})

    def on_rip_finished(self, result, error):
        if self._arrived:              # the ripped disc came out and went back in during the rip: not a new one
            self._scanned_name = getattr(self, "_rip_disc_name", None)
        self._note_disc_done(result)
        self._note_season_done(result)
        self._finishing_rip = True                       # an update that waits for the rip: not under its messages
        try:
            with self.questions_on_top():                # "Rip failed" too
                self._finish_rip(result, error)
        finally:
            self._finishing_rip = False
        left = self._show_choice.take() if self._show_choice else None
        self._show_choice = None
        self._pending_show_text = ""
        if left and error is None and result is not None and result.ripped:
            self._switch_show_now(left)                  # picked after the last title was queued
        elif left:
            log.info("Wrong show: %s not used, the rip stopped first (pick it again if it's right)", left["name"])
        if self._disc is not None and (error is not None or result is None or not result.ripped):
            self._disc["stage"] = "failed" if error is not None and not self.stop.is_set() else "stopped"
            self._show_timeline()
        if getattr(self, "_quit_after_rip", False):     # "Quit after this rip"
            self._quit_after_rip = False
            log.info("The rip is done: quitting as asked.")
            self._quitting = True
            QTimer.singleShot(0, self.close)

    def _finish_rip(self, result, error):
        self.rip_thread = None
        self._apply_film_choice()                      # Wrong film picked while it ripped: the films queued since
        self._rip_moved = None
        self._reread_since, self._rip_trouble = None, ""
        self._skip_title.take()                     # a Skip pressed as the rip ended: not for the next disc
        self.rip_bar.setRange(0, 1000)
        self._set_busy(False)
        self._info.pop("scanning", None)            # stopped or failed before the disc was known
        self._show_info()
        self.refresh_queue()
        self.refresh_session()
        if error is not None:
            if self.stop.is_set():
                self.rip_label.setText("Ripping: cancelled")
                return
            self.rip_label.setText("Ripping: failed")
            self._rip_suspect = f"The rip failed: {error}"
            self._paint_bars()
            sounds.disc_done(self.cfg, ok=False)
            log.error("%s", error)
            self._rip_error(str(error))
            return
        if result.skipped:
            self.rip_label.setText(f"Skipped: {result.skipped}")
            if result.send_back:                     # the big line says which disc to put in instead
                self._next_disc = next_disc_text(self._store().active())
                self.next_disc_label.setText(self._next_disc)
            elif self.series_on:                     # you may be away from the window: the disc went in by itself
                self.notify("DiscRip", f"Not ripped: {result.skipped}")
            return
        self.rip_bar.setValue(1000)
        self._rip_suspect = f"Check this disc: {result.flagged}" if result.flagged else ""
        self._mark_done(self.rip_bar, bool(result.ripped))
        self.rip_label.setText(f"Ripped {len(result.ripped)} title(s) from {result.label}"
                               + (f" — note: {result.warning}" if getattr(result, "warning", "") else ""))
        self._on_disc_ripped(result)
        self._next_disc_ripped(result)
        if result.ripped:
            sounds.disc_done(self.cfg)
        if self.extra_languages and result.ripped:
            log.info("Extra language %s was for that disc only; back to %s.", describe_extra(self.extra_languages),
                     ", ".join(self.cfg.languages.audio))
            self.set_extra_languages([])           # one time: the next disc uses Settings again
        if self.subtitle_pick and result.ripped:
            self.set_subtitle_pick([])
        msg = ("Rip done — insert the next disc." + (" It starts by itself." if self.series_on else "") + (f" Flagged: {result.flagged}" if result.flagged else "")
               + (f" Note: {result.warning}" if getattr(result, "warning", "") else ""))
        self.notify("DiscRip", msg)

    def _rip_error(self, error: str):
        """The error, with the one button that does what is needed."""
        from discrip import fixes
        fix = fixes.fix_for(error)
        box = QMessageBox(QMessageBox.Warning, "Rip failed", error, QMessageBox.Close, self)
        if fix.why:
            box.setInformativeText(fix.why)
        button = box.addButton(fix.label, QMessageBox.AcceptRole)
        box.setDefaultButton(button)
        box.exec()
        if box.clickedButton() is button:
            QTimer.singleShot(0, lambda: self.do_fix(fix.do, self.rip_btn.click))

    def do_fix(self, do: str, again):
        """`again()`: what "Try again" does here."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from discrip import fixes, makemkvkey
        if do == fixes.ROOM:
            if self.make_room():
                again()
        elif do in (fixes.INSTALL, fixes.UPDATE):
            self.setup_pc()
        elif do == fixes.KEY:
            QDesktopServices.openUrl(QUrl(makemkvkey.PAGE))
        elif do == fixes.SETTINGS:
            self.open_settings()
        else:
            again()

    def make_room(self) -> bool:
        """Raw rips whose film is finished and in the library, deleted when you say yes. Nothing to delete: the rip
        folder opens. True when there is more room now."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from discrip import fixes
        old, gb = fixes.leftovers(self.cfg, list(self.queue.jobs)), 1024 ** 3
        if not old:
            QMessageBox.information(self, "Make room", "DiscRip has no old raw rips left to delete, so its rip folder "
                                    "opens now: delete or move something there or on the same drive, and try again.")
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.cfg.paths.rip_dir)))
            return False
        names = "\n".join(f"{p.name}: {size / gb:.1f} GB" for p, size in old[:12])
        more = f"\n… and {len(old) - 12} more" if len(old) > 12 else ""
        if QMessageBox.question(self, "Make room", f"These raw rips are encoded and in your library, so they aren't "
                                f"needed any more. Delete them and free {sum(s for _, s in old) / gb:.1f} GB?\n\n"
                                f"{names}{more}") != QMessageBox.Yes:
            return False
        freed = 0
        for p, size in old:
            try:
                p.unlink()
                freed += size
                log.info("Deleted to make room: %s", p)
            except OSError as exc:
                log.warning("%s couldn't be deleted: %s", p, exc)
        return freed > 0

    def save_for_new_pc(self):
        from discrip import moving
        name, _ = QFileDialog.getSaveFileName(self, "Save everything for a new PC",
                                              str(Path.home() / "DiscRip for my new PC.zip"), "Zip file (*.zip)")
        if not name:
            return
        try:
            moving.save(self.cfg, Path(name))
        except moving.MoveError as exc:
            QMessageBox.warning(self, "New PC", str(exc))
            return
        QMessageBox.information(self, "New PC", f"Saved in {name}.\n\nOn the new PC: open DiscRip there and pick "
                                "Settings, Read everything from another PC.\n\nIt holds your settings with their keys "
                                "(TMDB and such), so keep it to yourself. Films, raw rips and the e-mail password "
                                "aren't in it.")

    def read_other_pc(self):
        from discrip import moving
        if self.jobs_running():
            QMessageBox.information(self, "Another PC", "Try again when nothing is ripping or encoding.")
            return
        name, _ = QFileDialog.getOpenFileName(self, "Read everything from another PC", str(Path.home()),
                                              "Zip file (*.zip)")
        if not name:
            return
        try:
            what = moving.look(Path(name))
            if QMessageBox.question(self, "Another PC", f"{what}.\n\nPut its settings, history and learned discs in "
                                    "place of the ones on this PC? What is here now is kept in a folder of its own. "
                                    "DiscRip closes and opens again.") != QMessageBox.Yes:
                return
            moving.bring_in(Path(name), self.cfg.state_dir)
        except moving.MoveError as exc:
            QMessageBox.warning(self, "Another PC", str(exc))
            return
        self._quitting = self.restart_after = True
        self.close()

    def _look_at_key(self):
        """MakeMKV's free key ends soon? Told a few days before."""
        if not self.cfg.behavior.check_updates or getattr(self, "_key_asked", None) == time.strftime("%Y-%m-%d"):
            return
        self._key_asked = time.strftime("%Y-%m-%d")
        from discrip import makemkvkey
        cfg, result = self.cfg, {}
        t = threading.Thread(target=lambda: result.update(text=makemkvkey.look(cfg)), name="key", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(500, poll)
                return
            if result.get("text"):
                self.notify("DiscRip", result["text"].partition(" Paste it")[0])
            self._count_notes()
        QTimer.singleShot(500, poll)

    def _make_side_menus(self):
        """Pause and Cancel each open three choices: ripping, encoding or both."""
        self._pause_acts, self._cancel_acts = {}, {}
        for button, acts, slot in ((self.pause_btn, self._pause_acts, self._pause_clicked),
                                   (self.cancel_btn, self._cancel_acts, self._cancel_clicked)):
            menu = QMenu(button)
            for side in (*proc.SIDES, "both"):
                acts[side] = menu.addAction("")
                acts[side].triggered.connect(lambda _=False, side=side, slot=slot: slot(side))
            button.setMenu(menu)
        for side, act in self._cancel_acts.items():
            act.setText(f"Cancel {side}")

    def _pause_clicked(self, side: str):
        if side == "both":
            self.toggle_pause()
        else:
            self.set_paused(not proc.user_paused(side), side)

    def _cancel_clicked(self, side: str):
        if side == proc.RIP:
            self.cancel()
        elif side == proc.ENCODE:
            self.cancel_encoding()
        else:
            self.cancel_both()

    def _cancellable(self) -> tuple:
        """(the encode that runs or None, the ones that wait). One that is encoded already is only checked and filed."""
        now = self.worker.current if self.worker else None
        return now, [j for j in list(self.queue.jobs) if j.status == PENDING and not j.stage]

    def _update_pause_button(self):
        """Pause works while something rips or encodes (or waits to); Resume always while paused. The same for
        each of the choices in the two menus."""
        rips = self.busy() or self.scanning()
        encodes = any(j.status in (RUNNING, PENDING) for j in list(self.queue.jobs))
        held = {side: proc.user_paused(side) for side in proc.SIDES}
        for side, works in ((proc.RIP, rips), (proc.ENCODE, encodes)):
            self._pause_acts[side].setText(f"{'Resume' if held[side] else 'Pause'} {side}")
            self._pause_acts[side].setEnabled(works or held[side])
        self._pause_acts["both"].setText(("Resume" if all(held.values()) else "Pause") + " both")
        self._pause_acts["both"].setEnabled(rips or encodes or any(held.values()))
        self.pause_btn.setEnabled(rips or encodes or any(held.values()))
        self.pause_btn.setText("Resume" if any(held.values()) else "Pause")
        self.pause_btn.setToolTip(
            f"Paused: {' and '.join(s for s in proc.SIDES if held[s])}. Press to carry on from the same spot."
            if any(held.values()) else
            "Pause ripping, encoding or both where they are; Resume carries on from the same spot")
        now, waiting = self._cancellable()
        self._cancel_acts[proc.RIP].setEnabled(rips)
        self._cancel_acts[proc.ENCODE].setEnabled(bool(now or waiting))
        self._cancel_acts["both"].setEnabled(bool(rips or now or waiting))
        self.cancel_btn.setEnabled(bool(rips or now or waiting))
        self._show_need_drive()
        self._update_disc_spin()

    def _update_disc_spin(self):
        """The disc beside the Disc box turns while the drive reads it (not while paused)."""
        if not hasattr(self, "disc_spin"):
            return
        d = next((d for d in getattr(self, "drives", []) if d.source == self.source), None)
        if (self.rip_thread is not None or self.scanning()) and not proc.user_paused(proc.RIP):
            self.disc_spin.set_state("spinning")
        elif self.rip_thread is not None or self.scanning() or (d is not None and d.has_disc):
            self.disc_spin.set_state("still")
        else:
            self.disc_spin.set_state("empty")

    def toggle_pause(self):
        """Ctrl+P and "both": pause everything, or carry on with everything when all of it is paused."""
        self.set_paused(not all(proc.user_paused(side) for side in proc.SIDES))

    def set_paused(self, on: bool, *sides):
        """Freeze ripping (and cutting), encoding or (neither named) both where they are; Resume carries on from the
        same spot. While only the rip is paused, an encode that waited for the disc goes on."""
        sides = sides or proc.SIDES
        for side in sides:
            if on:
                proc.pause_by_user(side)
                continue
            gap = proc.resume_by_user(side)
            # the paused time is not "no progress": the stuck warnings start counting again from now
            if side == proc.RIP and self._rip_moved:
                self._rip_moved = (*self._rip_moved[:-1], self._rip_moved[-1] + gap)
            if side == proc.ENCODE and self._enc_moved:
                self._enc_moved = (*self._enc_moved[:-1], self._enc_moved[-1] + gap)
        now = self.worker.current if self.worker else None
        if not on and proc.ENCODE in sides and now is not None:
            self.enc_label.setText(f"Encoding {now.label}")     # until HandBrake tells more
        if on and proc.RIP in sides and self.busy():
            self.rip_label.setText("Ripping: paused — press Resume to carry on")
        self.refresh_queue()

    def cancel(self):
        """Stop the rip: kills makemkvcon; MakeMKV settings are restored by the rip thread."""
        self.stop.set()
        proc.terminate_side(proc.RIP)           # also cutting into episodes; encodes keep running, they're in the queue
        if proc.user_paused(proc.RIP):
            self.set_paused(False, proc.RIP)    # nothing left to hold: the next disc isn't paused from the start
        log.warning("Cancelling…")

    def cancel_encoding(self):
        """Cancel encoding: asks first, because hours of work can be lost, and whether the ones that wait go too."""
        now, waiting = self._cancellable()
        if now is None and not waiting:
            return
        box, no = self._cancel_box("Cancel encoding", now, waiting)
        one = box.addButton("Cancel this one", QMessageBox.DestructiveRole) if now and waiting else None
        n = len(waiting) + bool(now)
        box.addButton("Cancel it" if n == 1 else f"Cancel all {n}", QMessageBox.DestructiveRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is None or clicked is no:
            return
        self._cancel_encodes(now, [] if one is not None and clicked is one else waiting)

    def cancel_both(self):
        now, waiting = self._cancellable()
        rips = self.busy() or self.scanning()
        if now or waiting:
            box, no = self._cancel_box("Cancel ripping and encoding" if rips else "Cancel encoding", now, waiting)
            box.addButton("Cancel both" if rips else "Cancel encoding", QMessageBox.DestructiveRole)
            box.exec()
            if box.clickedButton() in (None, no):
                return
        if self.busy() or self.scanning():
            self.cancel()
        self._cancel_encodes(now, waiting)

    def _cancel_box(self, title, now, waiting):
        """(the question before an encode is cancelled, its "Keep going" button)."""
        lines = []
        if now is not None:
            at = self._enc_fraction[1] if self._enc_fraction[0] == now.id else None
            lines.append(f"{now.label} is being encoded" + (f" and is {at * 100:.0f}% done." if at else "."))
        if waiting:
            lines.append(f"{len(waiting)} encode{'s' if len(waiting) != 1 else ''} "
                         f"{'wait' if len(waiting) != 1 else 'waits'} in the queue.")
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(" ".join(lines))
        box.setInformativeText("The ripped files are kept, so no disc has to be ripped again. Retry failed encodes them "
                               "after all, from the beginning.")
        no = box.addButton("Keep going", QMessageBox.RejectRole)
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        return box, no

    def _cancel_encodes(self, now, waiting):
        if self.worker is None:
            self.queue.cancel_waiting(waiting)
        else:
            self.worker.cancel([*waiting, *([now] if now else [])])
        if proc.user_paused(proc.ENCODE) and not self._cancellable()[1]:
            self.set_paused(False, proc.ENCODE)
        self.refresh_queue()

    # ------------------------------------------------------------------ dialogs requested by the core
    def on_request(self, req: Request):
        with self.questions_on_top():                    # Start a series: in front of every other program
            self._answer(req)

    def _answer(self, req: Request):
        """Cancel (or closing the window) also stops the series while Start a series is on (series_cancelled); in
        a yes/no box Cancel is its own button then, as No is an answer."""
        self.show_normal()
        said = True
        try:
            if req.kind == "titles":
                d = TitlePickerDialog(*req.args, parent=self)
                said = d.exec() == QDialog.Accepted
                req.result = d.selected_ids() if said else None
            elif req.kind == "confirm":
                question, default = req.args
                r = QMessageBox.question(self, "DiscRip", question, QMessageBox.Yes | QMessageBox.No
                                         | (QMessageBox.Cancel if self.series_on else QMessageBox.NoButton),
                                         QMessageBox.Yes if default else QMessageBox.No)
                req.result, said = r == QMessageBox.Yes, r in (QMessageBox.Yes, QMessageBox.No)
            elif req.kind == "languages":
                question, offered, suggested = req.args
                d = ExtraLanguageDialog(self.cfg.languages.audio, suggested, self, intro=question,
                                        offered=offered)
                said = d.exec() == QDialog.Accepted
                req.result = (d.values() or []) if said else []
            elif req.kind == "series":
                from discrip.gui.dialogs import StartSessionDialog
                show, season, first, why = req.args
                d = StartSessionDialog(self, show, season)
                d.for_disc(first, why)
                said = d.exec() == QDialog.Accepted and bool(d.values()[0])
                req.result = (d.values()[0], d.values()[1], d.values()[2] or 1) if said else None
            elif req.kind == "text":
                question, default = req.args
                text, ok = QInputDialog.getText(self, "DiscRip", question, text=default)
                req.result, said = text if ok else None, ok
            elif req.kind == "film":
                from discrip.gui.filmdialog import FilmGuessDialog
                d = FilmGuessDialog(*req.args, parent=self)
                req.result = d.choice() if d.exec() == QDialog.Accepted else None
            elif req.kind == "otherdisc":
                req.result = self.ask_other_disc(*req.args)
            elif req.kind == "editions":
                d = EditionsDialog(*req.args, parent=self)
                said = d.exec() == QDialog.Accepted
                req.result = d.answer() if said else None
            elif req.kind == "review":
                plans, show, naming, first, session = req.args
                d = EpisodeReviewDialog(plans, show, naming, first, session, parent=self,
                                        state_dir=self.cfg.state_dir)
                if self._disc is not None:
                    self._disc["reviewing"] = True
                    self._refresh_new()
                req.result = said = d.exec() == QDialog.Accepted
                if self._disc is not None:
                    self._disc.update(reviewing=False, reviewed=bool(req.result))
                if req.result:
                    self._disc_plans = plans
                self._refresh_new()
            elif req.kind == "tracks":
                d = TrackPickerDialog(*req.args, parent=self)
                said = d.exec() == QDialog.Accepted
                req.result = d.selection() if said else None
            elif req.kind == "sublang":
                from discrip import vlcplay
                d = SubtitleLanguageDialog(*req.args, vlc=vlcplay.find_vlc(), parent=self)
                said = d.exec() == QDialog.Accepted
                req.result = d.answer() if said else None
            if not said and self.series_on:
                self.series_cancelled(req)
        finally:
            req.done.set()

    # ------------------------------------------------------------------ encoding
    def start_encoder(self):
        if self.worker and self.worker.is_alive():
            return
        bridge = self.bridge

        def progress(job, fraction, status, eta):
            bridge.encode_progress.emit(job.id, job.label, fraction, status, eta)

        def finished(job):
            bridge.queue_changed.emit()
            if job.status == DONE:
                bridge.notify.emit("Remember", job.reminder) if job.reminder else \
                    bridge.notify.emit("Encode finished", job.label)
            elif job.status == FAILED:
                bridge.notify.emit("Encode failed", f"{job.label}: {job.error[:120]}")

        def danish(job, words):
            bridge.queue_changed.emit()
            bridge.notify.emit(job.label, words)

        self.worker = EncodeWorker(self.queue, self.cfg, self.tools, on_progress=progress, on_finished=finished,
                                   on_danish=danish)
        self.worker.start()

    @staticmethod
    def _encode_bar_text(fraction: float, status: str, eta: float | None) -> str:
        """The same as on the rip bar: how far, the time left, when it is done and what it is doing."""
        if fraction >= 0.9995:              # HandBrake still puts the file together after its last picture
            return "100.0%  —  Finishing the file"
        left = ""
        if eta:
            from datetime import datetime, timedelta
            end = datetime.now() + timedelta(seconds=eta)
            left = f"  —  about {fmt_duration(eta)} left (done around {end:%H:%M})"
        m = re.search(r"pass (\d+)/(\d+)", status or "")
        step = f"Encoding, pass {m.group(1)} of {m.group(2)}" if m else "Encoding"
        return f"{fraction * 100:.1f}%{left}  {step}"

    @staticmethod
    def _step_text(step) -> str:
        """The encode bar's text while the finished file is checked or copied: always something that moves."""
        from discrip.step import QUIET_SECONDS
        if step.retry_at is not None:
            return f"{step.text}, trying again at {time.strftime('%H:%M:%S', time.localtime(step.retry_at))}"
        if step.fraction is None:
            return f"Encoded  —  now: {step.text} ({fmt_duration(step.so_far())} so far)"
        pct = f"{min(step.fraction * 100, 99.9):.1f}%"              # 100% only once it is really there
        if step.quiet() >= QUIET_SECONDS:
            return (f"{pct}  —  waiting for the library, nothing " +
                    ("heard" if step.done >= step.total else "copied") + f" for {fmt_duration(step.quiet())}")
        left = step.left()
        if left is None or step.done >= step.total:
            return f"{pct}  —  {step.text}"
        from datetime import datetime, timedelta
        end = datetime.now() + timedelta(seconds=left)
        return f"{pct}  —  about {fmt_duration(left)} left (done around {end:%H:%M})  {step.text}"

    def _tick_step(self):
        """Between two looks at the queue: only the bar and the numbers under it."""
        if self.worker and getattr(self.worker.current, "step", None):
            self._show_encode_step([], label=False)
        if self.worker and self.worker.current is None and getattr(self.worker.checking, "step", None):
            self._show_encode_step([self.worker.checking], label=False)

    def _show_encode_step(self, jobs, label=True):
        """The encode bar while HandBrake reports nothing: a new encode starts, it is paused, or the finished
        file is checked and moved. Without this the last encode's 100% stayed there."""
        current = self.worker.current if self.worker else None
        waits = self.queue.disc_first and not self.cfg.behavior.encode_while_ripping
        step = getattr(current, "step", None)
        if current is not None:
            at = self._enc_fraction
            if at[0] != current.id or at[1] is None:
                fraction = 0.0                                   # what it waits for, and for how long already
                text = (f"Getting ready  —  now: {step.text} ({fmt_duration(step.so_far())} so far)" if step
                        else "Starting the encode")
            elif at[1] >= 0.9995:
                return
            elif proc.user_paused(proc.ENCODE) or waits:                    # its "done around" is no longer true
                fraction, text = at[1], f"{at[1] * 100:.1f}%  —  " + ("paused" if proc.user_paused(proc.ENCODE)
                                                                      else "paused while the disc rips")
            else:
                return
            job = current
        else:
            self._enc_fraction = ("", None)                      # the next encode starts from nothing
            staged = [j for j in jobs if j.status == RUNNING and j.stage]
            job = next((j for j in staged if j.step), staged[0] if staged else None)      # the one being worked on
            if job is None:
                return
            self._enc_moved = None                               # HandBrake is done: it can't be stuck
            step = job.step
            fraction = (step.fraction or 0.0) if step else 0.0   # never a full bar: that looks finished
            fraction = min(fraction, 0.999)
            text = self._step_text(step) if step else "Encoded  —  now: " + {
                "checking": "Checking the finished file",
                "moving": "Moving it into your library"}.get(job.stage, "Waiting to be checked")
            self._enc_stepped = True
        self._mark_done(self.enc_bar, False)
        self.enc_bar.setRange(0, 1000)
        self.enc_bar.setValue(int(fraction * 1000))
        self.enc_bar.setFormat(text)
        if label:
            self.enc_label.setText({"": "Encoding", "moving": "Moving"}.get(job.stage, "Checking") + f" {job.label}")
        self._show_encode_poster(job)
        if hasattr(self, "enc_stats"):
            values = {"Speed": "", "Time left": "", "Started": job.started[11:]}
            if current is None and step and step.total:
                from discrip.gui.newview import fmt_speed
                left = step.left()
                values |= {"Speed": fmt_speed(step.speed()) if left is not None else "",
                           "Time left": fmt_duration(left) if left is not None else "",
                           "Size": f"{step.done / 1e9:.1f} of {step.total / 1e9:.1f} GB"}
            if current is not None and fraction == 0.0:
                values["Size"] = ""
            self.enc_stats.show_values(values)

    def on_encode_progress(self, job_id, label, fraction, status, eta):
        now = time.monotonic()
        start = self._enc_seen.setdefault(job_id, (now, fraction))
        job = self.queue.get(job_id)
        done = fraction - start[1]
        if job is not None and job.expected_duration and done > 0.02:
            self._enc_rate = (now - start[0]) / (done * job.expected_duration)
        self._enc_eta = eta
        if hasattr(self, "enc_stats"):                 # Speed · Time left · Size · Started under the encode bar
            import re as _re
            m = _re.search(r"([\d.]+) fps", status or "")
            size = ""
            if job is not None:
                from discrip.jobqueue import encoding_file
                tmp = encoding_file(job)
                try:
                    now_mb = tmp.stat().st_size / 1e6
                    size = f"{now_mb:.0f} → ~{now_mb / fraction:.0f} MB" if fraction > 0.02 else f"{now_mb:.0f} MB"
                except OSError:
                    pass
            self.enc_stats.show_values({"Speed": f"{float(m.group(1)):.0f} fps" if m else "",
                                        "Time left": fmt_duration(eta) if eta else "", "Size": size,
                                        "Started": (job.started if job is not None else "")[11:]})
        moved = self._enc_moved
        if moved is None or moved[0] != job_id or moved[1] != fraction:
            self._enc_moved = (job_id, fraction, now)
        self._mark_done(self.enc_bar, False)
        self.enc_bar.setRange(0, 1000)
        self.enc_bar.setValue(int(fraction * 1000))
        self.enc_bar.setFormat(self._encode_bar_text(fraction, status, eta))
        if job is not None:
            self._show_encode_poster(job)
        self._enc_fraction = (job_id, fraction)
        self._refresh_new()
        self.enc_label.setText(f"Encoding {label}  —  ETA {fmt_duration(eta)}" + (f"  ({status})" if status else "")
                               + self._also_checking())

    def _also_checking(self) -> str:
        """The finished file that is checked or moved while the next one already encodes."""
        job = self.worker.checking if self.worker else None
        step = getattr(job, "step", None)
        return f"  ·  {job.label}: {step.text} ({fmt_duration(step.so_far())} so far)" if step else ""

    def selected_job(self):
        rows = {i.row() for i in self.queue_table.selectedIndexes()}
        if len(rows) != 1 or rows & set(self._folded):       # a season on one line isn't one encode
            return None
        item = self.queue_table.item(rows.pop(), 0)
        return self.queue.get(item.data(Qt.UserRole)) if item else None

    def selected_jobs(self) -> list:
        """Every job selected in the Encode queue list; a season on one line counts with all its episodes."""
        out = []
        picked = {i.row() for i in self.queue_table.selectedIndexes()}
        for r in sorted(picked | {m for p in picked for m in self._folded.get(p, ())}):
            item = self.queue_table.item(r, 0)
            job = self.queue.get(item.data(Qt.UserRole)) if item else None
            if job is not None:
                out.append(job)
        return out

    def _move_jobs(self, job_ids, row):
        """Dragged in the list: that's the new encode order. A season on one line moves as a whole."""
        ids = [j.id for j in self.queue.jobs]
        for first, rows in self._folded.items():
            if first < len(ids) and ids[first] in job_ids:
                job_ids = job_ids + [ids[m] for m in rows if m < len(ids) and ids[m] not in job_ids]
            elif row == first + 1:                            # dropped under the line: after all of it
                row = rows[-1] + 1
        if self.queue.move(job_ids, row):
            self.refresh_queue()
            self.queue_table.clearSelection()
            for r in range(self.queue_table.rowCount()):
                if self.queue_table.item(r, 0).data(Qt.UserRole) in job_ids:
                    self.queue_table.selectRow(r) if len(job_ids) == 1 else None

    # ------------------------------------------------------------------ tool updates
    def check_updates(self, quiet=True):
        """quiet: the weekly check at start (says something only when there is news)."""
        from discrip import updates
        if quiet and (not self.cfg.behavior.check_updates or not updates.due(self.cfg.state_dir)):
            return
        if self.busy():
            if not quiet:
                QMessageBox.information(self, "Tool updates", "Try again when the disc is ripped.")
            return
        tools, state = self.tools, self.cfg.state_dir

        def work():
            res = updates.check(tools)
            updates.mark_checked(state, res)
            return res

        if not quiet:
            log.info("Looking for tool updates…")
        result = {}
        t = threading.Thread(target=lambda: result.update(res=work()), name="updates", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(300, poll)
                return
            res = result.get("res") or []
            text = updates.report(res)
            if res and (not quiet or any(r.newer for r in res)):
                QMessageBox.information(self, "Tool updates", text)
        QTimer.singleShot(300, poll)

    def setup_pc(self):
        """Install or update the programs (winget) and load DiscRip's presets, fitted to this PC."""
        if self.busy():
            QMessageBox.information(self, "Set up this PC", "Try again when the disc is ripped.")
            return
        if self.worker and self.worker.busy:
            QMessageBox.information(self, "Set up this PC", "Try again when the encode is finished: HandBrake "
                                    "can't be updated while it's working.")
            return
        from discrip.gui.pcsetupdialog import SetupPcDialog
        hb = list(self.tools.handbrake.argv) if self.tools.handbrake else None
        dlg = SetupPcDialog(self.cfg, hb, self)
        dlg.exec()
        if dlg.changed_settings and self.cfg.source:
            try:
                cfg, _ = load_config(self.cfg.source)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "Settings", str(exc))
                return
            self.cfg = cfg
        self.tools = detect_tools(self.cfg)
        if self.worker:
            self.worker.cfg, self.worker.tools = self.cfg, self.tools
        self._report_tools()
        if dlg.restart_wanted:
            self.restart_discrip()

    def restart_discrip(self):
        """Close and open again, but never in the middle of a rip or an encode."""
        if self.jobs_running():
            self._restart_when_free = True
            QMessageBox.information(self, "Restart DiscRip", "Something is ripping or encoding. DiscRip restarts by "
                                    "itself as soon as that is done.")
            return
        self._restart_when_free = False
        log.info("DiscRip closes and opens again.")
        self._quitting = True
        self.restart_after = True
        self.close()

    def look_for_update(self, asked: bool = False):
        """Is a newer DiscRip on GitHub? Asked in the background; the answer is offered when you close
        DiscRip ("Update and restart"). `asked`: you clicked the version, so look whatever Settings says."""
        from discrip import selfupdate
        if (not (asked or self.cfg.behavior.check_updates) or selfupdate.source_dir() is None
                or getattr(self, "_looking_for_update", False)):
            return
        self._looking_for_update = True
        result, started = {}, self._started_on

        def work():
            here = selfupdate.folder_newer(started) if asked else ""     # already in the folder on this PC?
            if here and not selfupdate.opens():
                result.update(here=here, problem="")                     # then GitHub needn't be asked
                return
            found, problem = selfupdate.look()
            if problem and problem != getattr(self, "_look_problem", ""):      # said once, not at every look
                log.info("Update check: %s", problem)
            self._look_problem = problem
            newer = self.wait_box.isChecked() and self._folder_is_newer()
            result.update(found=found, problem=problem, newer=newer)
        t = threading.Thread(target=work, name="selfupdate", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(500, poll)
                return
            self._looking_for_update = False
            clicked, self._version_click = getattr(self, "_version_click", False), False
            if result.get("here"):
                self._local_new = result["here"]
                self._show_version()
                if clicked:
                    self._version_clicked()
                return
            found = result.get("found")
            if found is not None and (self._self_update is None or self._self_update.latest != found.latest):
                log.info("%s %s", found.text(), "It is installed by itself when nothing is going on."
                         if self.cfg.behavior.auto_update else "Close DiscRip and pick Update and restart to get it.")
            self._self_update = found
            self._version_checked = not result.get("problem", "it stopped")
            self._newer_folder = bool(result.get("newer"))
            self._show_version()
            if clicked and found is not None and not self._quitting:
                self._version_clicked()                  # one click is enough: ask right away
        QTimer.singleShot(500, poll)

    VERSION_STYLE = ("QPushButton { border: none; padding: %s; text-align: left; "
                     "color: palette(placeholder-text); }")

    def _show_version(self):
        """Beside the name: which DiscRip this is, and whether GitHub has a newer one. It only says
        "newest" when GitHub was really asked."""
        from discrip import __version__
        if self._update_waits():
            text, tip = f"updates when {self._update_waits()}", "Click to change that."
            short = "update waits"
        elif self._local_new:
            text, tip = "new version ready", "DiscRip's folder on this PC is newer. DiscRip opens again by itself when " \
                                             "nothing is going on. Click to do it now."
            short = "new version"
        elif self._self_update is not None:
            text, tip = "new version ready", f"{self._self_update.text()}\n" + (
                "It is installed by itself when nothing is going on. Click to install it now."
                if self._auto_wanted() else "Click to close DiscRip and install it.")
            short = "new version"
        elif self._version_checked:
            text = short = "newest"
            tip = "This is the newest DiscRip on GitHub. Click to look again."
        else:
            text = short = ""
            tip = "Click to see whether GitHub has a newer DiscRip."
        if self.width() < self.NARROW:                   # it stands under the name there: no room for all of it
            text, tip = short, f"{text[:1].upper()}{text[1:]}.\n{tip}" if short != text else tip
        self.version_btn.setText(f"v{__version__}" + (f" · {text}" if text else ""))
        self.version_btn.setToolTip(tip)

    def _place_version(self):
        """The version is always in sight: beside the name, or under it (with fewer words) in a narrow window."""
        from PySide6.QtWidgets import QBoxLayout
        under = self.width() < self.NARROW
        want = QBoxLayout.TopToBottom if under else QBoxLayout.LeftToRight
        if self._title_lay.direction() != want:
            self._title_lay.setDirection(want)
            self._title_lay.setSpacing(0 if under else self._studio_header.spacing())
            self.version_btn.setStyleSheet(self.VERSION_STYLE % ("0px" if under else "2px 4px"))
            self._show_version()
        tight = "QToolButton#menu { padding: 4px 2px; }" if self.width() < self.STACK else ""
        for b in getattr(self, "studio_menu_buttons", []):   # the menus closer together, so nothing is squeezed
            if b.styleSheet() != tight:
                b.setStyleSheet(tight)

    def _version_clicked(self):
        from discrip import __version__, selfupdate
        if self._local_new and not self._update_waits():
            self.restart_discrip()
        elif self._update_waits() or (self._self_update is not None and self._work_left()):
            self._ask_update_when()
        elif self._self_update is not None:
            if QMessageBox.question(self, "New version", f"{self._self_update.text()}\n\nClose DiscRip, install it "
                                    "and open again?") == QMessageBox.Yes:
                self.install_new_things()
        elif selfupdate.source_dir() is None:            # the built program: GitHub's page has the new ones
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl(selfupdate.RELEASES))
        else:
            self.version_btn.setText(f"v{__version__} · looking…")
            self._version_click = True
            self.look_for_update(asked=True)

    def _work_left(self) -> bool:
        return self.jobs_running() or any(j.status in (PENDING, RUNNING) for j in self.queue.jobs)

    def _update_waits(self) -> str:
        """What the update you asked for waits for; "" when none waits."""
        return ("the rip is done" if getattr(self, "_update_after_rip", False) else
                "everything is done" if getattr(self, "_update_when_done", False) else "")

    def _ask_update_when(self):
        """The version was clicked while DiscRip works: the update can wait for the rip, or for everything."""
        waits, new = self._update_waits(), self._self_update
        box = QMessageBox(self)
        box.setWindowTitle("New version")
        box.setIcon(QMessageBox.Question)
        box.setText((f"{new.text()}\n\n" if new else "")
                    + (f"DiscRip updates and opens again when {waits}." if waits else
                       "DiscRip is still working. When should it close, install the new version and open again?"))
        rip = box.addButton("When the rip is done", QMessageBox.AcceptRole) if self.busy() else None
        if rip is not None and any(j.status in (PENDING, RUNNING) for j in self.queue.jobs):
            box.setInformativeText("When the rip is done: an encode that is running then starts over after the update.")
        everything = box.addButton("When everything is done", QMessageBox.AcceptRole)
        keep = box.addButton("Leave it like that" if waits else "Not now", QMessageBox.RejectRole)
        off = box.addButton("Don't update", QMessageBox.DestructiveRole) if waits else None
        box.setDefaultButton(everything)
        box.setEscapeButton(keep)
        box.exec()
        clicked = box.clickedButton()
        if clicked is keep:
            return
        self._update_after_rip = rip is not None and clicked is rip
        self._update_when_done = clicked is everything
        if off is not None and clicked is off:
            self._auto_declined = new.latest if new else ""
            log.info("The update no longer happens by itself.")
        else:
            log.info("DiscRip updates itself and opens again when %s.", self._update_waits())
        self._show_version()
        self._check_update_when_done()                   # the rip may have ended while the box was open

    def _folder_is_newer(self) -> bool:
        """DiscRip's folder was updated while this DiscRip is open."""
        from discrip import selfupdate
        return bool(self._started_on and selfupdate.head_commit() != self._started_on)

    def _note_commit(self):
        from discrip import selfupdate
        self._started_on = selfupdate.head_commit()

    def install_new_things(self):
        """Help → Close and install new things: get what's new on GitHub, close, update and open again."""
        from discrip import selfupdate
        title = "Close and install new things"
        if getattr(self, "_installing_new", False):
            return
        self._installing_new = True
        log.info("Looking for new things on GitHub…")
        result = {}

        def work():
            found, problem = selfupdate.look()
            # the folder may already be newer than the DiscRip that is open
            now = selfupdate.head_commit()
            result.update(found=found, problem=problem, waiting=bool(self._started_on and now != self._started_on))
        t = threading.Thread(target=work, name="selfupdate", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(200, poll)
                return
            self._installing_new = False
            if self._quitting:
                return
            found, problem = result.get("found"), result.get("problem", "it stopped unexpectedly")
            if found is None and not result.get("waiting"):
                if problem:
                    QMessageBox.warning(self, title, f"DiscRip couldn't look for new things.\n\n{problem}")
                else:
                    QMessageBox.information(self, title, "There is nothing new: you have the newest DiscRip.")
                return
            self._self_update = found
            if self.jobs_running() or any(j.status == PENDING for j in self.queue.jobs):
                self._update_when_done = True
                self._show_version()
                QMessageBox.information(self, title, "There is something new. DiscRip closes, installs it and opens "
                                        "again by itself when the rip and every encode in the queue are done.")
                return
            log.info("DiscRip closes, installs what's new and opens again.")
            self._update_on_quit = True
            self._quitting = True
            self.close()
        QTimer.singleShot(200, poll)

    def move_to_top(self, job_ids):
        self.queue.move_to_top(job_ids)
        self.refresh_queue()

    def set_shortest_first(self, on: bool):
        """Queue menu: encode the shortest first. Kept in the settings; the encode running now goes on."""
        self._keep_setting("shortest_first", on)        # the worker shares this config
        log.info("The queue encodes %s", "the shortest first" if on else "in the order it is listed")
        self.refresh_queue()

    def _preset_words(self):
        """(a preset, its name) -> what it does in plain words, with the size and time from your own encodes."""
        from discrip import handbrake
        from discrip.jobqueue import learned_rate
        jobs, sizes = list(self.queue.jobs), {}

        def tell(preset: dict, name: str) -> str:
            if name not in sizes:
                sizes[name] = handbrake.gb_an_hour(jobs, name)
            return handbrake.plain_words(preset, learned_rate(self.cfg.state_dir, name), sizes[name])
        return tell

    def set_season_on_one_line(self, on: bool):
        self._keep_setting("season_on_one_line", on)
        self._open_seasons.clear()
        self._fill_queue_table(list(self.queue.jobs))

    def _keep_setting(self, name: str, on: bool):
        """A [behavior] switch outside the Settings window: used now, and kept."""
        from discrip import settingslog
        was = getattr(self.cfg.behavior, name)
        if was != on:
            settingslog.note(self.cfg.state_dir, [("behavior", name, was, on, self.QUICK.get(name, name))])
        setattr(self.cfg.behavior, name, on)
        if self.cfg.source is not None:
            from discrip.tomledit import update_toml
            try:
                path = self.cfg.source
                path.write_text(update_toml(path.read_text(encoding="utf-8"), {"behavior": {name: on}}),
                                encoding="utf-8")
            except OSError as exc:
                log.warning("Could not save %s: %s", name, exc)

    def _update_queue_buttons(self):
        job = self.selected_job()
        ok = job is not None and job.status != RUNNING        # a season on one line: open it first
        self.rename_job_btn.setEnabled(ok)
        from discrip.jobqueue import can_undo_rename
        self.undo_rename_btn.setVisible(ok and can_undo_rename(job))
        self.remove_job_btn.setEnabled(ok)
        self.clear_failed_btn.setEnabled(any(j.status == FAILED for j in self.queue.jobs))
        self.retry_btn.setEnabled(any(j.status == FAILED for j in self.queue.jobs))
        fix = self._fix_of(job)
        self.fix_btn.setVisible(fix is not None)
        if fix is not None:
            self.fix_btn.setText(fix.label)
            self.fix_btn.setToolTip(" ".join(x for x in (fix.why, job.error) if x))

    def _fix_of(self, job):
        from discrip import fixes
        return fixes.fix_for(job.error) if job is not None and job.status == FAILED else None

    def fix_job(self):
        job = self.selected_job()
        fix = self._fix_of(job)
        if fix is None:
            return

        def again():
            self.queue.update(job, status=PENDING, error="", attempts=0)
            self.refresh_queue()
        self.do_fix(fix.do, again)

    def queue_menu(self, pos):
        job = self.selected_job()
        if job is None:
            rows = {i.row() for i in self.queue_table.selectedIndexes()}
            if len(rows) == 1 and rows & set(self._folded):
                self._season_menu(rows.pop(), pos)
            return
        menu = QMenu(self)
        from discrip.jobqueue import can_mark, can_undo_rename, find_moved
        find_moved(self.queue, job)                # its folder may have been renamed outside DiscRip
        top = menu.addAction("Move to top")
        top.setToolTip("Encode this next (all the rows you selected)")
        waiting = [j.id for j in self.selected_jobs() if j.status == PENDING] or (
            [job.id] if job.status == PENDING else [])
        top.setEnabled(bool(waiting))
        ren = menu.addAction("Rename…")
        as_extra = menu.addAction("It's an extra of this season…")
        as_extra.setToolTip("This isn't an episode but a bonus feature: give it a name, and it goes in the season's Extras "
                            "folder, where Jellyfin shows it with that season only")
        for_show = menu.addAction("It's an extra of the whole show…")
        for_show.setToolTip("The same, but Jellyfin shows it with the show itself, not with one season")
        as_cut = menu.addAction("It's another cut of an episode…")
        as_cut.setToolTip("An alternative ending or a longer version: it gets the episode's number and name, with the "
                          "version after it")
        for a in (as_extra, for_show, as_cut):
            a.setVisible(job.kind == "episode")
            a.setEnabled(can_mark(job))
        from discrip import showfilm
        in_show = menu.addAction("Where in the show…" if job.place else "It belongs in a show…")
        in_show.setToolTip("A movie you want to watch as part of a show: say after which episode, and Jellyfin plays it there. "
                           "It stays under your movies too")
        in_show.setVisible(job.kind == "movie")
        in_show.setEnabled(showfilm.can_place(job))
        no_show = menu.addAction("Take it out of the show") if job.place and showfilm.can_place(job) else None
        undo = menu.addAction("Undo rename") if can_undo_rename(job) else None
        from discrip import epcheck
        unswap = menu.addAction("Undo name swap") if epcheck.can_undo_swap(self.queue, job) else None
        if unswap is not None:
            unswap.setToolTip("Give these episodes back the names they had before DiscRip's episode check changed them")
        rem = menu.addAction("Remove from list")
        retry = menu.addAction(self._fix_of(job).label) if job.status == FAILED else None
        play = menu.addAction("Play")
        play.setEnabled(job.status == DONE and Path(job.dst).is_file())
        folder = menu.addAction("Open folder")
        subs = menu.addAction("Check subtitles…")
        subs.setEnabled(job.status != RUNNING and (Path(job.src).is_file() or Path(job.dst).is_file()))
        trans = menu.addAction("Translate subtitles…")
        trans.setEnabled(job.status == DONE and Path(job.dst).is_file())
        danish = self._danish_action(menu, self.selected_jobs() or [job])
        xxx_act = menu.addAction("Add XXX warning")
        xxx_act.setEnabled(job.kind == "movie" and not job.xxx and job.status != FAILED)
        epi = menu.addAction("Check episodes…")
        epi.setToolTip("Read the subtitles and hold them up against TMDB's episode summaries")
        epi.setEnabled(job.kind == "episode" and job.status == DONE and Path(job.dst).is_file())
        forget = menu.addAction("Forget this disc…")
        forget.setToolTip("DiscRip forgets what it ripped from this file's disc and how: the next time the disc "
                          "goes in, it is planned afresh (your files stay)")
        forget.setEnabled(bool(job.disc_key))
        for a in (ren, rem):
            a.setEnabled(job.status != RUNNING)
        chosen = menu.exec(self.queue_table.viewport().mapToGlobal(pos))
        if chosen is ren:
            self.rename_job(job)
        elif chosen in (as_extra, for_show, as_cut):
            self.mark_job(job, cut=chosen is as_cut, whole_show=chosen is for_show)
        elif chosen is in_show:
            self.put_in_show(job)
        elif no_show is not None and chosen is no_show:
            self._show_changed(showfilm.take_out(self.cfg, self.queue, job) if Path(job.dst).is_file() or job.status != DONE else
                               ValueError("The movie itself isn't there, so the one in the show is left alone."))
        elif chosen is top:
            self.move_to_top(waiting)
        elif undo is not None and chosen is undo:
            self.undo_rename(job)
        elif unswap is not None and chosen is unswap:
            self.undo_name_swap(job)
        elif chosen is rem:
            self.remove_job(job)
        elif chosen is subs:
            self.check_subtitles(job)
        elif chosen is trans:
            self.translate_subtitles(Path(job.dst))
        elif chosen is danish:
            self.ask_danish(self.selected_jobs() or [job], off=job.danish == "due")
        elif chosen is xxx_act:
            self.add_xxx([job])
        elif chosen is epi:
            self.check_episodes([j for j in self.selected_jobs() if j.kind == "episode" and j.status == DONE]
                                or [job])
        elif chosen is forget:
            self.forget_disc(job)
        elif chosen is play:
            self.play_file(Path(job.dst))
        elif chosen is folder:
            self.open_folder(job)
        elif retry is not None and chosen is retry:
            self.queue.update(job, status=PENDING, error="")
            self.refresh_queue()

    def _season_menu(self, row: int, pos):
        """Right-click on a season that is on one line."""
        jobs = self.selected_jobs()
        waiting = [j.id for j in jobs if j.status == PENDING]
        menu = QMenu(self)
        show = menu.addAction("Show the episodes")
        top = menu.addAction("Move to top")
        top.setEnabled(bool(waiting))
        danish = self._danish_action(menu, jobs)
        failed = [j for j in jobs if j.status == FAILED]
        retry = menu.addAction(f"Retry the {len(failed)} that failed") if failed else None
        chosen = menu.exec(self.queue_table.viewport().mapToGlobal(pos))
        if chosen is show:
            self._season_clicked(row, 1)
        elif chosen is danish:
            self.ask_danish(jobs, off=jobs[0].danish == "due")
        elif chosen is top:
            self.move_to_top(waiting)
        elif retry is not None and chosen is retry:
            for j in failed:
                self.queue.update(j, status=PENDING, error="")
            self.refresh_queue()

    def _season_clicked(self, row: int, col: int):
        """A click on a season's line opens it; a click on the ▾ name of its first episode closes it."""
        key = self._season_rows.get(row)
        if key is None or (row not in self._folded and col != 1):
            return
        if row in self._folded:
            self._open_seasons.add(key)
            self._season_opened = time.monotonic()
        elif time.monotonic() - self._season_opened < 0.6:
            return                                            # the second half of a double click
        else:
            self._open_seasons.discard(key)
        self.queue_table.clearSelection()
        self._fill_queue_table(list(self.queue.jobs))

    # ------------------------------------------------------------------ progress view
    def _on_disc_ripped(self, result):
        name = (self._disc or {}).get("name") or result.label or "Disc"
        note = getattr(result, "note", "") or (self._disc or {}).get("note", "")
        xxx_wanted, danish = (self._disc or {}).get("xxx"), (self._disc or {}).get("danish")
        self._disc = {"label": name + (f" ({note})" if note else ""), "name": name, "note": note,
                      "stage": "encode", "jobs": [j.id for j in result.jobs], "xxx": xxx_wanted, "danish": danish,
                      "film": any(j.kind == "movie" for j in result.jobs)}
        if danish:                                     # Find Danish subtitles pressed while the disc ripped
            self.ask_danish([j for j in result.jobs if not j.danish])
        if xxx_wanted:                                 # Add XXX warning pressed while the disc ripped
            for j in result.jobs:
                if j.kind == "movie" and not j.xxx:
                    self.queue.update(j, xxx="wanted")
        self._show_timeline()
        self._missing_at_last_disc(result)
        done = getattr(result, "season_done", "")
        if done:                                       # the pipeline ended the session: back to Detect
            self.mode_group.button(0).setChecked(True)
            self.refresh_session()
            self.notify("Season complete", f"{done}: every episode is in. The series session is ended.")

    def _on_details(self, details: dict):
        """The disc's format, how it was found and its language: the boxes on the studio Disc card."""
        if (details or {}).get("format"):           # sent right after the scan: a new disc
            self._disc_details = {}
        self._disc_details.update({k: v for k, v in (details or {}).items() if v})
        self._show_disc_boxes()
        if (details or {}).get("season"):
            self._info_season(details["season"], details.get("episode_plans"))
        if (details or {}).get("skipped"):
            self.notify("You skipped something earlier", details["skipped"])
        self._show_preset()                        # the DVD preset for a DVD, the main one for a Blu-ray

    def _show_disc_boxes(self):
        """Studio Disc card: Found by · On the disc · Original language · Format, and what it becomes."""
        from html import escape
        d = self._disc or {}
        info = dict(getattr(self, "_disc_details", {}))
        plans = [p for p in self._disc_plans if getattr(p, "include", False)]
        eps = [p for p in plans if getattr(p, "kind", "") == "episode" and getattr(p, "episode", None)]
        extras = [p for p in plans if getattr(p, "kind", "") == "extra"]
        if eps:
            first = min(p.episode for p in eps)
            last = max(getattr(p, "episode_last", None) or p.episode for p in eps)
            info["episodes"] = (f"E{first} – E{last}" if last != first else f"E{first}") +                 (f" + {len(extras)} extra{'s' if len(extras) != 1 else ''}" if extras else "")
        elif plans:
            films = [p for p in plans if getattr(p, "kind", "") == "film"]
            info["episodes"] = f"{len(plans)} title{'s' if len(plans) != 1 else ''}" +                 (f" ({len(films)} film{'s' if len(films) != 1 else ''})" if films else "")
        for key, (box, value) in self.disc_boxes.items():
            value.setText(info.get(key, ""))
            box.setVisible(bool(info.get(key)))
        name = d.get("name") or ""
        kind = d.get("kind") or ""
        sure, why = info.get("sure", ""), info.get("sure_why", "")
        self.disc_sure.setText(f"<b>{escape(sure)}</b>: {escape(why)}" if sure and why else escape(sure))
        self.disc_sure.setToolTip("How sure DiscRip is of the name. Not right? "
                                  f"{'Wrong film?' if kind == 'movie' else 'Wrong show?'} picks another.")
        self.disc_sure.setVisible(bool(sure and name))
        skipped = info.get("skipped", "") if kind == "tv" else ""
        self.disc_skipped.setText(f"Skipped for now, still to rip: <b>{escape(skipped)}</b>" if skipped else "")
        self.disc_skipped.setVisible(bool(skipped))
        self.studio_wrong_btn.setVisible(kind in ("tv", "movie") and bool(name))
        self.studio_wrong_btn.setText("Wrong film?" if kind == "movie" else "Wrong show?")
        self.studio_xxx_btn.setVisible((kind == "movie" or bool(d.get("film"))) and bool(name))
        self.studio_xxx_btn.setEnabled(not d.get("xxx"))
        self.studio_xxx_btn.setText("XXX warning: added" if d.get("xxx") else "Add XXX warning")
        self.studio_danish_btn.setVisible(kind in ("tv", "movie") and bool(name) or bool(d.get("film")))
        self.studio_danish_btn.setText("Danish subtitles: after the encode" if d.get("danish") else "Find Danish subtitles")
        becomes = ""
        if name and kind == "tv":
            s = self._store().active()
            year = f" ({s.year})" if s and s.year else ""
            season = f" · Season {s.season}" if s else ""
            span = f" · {info['episodes'].split(' +')[0].replace(' – ', '–')}" if eps else ""
            becomes = (f"Becomes: <b>{escape(name + year + season + span)}</b> in "
                       f"{escape(str(self.cfg.paths.series_dir))}")
        elif name and kind == "movie":
            year = f" ({d['year']})" if d.get("year") else ""
            becomes = f"Becomes: <b>{escape(name + year)}</b> in {escape(str(self.cfg.paths.output_dir))}"
        self.disc_becomes.setText(becomes)
        self.disc_becomes.setVisible(bool(becomes))

    def _on_identified(self, name, year, kind, note=""):
        """The disc is known: show its name (and box-set place) in the timeline, and its poster."""
        if self._disc is None:
            self._disc = {"stage": "scan", "jobs": []}
        self._disc.update(name=name, note=note, label=name + (f" ({note})" if note else ""), identified=True,
                          kind=kind, year=year)
        if getattr(self, "_pending_show_text", "").startswith(f"Becomes {name} ("):
            self._pending_show_text = ""                 # the rip took the pick
        if hasattr(self, "wrong_btn"):
            self.wrong_btn.setVisible(kind in ("tv", "movie"))
            self.rip_poster.setCursor(Qt.PointingHandCursor if kind in ("tv", "movie") else Qt.ArrowCursor)
        self._show_timeline()
        self._load_poster(name, year, kind, self.rip_poster)
        if kind == "movie":
            self._info_film(name, year)

    def _show_encode_poster(self, job):
        """The poster of the title being encoded, worked out from its name ("Alien (1979)", "Show S01E03 …")."""
        key = poster_key(job)
        if key is None or key == self._enc_poster_for:
            return
        self._enc_poster_for = key
        self._load_poster(*key, self.enc_poster)

    def _watch_speed(self, bps):
        """The drive reads far slower than it did on this title: said once, the rip goes on."""
        from discrip.gui.newview import SlowWatch
        if getattr(self, "_slow_watch", None) is None:
            self._slow_watch = SlowWatch()
        now = self._ripped_bytes()
        part = self._slow_watch.feed(now[0] if now else None, bps)
        if part is None:
            return
        name = (self._disc or {}).get("name") or "This disc"
        text = (f"{name}: the drive reads at {max(1, round(part * 100))} % of the speed it had a few minutes ago. "
                "The disc may be dirty or scratched. The rip goes on.")
        log.warning("%s", text)
        self.notify("The drive got slow", text)

    def _note_reread(self, rereading: bool):
        """A minute on one hard-to-read spot: the rip bar turns red, with Skip this title / Stop ripping."""
        now = time.monotonic()
        if not rereading:
            self._reread_since = None
            trouble = ""
        else:
            if self._reread_since is None:
                self._reread_since = now
            stuck = now - self._reread_since
            trouble = (f"The drive has been re-reading a bad spot for {fmt_duration(stuck)}: skip this title "
                       "and go on with the next one, or stop ripping" if stuck >= REREAD_RED_SECONDS else "")
        if trouble != self._rip_trouble:
            self._rip_trouble = trouble
            self._paint_bars()

    def skip_title(self):
        """Skip this title: MakeMKV is stopped, the title left out, and the rip goes on with the next one."""
        if self.rip_thread is None:
            return
        log.warning("Skip this title: stopping MakeMKV on this title; the rip goes on with the next one")
        self._skip_title.press()
        proc.terminate_matching("makemkvcon")
        proc.terminate_matching("mkvmerge")             # cutting a title into episodes
        self._reread_since, self._rip_trouble = None, ""
        self._paint_bars()

    def stop_ripping(self):
        """Stop ripping (the red bar's other choice): the same as Cancel; encodes go on."""
        self._reread_since, self._rip_trouble = None, ""
        self.cancel()
        self._paint_bars()

    def _mark_done(self, bar, done: bool):
        """A finished progress bar turns green."""
        self._bar_done[bar] = done
        self._paint_bars()

    def _paint_bars(self):
        """Both bars red while something may have gone wrong; otherwise a finished bar is green."""
        why = "\n".join(r for r in (self._rip_suspect, self._enc_suspect, self._stuck) if r)
        if hasattr(self, "trouble_row"):          # rip bar red while ripping: skip for now, or stop
            ripping = self.rip_thread is not None
            self.trouble_row.setVisible(ripping and bool(self._rip_trouble or "Ripping looks stuck" in self._stuck))
        for bar in (self.rip_bar, self.enc_bar):
            from discrip.gui.newview import RUN_BAR_STYLE
            if bar is self.rip_bar and self._rip_trouble:   # the drive on a bad spot: only the rip bar
                if bar.styleSheet() != SUSPECT_BAR_STYLE:
                    bar.setStyleSheet(SUSPECT_BAR_STYLE)
                bar.setToolTip("\n".join(r for r in (self._rip_trouble, why) if r))
                continue
            running = RUN_BAR_STYLE                             # working = blue, done = green
            style = SUSPECT_BAR_STYLE if why else (DONE_BAR_STYLE if self._bar_done.get(bar) else running)
            if bar.styleSheet() != style:
                bar.setStyleSheet(style)
            bar.setToolTip(why)

    def _stuck_why(self) -> str:
        """Ripping or encoding that has not moved for a long time."""
        now, why = time.monotonic(), []
        reading = (getattr(self, "_disc", None) or {}).get("stage") in ("scan", "rip")
        if self.rip_thread is not None and reading and self._rip_moved \
                and not proc.user_paused(proc.RIP) and now - self._rip_moved[1] > RIP_STUCK_SECONDS:
            why.append(f"Ripping looks stuck: no progress for {fmt_duration(now - self._rip_moved[1])}")
        if self._enc_moved and not proc.user_paused(proc.ENCODE) and now - self._enc_moved[2] > ENC_STUCK_SECONDS:
            why.append(f"Encoding looks stuck: no progress for {fmt_duration(now - self._enc_moved[2])}")
        from discrip.step import STUCK_SECONDS
        step = getattr(self.worker.checking, "step", None) if self.worker else None
        if step and step.quiet() > STUCK_SECONDS:
            why.append(f"Copying into your library looks stuck: nothing copied for {fmt_duration(step.quiet())}. "
                       "Is the library drive on and connected?")
        return "\n".join(why)

    def _check_suspect_jobs(self, jobs):
        """A failed or flagged encode of the current disc (any failed one when there is no disc yet)."""
        ids = set((self._disc or {}).get("jobs") or [])
        if ids:
            from discrip.epcheck import _without_flag           # a question about a name isn't an error
            bad = [j for j in jobs if j.id in ids and (
                j.status == FAILED or (_without_flag(j.flag) if j.ask_with else j.flag))]
        else:
            bad = [j for j in jobs if j.status == FAILED]
        bad = [j for j in bad if not getattr(j, "cancelled", False)]               # your own doing: nothing went wrong
        self._enc_suspect = "; ".join(f"{j.label}: {'encode failed' if j.status == FAILED else j.flag}"
                                      for j in bad[:3])
        self._paint_bars()

    def _poster_plot(self, target, name, year, kind):
        """Hover a poster: the name, the year and what it is about (TMDB, looked up in the background)."""
        from html import escape
        plots = self.__dict__.setdefault("_plots", {})           # (kind, name, year) -> (year, plot)
        key = (kind, name, year)
        target.setProperty("shows", "|".join(map(str, key)))

        def show():
            if target.property("shows") != "|".join(map(str, key)):
                return                                           # another poster by now
            made, plot = plots.get(key) or (year, "")
            tip = f"<b>{escape(name or '')}</b>{f' ({made})' if made else ''}"
            tip += f"<br>{escape(plot)}" if plot else ""
            if target is self.rip_poster and kind in ("tv", "movie"):
                tip += f"<br><i>Wrong {'film' if kind == 'movie' else 'show'}? Click to pick the right one</i>"
            target.setToolTip(f"<qt>{tip}</qt>" if name else "")
        show()
        api = self.cfg.tmdb.api_key
        if key in plots or not api or not name or kind not in ("tv", "movie"):
            return
        plots[key] = None                                        # being looked up
        box = {}

        def work():
            try:
                r = series.tmdb_search(api, kind, name, year) or {}
                made = (r.get("first_air_date" if kind == "tv" else "release_date") or "")[:4]
                box["r"] = (int(made) if made.isdigit() else year, r.get("overview") or "")
            except Exception:  # noqa: BLE001 - only a tooltip
                log.debug("poster plot", exc_info=True)
        t = threading.Thread(target=work, name="poster-plot", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(200, poll)
            elif box.get("r"):
                plots[key] = box["r"]
                show()
            else:
                plots.pop(key, None)                             # tried again the next time
        QTimer.singleShot(200, poll)

    def _load_poster(self, name, year, kind, target=None):
        target = target if target is not None else self.rip_poster
        self._poster_plot(target, name, year, kind)
        from discrip import series
        from discrip.naming import safe_name
        key = self.cfg.tmdb.api_key
        cache = self.cfg.cache_dir / "posters" / f"{safe_name(f'{kind} {name} {year or ''}')}.jpg"
        if not series.poster_fresh(cache) and not year:   # e.g. a show's episode: the poster saved when the disc was named
            cache = next(iter(sorted(p for p in cache.parent.glob(f"{safe_name(f'{kind} {name}')} *.jpg")
                                     if series.poster_fresh(p))), cache)
        if series.poster_fresh(cache):
            self._show_poster(cache.read_bytes(), target)
            return
        if not key:
            target.clear()
            return

        def work():
            data = series.tmdb_poster(key, kind, name, year)
            if data:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_bytes(data)
            return data

        result = {}
        t = threading.Thread(target=lambda: result.update(data=work()), name="poster", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(200, poll)
                return
            self._show_poster(result.get("data") or b"", target)
        QTimer.singleShot(200, poll)

    def _show_server_link(self):
        """The button to your server, at the top of the left side; only there when Settings has an address."""
        from discrip.gui.serverlink import server_text
        link = self.cfg.behavior.server_link
        self.server_btn.setText(server_text(link).replace("&", "&&"))
        self.server_btn.setToolTip(f"Open {link}\n(change it in Settings → Behaviour)")
        self.server_box.setVisible(bool(link))

    def open_server(self):
        from PySide6.QtGui import QDesktopServices
        from discrip.gui.serverlink import server_url
        url = server_url(self.cfg.behavior.server_link)
        if url is None or not QDesktopServices.openUrl(url):
            QMessageBox.warning(self, "My server", f"This link can't be opened: {self.cfg.behavior.server_link}\n\n"
                                "Change it in Settings → Behaviour, for example to http://192.168.1.10:8096")

    def set_poster_size(self, width: int):
        """The two posters `width` px wide (Settings → Poster size), 1.5 times as tall;
        the boxes around them grow or shrink with them, and the posters shown are redrawn."""
        if not hasattr(self, "_poster_boxes"):
            return
        from discrip.config import POSTER_MAX, POSTER_MIN
        width = min(max(int(width), POSTER_MIN), POSTER_MAX)
        for lab in (self.rip_poster, self.enc_poster):
            lab.setFixedSize(width, width * 3 // 2)     # room for the whole poster: nothing is drawn over it
            pix = getattr(self, "_poster_pix", {}).get(id(lab))
            if pix is not None:
                lab.setPixmap(pix.scaledToWidth(width, Qt.SmoothTransformation))
        for box in self._poster_boxes:                  # wrapped text never squeezes the poster
            box.setMinimumHeight(0)
            from PySide6.QtWidgets import QLayout
            for lay in [box.layout(), *box.layout().findChildren(QLayout)]:   # Qt keeps the old sizes otherwise
                lay.invalidate()
            box.setMinimumHeight(box.minimumSizeHint().height() + 12)
        self._prog_box.setMinimumHeight(0)
        for lay in [self._prog_box.layout(), *self._prog_box.layout().findChildren(QLayout)]:
            lay.invalidate()
        self._prog_box.setMinimumHeight(self._prog_box.minimumSizeHint().height())

    def _show_poster(self, data: bytes, target=None):
        target = target if target is not None else self.rip_poster
        pix = QPixmap()
        if not hasattr(self, "_poster_pix"):
            self._poster_pix = {}
        if data and pix.loadFromData(data):
            self._poster_pix[id(target)] = pix          # kept full size, for a new poster size
            target.setPixmap(pix.scaledToWidth(target.width(), Qt.SmoothTransformation))
        else:
            self._poster_pix.pop(id(target), None)
            target.clear()
            pix = None
        if target is self.rip_poster:
            self._tint(pix)

    def _prune_posters(self):
        try:
            gone = series.prune_posters(self.cfg.cache_dir)
        except OSError:
            return
        if gone:
            log.info("Threw away %d saved poster(s) older than a day; they are fetched again when needed", gone)

    def changeEvent(self, event):
        """Light/dark switched (in Settings or by Windows): the poster tint starts from the new colours."""
        from PySide6.QtCore import QEvent
        super().changeEvent(event)
        if event.type() == QEvent.ApplicationPaletteChange and not getattr(self, "_retinting", False):
            self._retint()

    def _retint(self):
        if not hasattr(self, "rip_box") or self._plain_palette is None:
            return
        from PySide6.QtWidgets import QApplication
        self._retinting = True
        try:
            self._plain_palette = None
            self.setPalette(QApplication.palette())
            self.rip_box.setPalette(QApplication.palette())
            self._tint(getattr(self, "_tint_pix", None))
        finally:
            self._retinting = False

    def _tint(self, pix):
        """The window takes on a little of the rip poster's colour. Bars and steps
        keep their own colours: green done, blue working, red wrong."""
        if not hasattr(self, "rip_box"):
            return
        from discrip.gui import newview
        if self._plain_palette is None:
            self._plain_palette = QPalette(self.palette())
        colour = newview.poster_colour(pix) if pix is not None else None
        self._poster_colour, self._tint_pix = colour, pix
        self.setPalette(newview.tinted(self._plain_palette, colour, 0.10))
        self.rip_box.setPalette(newview.tinted(self._plain_palette, colour, 0.22))

    def _show_timeline(self, jobs=None):
        """One line for the current/last disc: scan › rip › encode n/m › done."""
        self._update_disc_spin()
        d = self._disc
        if d is None:
            return
        if d.get("ready"):
            self.timeline_label.setText(f"<b>{d['label']}</b>: scanned. Press <b>Rip disc</b> to rip it.")
            self._refresh_new(jobs)
            return
        order = ["scan", "rip", "encode", "done"]
        stage = d["stage"]
        if stage in ("failed", "stopped"):
            self.timeline_label.setText(f"<b>{d['label']}</b> — rip {stage}")
            self._refresh_new(jobs)
            return
        mine = [j for j in (jobs or self.queue.jobs) if j.id in d["jobs"]]
        finished = sum(j.status in (DONE, FAILED) for j in mine)
        if stage == "encode" and mine and finished == len(mine):
            stage = d["stage"] = "done"
        now = order.index(stage)
        parts = []
        for i, step in enumerate(order):
            text = {"scan": "scan", "rip": "rip",
                    "encode": f"encode {finished}/{len(mine)}" if mine else "encode", "done": "done"}[step]
            mark = "✓" if i < now or stage == "done" else ("●" if i == now else "○")
            parts.append(f"<b>{mark} {text}</b>" if i == now else f"{mark} {text}")
        self.timeline_label.setText(f"<b>{d['label']}</b>:  " + "  ›  ".join(parts))
        self._refresh_new(jobs)

    def _show_total(self, jobs):
        """Encodes left, time left and the clock time it should all be done."""
        from datetime import datetime, timedelta
        waiting = [j for j in jobs if j.status == PENDING]
        running = [j for j in jobs if j.status == RUNNING]
        self._all_left = None
        if not waiting and not running:
            self.total_label.setText("")
            return
        left = len(waiting) + len(running)
        text = f"Queue: {left} encode(s) left"
        from discrip.jobqueue import learned_rate
        learned = {j.preset_name: learned_rate(self.cfg.state_dir, j.preset_name) for j in waiting + running}

        def rate(j):                       # this encode's speed now, else what this preset usually does here
            return self._enc_rate if self._enc_rate and j.preset_name == getattr(running[0] if running else None,
                                                                              "preset_name", None)                 else learned.get(j.preset_name) or self._enc_rate
        seconds = None
        if running and self._enc_eta:
            seconds = self._enc_eta
        elif running and rate(running[0]):
            seconds = (1 - (running[0].progress or 0)) * (running[0].expected_duration or 0) * rate(running[0])
        if all(rate(j) for j in waiting) and (seconds is not None or not running):
            seconds = (seconds or 0) + sum((j.expected_duration or 0) * rate(j) for j in waiting)
        else:
            seconds = None
        if seconds:
            if seconds > 0:
                self._all_left = seconds
                end = datetime.now() + timedelta(seconds=seconds)
                text += f", about {fmt_duration(seconds)} — done around {end:%H:%M}"
        if self.queue.disc_first and not self.cfg.behavior.encode_while_ripping:
            text += " (encoding waits while the disc rips)"
        self.total_label.setText(text)

    # ------------------------------------------------------------------ play / open / drop
    def play_file(self, path: Path):
        """In VLC when it's installed, else the Windows default player."""
        from discrip import vlcplay
        vlc = vlcplay.find_vlc()
        if vlc:
            vlcplay.play_file(vlc, path, None)
        else:
            import os
            os.startfile(str(path))          # type: ignore[attr-defined]

    def open_folder(self, job):
        import os
        for p in (Path(job.dst), Path(job.dst).parent, Path(job.src).parent):
            if p.is_file():
                import subprocess
                subprocess.Popen(["explorer", "/select,", str(p)])
                return
            if p.is_dir():
                os.startfile(str(p))         # type: ignore[attr-defined]
                return

    def _play_row(self, row: int):
        if row in self._folded or time.monotonic() - self._season_opened < 0.6:
            return                                            # a double click on a season only opens it
        item = self.queue_table.item(row, 0)
        job = self.queue.get(item.data(Qt.UserRole)) if item else None
        from discrip.jobqueue import find_moved
        if job is not None and job.status == DONE and find_moved(self.queue, job):
            self.play_file(Path(job.dst))

    @staticmethod
    def _dropped(event):
        """(kind, path) for a dropped ISO, disc folder (BDMV/VIDEO_TS) or .mkv; else None."""
        from discrip.addfiles import VIDEO_EXTS
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        paths = [Path(u.toLocalFile()) for u in urls if u.isLocalFile()]
        if not paths:
            return None
        if len(paths) > 1:
            return ("videos", paths) if any(p.is_dir() or p.suffix.lower() in VIDEO_EXTS for p in paths) else None
        p = paths[0]
        if p.is_file() and p.suffix.lower() == ".iso":
            return "iso", p
        if p.is_dir() and any((p / n).is_dir() for n in ("BDMV", "VIDEO_TS", "bdmv", "video_ts")):
            return "folder", p
        if p.is_dir() or p.suffix.lower() in VIDEO_EXTS:
            return "videos", [p]
        return None

    def dragEnterEvent(self, event):
        if self._dropped(event):
            event.acceptProposedAction()

    def dropEvent(self, event):
        found = self._dropped(event)
        if not found:
            return
        kind, path = found
        event.acceptProposedAction()
        if kind == "iso":
            self.start_rip(f"iso:{path}")
        elif kind == "folder":
            self.start_rip(f"file:{path}")
        else:
            self.add_to_queue(path)

    def add_files_clicked(self):
        from discrip.addfiles import VIDEO_EXTS
        pattern = " ".join(f"*{e}" for e in sorted(VIDEO_EXTS))
        files, _ = QFileDialog.getOpenFileNames(self, "Add files to encode", str(self.cfg.paths.rip_dir),
                                                f"Video files ({pattern});;All files (*)")
        if files:
            self.add_to_queue([Path(f) for f in files])

    def add_folder_clicked(self):
        folder = QFileDialog.getExistingDirectory(self, "Add a folder to encode (with its subfolders)",
                                                  str(self.cfg.paths.rip_dir))
        if folder:
            self.add_to_queue([Path(folder)])

    def add_to_queue(self, paths):
        """Video files (or folders of them) you already have: check the names, then queue them."""
        from discrip import addfiles, verify
        files = addfiles.find_videos(paths)
        if not files:
            QMessageBox.information(self, "Add files", "No video files found there.")
            return 0
        dlg = AddFilesDialog([addfiles.guess(f) for f in files], self)
        if dlg.exec() != QDialog.Accepted:
            return 0
        added = 0
        from functools import lru_cache
        ids = lru_cache(None)(lambda show, season: addfiles._show_ids(self.cfg, show, season))   # asked once a show
        for entry in dlg.values():
            probe = verify.probe(entry.path, self.tools.mkvmerge, self.tools.ffprobe)
            try:
                job = addfiles.make_job(self.cfg, entry, dlg.delete_box.isChecked(),
                                        probe.duration if probe else None, lambda _cfg, *show: ids(*show),
                                        mkvmerge=self.tools.mkvmerge)
            except ValueError as exc:
                log.warning("Not added: %s", exc)
                continue
            self.queue.add(job)
            added += 1
        log.info("Added %d file(s) to the encode queue.", added)
        self.tabs.setCurrentIndex(self.tabs.indexOf(self.queue_table.parentWidget()))
        self.refresh_queue()
        return added

    # ------------------------------------------------------------------ rip later
    def rip_later_clicked(self):
        if self.rip_at is not None:                   # the same button cancels the plan
            self.schedule_rip(None)
            return
        dlg = RipLaterDialog(self)
        if dlg.exec() == QDialog.Accepted:
            self.schedule_rip(dlg.target())

    def schedule_rip(self, when):
        """Plan a rip for `when`; None cancels the plan."""
        had, self.rip_at = self.rip_at, when
        self.rip_later_btn.setText("Rip later…" if when is None else "Cancel delayed start")
        if when is None:
            self.rip_later_label.setText("")
            if had is not None:
                log.info("Delayed rip cancelled.")
            return
        log.info("The rip starts at %s.", when.strftime("%H:%M"))
        self._tick_rip_later()

    def _tick_rip_later(self, now=None):
        from datetime import datetime
        from discrip.delay import left_text
        if self.rip_at is None:
            return
        now = now or datetime.now()
        if now < self.rip_at:
            self.rip_later_label.setText(f"The rip starts at <b>{self.rip_at:%H:%M}</b> "
                                         f"(in {left_text(self.rip_at, now)})")
            return
        if self.busy():
            self.rip_later_label.setText("The rip starts as soon as the current rip is done")
            return
        if self.no_drive:
            self.rip_later_label.setText("The rip starts as soon as there is a disc drive")
            return
        self.rip_at = None
        self.schedule_rip(None)
        self.start_rip()

    # ------------------------------------------------------------------ shut down when done
    def _check_shutdown(self, jobs):
        """With the box ticked: once work has run (a rip, or encodes waiting/running) and nothing is
        left, schedule the shutdown (once) and offer to cancel it."""
        working = bool(self._working_on()) or any(j.status in (PENDING, RUNNING) and not j.away for j in jobs)
        if working and time.monotonic() < self._shutdown_until:      # new work during the countdown: not yet
            self._shutdown_until = 0.0
            if power.cancel_shutdown():
                self._shutdown_notice.close()
                self.shutdown_box.setChecked(True)
                log.info("DiscRip has work again: the PC shuts down when that is done.")
        if not self.shutdown_box.isChecked():
            self._work_seen, self._shutdown_tries, self._shutdown_again = False, 0, 0.0
            return
        if working:
            self._work_seen = True
            return
        if not self._work_seen or time.monotonic() < self._shutdown_again:
            return                              # ticked with nothing to wait for: wait for work
        if not power.schedule_shutdown():
            self._shutdown_tries += 1           # e.g. Windows still shows that DiscRip stopped the last one
            self._shutdown_again = time.monotonic() + 60
            if self._shutdown_tries >= 10:
                self._work_seen = False
                self.shutdown_box.setChecked(False)
        else:
            self._work_seen, self._shutdown_tries = False, 0
            self._shutdown_until = time.monotonic() + power.DELAY
            self.shutdown_box.setChecked(False)
            box = QMessageBox(self)
            box.setWindowTitle("DiscRip")
            box.setIcon(QMessageBox.Warning)
            box.setText(f"Everything is done. The PC shuts down in {power.DELAY} seconds.")
            cancel = box.addButton("Cancel shutdown", QMessageBox.RejectRole)
            box.addButton("Shut down", QMessageBox.AcceptRole)

            def clicked(b):
                if b is cancel:
                    self._shutdown_until = 0.0
                    power.cancel_shutdown()
            box.buttonClicked.connect(clicked)
            box.setModal(False)
            box.show()
            self._shutdown_notice = box

    # ------------------------------------------------------------------ check subtitles
    def check_subtitles(self, job=None, path=None):
        """Open the subtitle check for a queue entry (its waiting rip, or its finished file) or for a
        file picked by hand. Reading the tracks runs in the background."""
        from PySide6.QtWidgets import QFileDialog
        from discrip.jobqueue import HELD
        if path is not None:
            path, mode = Path(path), "file"
        elif job is not None and job.status in (PENDING, HELD) and Path(job.src).is_file():
            path, mode = Path(job.src), "queue"
        elif job is not None and Path(job.dst).is_file():
            path, mode = Path(job.dst), "file"
        else:
            start = str(self.cfg.paths.series_dir or self.cfg.paths.output_dir)
            name, _ = QFileDialog.getOpenFileName(self, "Check subtitles in…", start, "Matroska video (*.mkv)")
            if not name:
                return
            path, mode = Path(name), "file"
        tools, read = self.tools, self.cfg.languages.check_subtitle_text
        self._background(f"Reading the subtitles of {path.name}…", lambda: self._read_subtitles(tools, path, read),
                         lambda result: self._show_subtitles(path, mode, job, result))

    # ------------------------------------------------------------------ translate subtitles
    def translate_subtitles(self, path=None):
        """English <-> Danish subtitles for a finished file, only when you click: pick the track, the
        translation is added as a new track ("Danish (computer translated)")."""
        from PySide6.QtWidgets import QFileDialog
        from discrip import subtranslate
        if path is None:
            start = str(self.cfg.paths.series_dir or self.cfg.paths.output_dir)
            name, _ = QFileDialog.getOpenFileName(self, "Translate the subtitles of…", start, "Matroska video (*.mkv)")
            if not name:
                return
            path = Path(name)
        try:
            found = subtranslate.translatable(self.tools.mkvmerge, path)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            QMessageBox.warning(self, "Translate subtitles", str(exc))
            return
        if not found:
            QMessageBox.information(self, "Translate subtitles",
                                    f"{path.name} has no English or Danish subtitle track to translate.")
            return
        from discrip.vobsub import find_tesseract
        can_read = find_tesseract() is not None or getattr(self.tools, "subtitleedit", None) is not None
        dlg = TranslateDialog(path, found, self.cfg.translate.engine, can_read, self)
        if dlg.exec() != QDialog.Accepted:
            return
        number = dlg.track_number()
        status = {"text": ""}
        cfg, tools = self.cfg, self.tools

        def work():
            return subtranslate.translate_file(cfg, tools, path, number,
                                               progress=lambda f, text: status.update(text=f"{text} ({f:.0%})"))

        def done(result):
            if isinstance(result, Exception):
                QMessageBox.warning(self, "Translate subtitles", f"Not translated: {result}")
                return
            _, lines = result
            QMessageBox.information(self, "Translate subtitles",
                                    f"{path.name}: {lines} lines translated and added as a new subtitle track. "
                                    "It is not switched on by itself: pick it in your player.")
        self._background(f"Translating the subtitles of {path.name}…", work, done, status)

    @staticmethod
    def _danish_action(menu, jobs):
        """The menu's line for these encodes: ask for Danish subtitles, or call it off."""
        off = bool(jobs) and jobs[0].danish == "due"
        act = menu.addAction("Don't look for Danish subtitles" if off else "Find Danish subtitles")
        act.setToolTip("DiscRip looks for Danish subtitles on OpenSubtitles.com, after the encode or now if it is done. If none "
                       "fit, a computer translates the English ones. They are put in a file next to the movie.")
        act.setEnabled(any(j.kind != "extra" and j.status != FAILED for j in jobs))
        return act

    def danish_this_disc(self):
        """Find Danish subtitles on the disc card: everything from this disc, also what is still to be queued."""
        if self._disc is None:
            return
        off = bool(self._disc.get("danish"))
        self.ask_danish(self._disc_jobs(list(self.queue.jobs)), off)
        self._disc["danish"] = not off
        self._show_disc_boxes()

    def ask_danish(self, jobs, off: bool = False) -> None:
        """Danish subtitles for these encodes, looked for once each is in the library; off: call it off."""
        from discrip import opensubs
        for j in jobs:
            if off and j.danish == opensubs.DUE:
                self.queue.update(j, danish="")
            elif not off and j.kind != "extra" and j.status != FAILED:
                self.queue.update(j, danish=opensubs.DUE, danish_why="")
        self.start_encoder()                       # the encoder's thread sees to it
        self.refresh_queue()

    def find_danish(self, path):
        """Danish subtitles for one finished file in the library, now."""
        from discrip import epcheck, opensubs
        path, title = Path(path), "Find Danish subtitles"
        cfg, tools, status = self.cfg, self.tools, {"text": ""}
        job = next((j for j in self.queue.jobs if Path(j.dst) == path), None)
        kind = job.kind if job else "episode" if epcheck.episode_of(path) else "movie"

        def work():
            return opensubs.add_danish(cfg, tools, path, kind, job.disc_kind if job else "",
                                       lambda text: status.update(text=text))

        def done(result):
            if isinstance(result, Exception):
                QMessageBox.information(self, title, f"{path.name}: {result}.")
                return
            if job is not None:
                self.queue.update(job, danish=result, danish_why="")
            film = "episode" if kind == "episode" else "movie"
            QMessageBox.information(self, title, f"{path.name} now has {opensubs.what_it_got(result, film)} The subtitles are "
                                                 f"in a file next to the {film}. Jellyfin will show them after its next "
                                                 "library scan.")
        self._background(f"Looking for Danish subtitles for {path.name}…", work, done, status)

    @staticmethod
    def _read_subtitles(tools, path, read_text=True):
        from discrip import subcheck, sublang, vlcplay
        reports = subcheck.check_file(tools.mkvmerge, path)
        read_as = {}
        if read_text and getattr(tools, "subtitleedit", None) is not None and reports:
            try:                                # what language each track's text is really in
                order = [(t["id"], t.get("codec", "")) for t in subcheck.subtitle_tracks(tools.mkvmerge, path)]
                guesses = sublang.check_tracks(tools.mkvmerge, tools.subtitleedit, path, order)
                read_as = {r.number: guesses[r.track_id] for r in reports if r.track_id in guesses}
            except (OSError, ValueError, subcheck.SubCheckError) as exc:
                log.info("Could not read the subtitles of %s as text: %s", path.name, exc)
        audio = subcheck.audio_tracks(tools.mkvmerge, path)
        vlc = vlcplay.find_vlc()
        moments = subcheck.sample_moments(reports)
        for r in reports:                       # decode the sample pictures here, not in the window
            for t in moments:
                e = subcheck.shown_at(r, t)
                if e is not None:
                    e.render()
        return reports, moments, audio, vlc, read_as

    def _show_subtitles(self, path, mode, job, result):
        if isinstance(result, Exception):
            QMessageBox.warning(self, "Check subtitles", str(result))
            return
        reports, moments, audio, vlc, read_as = result
        if not reports:
            QMessageBox.information(self, "Check subtitles", f"{path.name} has no subtitle tracks.")
            return
        dlg = SubtitleCheckDialog(path, reports, moments, mode, self, audio=audio, vlc=vlc, read_as=read_as)
        if dlg.exec() != QDialog.Accepted:
            return
        picks, langs = dlg.picks(), dlg.languages()
        from discrip import subcheck
        from discrip.tracks import lang_name
        tools = self.tools
        retagged = ", ".join(f"subtitle {n} is now {lang_name(c)}" for n, c in sorted(langs.items()))
        if mode == "queue":
            n = pipeline.use_subtitles_for_disc(self.cfg, self.queue, job, picks)
            self.refresh_queue()
            text = (f"Subtitle {', '.join(map(str, picks))} will be kept in {n} waiting encode(s)"
                    + (" and on later discs of this show." if job.kind != "movie" else "."))
            if not langs:
                QMessageBox.information(self, "Check subtitles", text)
                return
            queue = self.queue
            self._background("Fixing the subtitle languages of the waiting rips…",
                             lambda: pipeline.retag_subtitles_for_disc(tools.mkvmerge, queue, job, langs),
                             lambda r: QMessageBox.warning(self, "Check subtitles", f"{text}\n\n{r}")
                             if isinstance(r, Exception)
                             else QMessageBox.information(self, "Check subtitles",
                                                          f"{text}\n\nIn {r} waiting rip(s): {retagged}."))
            return
        if len(picks) == len(reports) and not langs:
            return                                  # everything ticked, nothing re-tagged: nothing to do

        def work():
            subcheck.set_subtitle_languages(tools.mkvmerge, path, langs)    # numbers stay: before removing
            if len(picks) < len(reports):
                subcheck.keep_subtitles(tools.mkvmerge, path, picks)
        done = (f"{path.name} now keeps subtitle {', '.join(map(str, picks))}."
                if len(picks) < len(reports) else f"{path.name}:") + (f" {retagged}." if langs else "")
        self._background(f"Changing the subtitles of {path.name}…", work,
                         lambda r: QMessageBox.warning(self, "Check subtitles", str(r)) if isinstance(r, Exception)
                         else QMessageBox.information(self, "Check subtitles", done))

    def _background(self, text, work, done, status: dict | None = None):
        """Run work() in a thread while a busy indicator shows; then done(result or exception).
        status: a dict whose "text" the work may update (shown in the indicator)."""
        from PySide6.QtWidgets import QProgressDialog
        box = QProgressDialog(text, None, 0, 0, self)
        box.setWindowTitle("DiscRip")
        box.setMinimumDuration(0)
        box.setWindowModality(Qt.WindowModal)
        box.show()
        result = {}

        def run():
            try:
                result["value"] = work()
            except Exception as exc:  # noqa: BLE001 - shown to the user
                result["value"] = exc

        t = threading.Thread(target=run, name="background", daemon=True)
        t.start()
        timer = QTimer(self)

        def poll():
            if t.is_alive():
                if status and status.get("text") and box.labelText() != status["text"]:
                    box.setLabelText(status["text"])
                return
            timer.stop()
            box.close()
            done(result.get("value"))
        timer.timeout.connect(poll)
        timer.start(150)

    def rename_job(self, job=None):
        from discrip.jobqueue import rename_job
        job = job or self.selected_job()
        if job is None or job.status == RUNNING:
            return
        text, ok = QInputDialog.getText(self, "Rename", f"New name (without {Path(job.dst).suffix or '.mkv'}):", text=Path(job.dst).stem)
        if not ok or not text.strip():
            return
        try:
            log.info("%s", rename_job(self.queue, job, text))
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Not renamed", str(exc))
        self.refresh_queue()

    def mark_job(self, job, cut: bool = False, whole_show: bool = False) -> None:
        """An episode in the queue that is an extra, or another version of an episode."""
        from discrip.gui.dialogs import CutDialog
        from discrip.jobqueue import cut_name, mark_job
        season, numbers = series.file_episodes(Path(job.dst).name) or (None, [])
        if cut:
            if season is None:
                return
            names = {}
            for j in self.queue.jobs:
                code = series.file_episodes(Path(j.dst).name)
                if j.kind == "episode" and code and code[0] == season and Path(j.dst).parent == Path(job.dst).parent:
                    names.setdefault(code[1][0], j.label)
            d = CutDialog(season, names, max(1, numbers[0] - 1), self)
            if d.exec() != QDialog.Accepted:
                return
            kind, name = "cut", cut_name(self.queue, job, *d.answer(), self.cfg.series.naming)
        else:
            start = f"Season {season} extra" if season is not None and not whole_show else ""
            text, ok = QInputDialog.getText(self, "An extra of the whole show" if whole_show else "It's an extra", "What is it called?", text=start)
            if not ok or not text.strip():
                return
            kind, name = "extra", text
        try:
            log.info("%s", mark_job(self.queue, job, kind, name, whole_show))
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Not changed", str(exc))
        self.refresh_queue()

    def put_in_show(self, job) -> None:
        """A film in the queue that is part of a show: where in it."""
        from discrip import showfilm
        from discrip.gui.dialogs import ShowPlaceDialog
        d = ShowPlaceDialog(self.cfg, self.queue, job.label, showfilm.Place(**job.place) if job.place else None, self)
        if d.exec() != QDialog.Accepted:
            return
        place = d.answer()
        self._background("Putting the movie in the show…", lambda: showfilm.put_in_show(
            self.cfg, self.queue, job, place), self._show_changed)

    def _show_changed(self, said) -> None:
        if isinstance(said, Exception):
            QMessageBox.warning(self, "Not changed", str(said))
        else:
            log.info("%s", said)
        self.refresh_queue()

    def undo_rename(self, job=None):
        from discrip.jobqueue import undo_rename
        job = job or self.selected_job()
        if job is None:
            return
        try:
            log.info("%s", undo_rename(self.queue, job))
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Rename not undone", str(exc))
        self.refresh_queue()

    def undo_name_swap(self, job) -> None:
        from discrip import epcheck
        try:
            log.info("%s", epcheck.undo_swap(self.queue, job, self.cfg.state_dir))
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Names not changed back", str(exc))
        self.refresh_queue()

    def _names_catch_up(self) -> None:
        from discrip import epcheck
        threading.Thread(target=epcheck.catch_up, args=(self.cfg, self.tools, self.queue), daemon=True,
                         name="episode-check").start()

    def _tell_names(self, jobs) -> None:
        """What the episode check did, or can't settle by itself (it runs in the background)."""
        from discrip import epcheck
        new = [j for j in jobs if j.swapped and not j.swap_told]
        if new:
            for j in new:
                self.queue.update(j, swap_told=True)
            self.notify("Episode names put right", ", ".join(j.label for j in new) + " held each other's episodes. "
                        "Right-click one in the queue to undo it.")
        if self.__dict__.get("_name_box") is not None or QApplication.activeModalWidget() is not None:
            return
        later = self.__dict__.setdefault("_names_later", set())
        job = next((j for j in jobs if j.ask_with and j.id not in later
                    and not any(k.id in j.ask_with and k.status == RUNNING for k in jobs)), None)
        ring = [self.queue.get(i) for i in job.ask_with] if job else []
        if not ring:
            return
        if None in ring or any(j.status == FAILED for j in ring):       # one is gone: nothing left to ask
            epcheck.answer(self.queue, job, False)
            return
        self._ask_names(job, ring)

    def _ask_names(self, job, ring) -> None:
        """The subtitles and lengths lean towards another name, not surely enough to change it: you say.
        Not a window you must answer now: it comes again the next time DiscRip starts."""
        from html import escape
        from discrip import epcheck
        lines = []
        for j, other in zip(ring, ring[1:] + ring[:1]):
            words = j.flag.rpartition("(")[2].rstrip(")") if epcheck.MAYBE in j.flag and "(" in j.flag else ""
            lines.append(f"<p>The file named <b>{escape(j.label)}</b> may be <b>{escape(other.label)}</b>."
                         + (f"<br>Often said in it, and in that episode's summary: <i>{escape(words)}</i>." if words else "")
                         + (f"<br>It runs {fmt_duration(j.expected_duration)}." if j.expected_duration else "") + "</p>")
        box = self._name_box = QMessageBox(self)
        box.setWindowTitle("Are these episodes mixed up?")
        box.setIcon(QMessageBox.Question)
        box.setTextFormat(Qt.RichText)
        box.setText("".join(lines) + "<p>DiscRip can't tell for sure. Play a minute of one to see which it is.</p>")
        change = box.addButton("They are mixed up: change the names", QMessageBox.ActionRole)
        keep = box.addButton("The names are right", QMessageBox.ActionRole)
        box.addButton("Later", QMessageBox.RejectRole)
        play = box.addButton(f"Play {ring[0].label}", QMessageBox.HelpRole)
        play.setVisible(ring[0].status == DONE and Path(ring[0].dst).is_file())
        play.clicked.disconnect()                               # plays without closing the question
        play.clicked.connect(lambda: self.play_file(Path(ring[0].dst)))

        def done(_code):
            chosen = box.clickedButton()
            self._name_box = None
            box.deleteLater()
            if chosen is not change and chosen is not keep:
                self._names_later.update(j.id for j in ring)
            if chosen is change or chosen is keep:
                try:
                    epcheck.answer(self.queue, job, chosen is change, self.cfg.state_dir)
                    log.info("%s: %s", ", ".join(j.label for j in ring), "names changed, as you said"
                             if chosen is change else "the names are right, you said")
                except OSError as exc:
                    QMessageBox.warning(self, "Names not changed", f"The names couldn't be changed: {exc}")
                self.refresh_queue()
        box.finished.connect(done)
        box.setModal(False)
        box.show()

    def remove_job(self, job=None):
        job = job or self.selected_job()
        if job is not None and self.queue.remove(job):
            log.info("Removed %s from the queue (files are left as they are).", job.label)
        self.refresh_queue()

    def _prepare_xxx_card(self):
        """The XXX warning's card, taken from your video in this (the window's) thread: the encode
        thread draws the countdown on it but can't play the video itself."""
        from discrip import xxx
        try:
            xxx.prepare_card(self.cfg)
        except Exception as exc:  # noqa: BLE001 - only the countdown needs it
            log.warning("XXX warning card: %s", exc)

    def xxx_this_disc(self):
        """Add XXX warning on the disc card: the disc's films, also the ones still to be queued."""
        if self._disc is None:
            return
        if not self.add_xxx([j for j in self._disc_jobs(list(self.queue.jobs)) if j.kind == "movie"], quiet=True):
            return
        self._disc["xxx"] = True                   # titles queued later in this rip get it too (_on_disc_ripped)
        self._show_disc_boxes()

    def add_xxx(self, jobs, quiet: bool = False) -> bool:
        """The XXX warning for these films: joined on right after the encode, or now if it's done."""
        from discrip import xxx
        if xxx.warning_video(self.cfg) is None:
            QMessageBox.information(self, "XXX warning", "Pick your XXX warning video first: Settings → "
                                    "Behaviour → XXX warning video.")
            return False
        films = [j for j in jobs if j.kind == "movie" and not j.xxx and j.status != FAILED]
        if not films and not quiet:
            QMessageBox.information(self, "XXX warning", "Select a film in the list (it gets the warning once).")
        for j in films:
            if j.status == DONE:
                self.queue.update(j, xxx=xxx.WANTED)
                cfg, tools, queue, bridge = self.cfg, self.tools, self.queue, self.bridge

                def run(job=j):
                    try:
                        xxx.add_warning(cfg, tools, queue, job)
                    except Exception as exc:  # noqa: BLE001 - the film stays as it is
                        log.warning("Adding the XXX warning to %s failed: %s", job.label, exc)
                    if job.xxx != xxx.DONE:
                        queue.update(job, xxx="")         # failed: the button can be pressed again
                    bridge.queue_changed.emit()
                threading.Thread(target=run, daemon=True, name="xxx-warning").start()
            else:
                self.queue.update(j, xxx=xxx.WANTED)
                log.info("%s: the XXX warning is joined on after the encode", j.label)
        self.refresh_queue()
        return True

    def which_disc(self, path: Path, show: str = ""):
        """(label, when) of the disc a library file came from; None when DiscRip doesn't know."""
        from discrip import libcheck
        return libcheck.which_disc(self.cfg.state_dir, path, list(self.queue.jobs), show)

    def undo_forget(self) -> None:
        """Queue menu → Undo Forget this disc."""
        label = pipeline.undo_forget(self.cfg, self.queue)
        self.refresh_queue()
        self.refresh_session()
        self.statusBar().showMessage(f"DiscRip knows {label} again" if label else "Nothing to undo", 8000)

    def forget_disc(self, job) -> None:
        """Right-click → Forget this disc…: rip it again from scratch next time (an episode left out by
        mistake can then be ticked)."""
        from PySide6.QtWidgets import QMessageBox
        label = next((j.label for j in self.queue.jobs if j.disc_key == job.disc_key), job.label)
        n = sum(1 for j in self.queue.jobs if j.disc_key == job.disc_key)
        if QMessageBox.question(
                self, "Forget this disc",
                f"Forget the disc that {label} came from ({n} file(s) in the queue)?\n\n"
                "DiscRip forgets which titles it ripped from it and how it named them. The next time the disc "
                "goes in, it is planned afresh, as if new, and you can tick what was left out. "
                "The files already made stay.") != QMessageBox.Yes:
            return
        done = pipeline.forget_disc(self.cfg, self.queue, job.disc_key)
        self.refresh_queue()
        if not done:
            QMessageBox.information(self, "Disc forgotten", "DiscRip remembered nothing of that disc.")
            return
        box = QMessageBox(QMessageBox.Information, "Disc forgotten", "Forgotten:\n• " + "\n• ".join(done)
                          + "\n\nA mistake? Undo brings it back (also later: Queue → Undo Forget this disc).",
                          QMessageBox.Ok, self)
        undo = box.addButton("Undo", QMessageBox.ActionRole)
        box.exec()
        if box.clickedButton() is undo:
            self.undo_forget()

    def check_episodes(self, jobs) -> None:
        """Right-click → Check episodes…: which episode each file really is, by its subtitles. One file
        picked: every episode of its season in that folder."""
        from discrip import epcheck
        from discrip.jobqueue import find_moved
        files = [Path(j.dst) for j in jobs if find_moved(self.queue, j)]
        if len(files) == 1:
            se = epcheck.episode_of(files[0])
            files = epcheck.season_files(files[0].parent, se[0]) if se else files
        if not files:
            QMessageBox.information(self, "Check episodes", "The files aren't where DiscRip put them any more, so they "
                                    "can't be checked. Were they moved to another folder?")
            return
        log.info("Checking which episodes %d file(s) are, by their subtitles (about 10 seconds a file)…", len(files))
        self.statusBar().showMessage(f"Checking episodes: reading the subtitles of {len(files)} file(s)…")
        result: dict = {}
        cfg, tools, queue = self.cfg, self.tools, self.queue

        def work():
            try:
                result["out"] = epcheck.check(cfg, tools, files, sources=epcheck.queue_sources(queue),
                                              lengths=epcheck.queue_lengths(queue))
            except Exception as exc:  # noqa: BLE001 - shown to you
                result["error"] = str(exc)
        t = threading.Thread(target=work, daemon=True, name="episode-check")
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(400, poll)
                return
            self.statusBar().clearMessage()
            if "error" in result:
                QMessageBox.information(self, "Check episodes", f"Couldn't check the episodes: {result['error']}")
                return
            self._show_episode_check(*result["out"])
        QTimer.singleShot(400, poll)

    def _show_episode_check(self, verdicts, titles) -> None:
        from discrip import epcheck
        marks = {epcheck.CONFIRMED: "✔", epcheck.OTHER: "✖", epcheck.LEANS: "?", epcheck.UNSURE: "·", epcheck.UNREAD: "–"}
        lines = [f"{marks[v.result]}  {v.text(titles)}" for v in verdicts]
        for v in verdicts:
            log.info("Episode check: %s", v.text(titles))
        rings = epcheck.fixes(verdicts) + epcheck.fixes(verdicts, epcheck.LEANS)
        text = "\n".join(lines)
        if rings:
            text += "\n\nTo fix:\n" + "\n".join(
                "  " + ", ".join(f"{v.file.name} → E{v.best}" for v in ring) for ring in rings)
        box = QMessageBox(self)
        box.setWindowTitle("Check episodes")
        box.setText("What the subtitles and the lengths say, held up against TMDB's episode summaries:")
        box.setInformativeText(text)
        fix = box.addButton("Fix the names", QMessageBox.AcceptRole) if rings else None
        box.addButton(QMessageBox.Close)
        box.exec()
        if fix is not None and box.clickedButton() is fix:
            for ring in rings:
                try:
                    for a, b in zip(ring, ring[1:]):      # one swap after another moves the names round
                        epcheck.swap_names(self.queue, a.file, b.file, self.cfg.state_dir)
                        a.file, b.file = b.file, a.file
                    log.info("Fixed the names of %s", ", ".join(v.file.name for v in ring))
                except OSError as exc:
                    QMessageBox.warning(self, "Check episodes", f"Couldn't fix the names: {exc}")
            self.refresh_queue()

    def _job_sizes(self, j) -> tuple[int, int]:
        """(rip size, encoded size) of a queued encode. A finished file's size is looked up once (the
        library may be on a network drive); the one being written is read again each time."""
        from discrip.gui import newview
        raw = j.raw_size
        if not raw:
            if j.status in (PENDING, RUNNING, "held"):        # the rip is still there and may still grow
                self._raw_sizes.pop(j.id, None)
            raw = self._raw_sizes.get(j.id)
            if raw is None:
                try:
                    raw = Path(j.src).stat().st_size
                except OSError:
                    raw = 0
                if j.status not in (PENDING, RUNNING, "held"):  # finished: its rip won't change (or is gone)
                    self._raw_sizes[j.id] = raw
        cache = self.__dict__.setdefault("_done_sizes", {})
        if j.status == DONE:
            if j.id not in cache:
                cache[j.id] = newview.encoded_size(j)
            return raw, cache[j.id]
        cache.pop(j.id, None)
        return raw, newview.encoded_size(j)

    def clear_failed(self):
        n = self.queue.clear_failed()
        log.info("Removed %d failed encode(s) from the list.", n)
        self.refresh_queue()

    # The encode list is drawn every 2 seconds. Only rows whose text changed are written again, and a file's
    # size is looked up again only while it can still change: with hundreds of finished encodes in the list
    # (50 shows), drawing every row again each time made the whole window slow.
    FOLD_DAYS = 7                       # finished encodes older than this are folded away (Show older)
    QUEUE_FILTERS = (("Everything", None), ("Waiting", (PENDING, "held")), ("Encoding", (RUNNING,)),
                     ("Finished", (DONE,)), ("Failed", (FAILED,)), ("Needs a look", "look"))

    def _build_queue_filter(self):
        from PySide6.QtWidgets import QLineEdit
        bar = QHBoxLayout()
        self.queue_search = QLineEdit()
        self.queue_search.setPlaceholderText("Search the queue (name or folder)   Ctrl+F")
        self.queue_search.setClearButtonEnabled(True)
        self.queue_search.textChanged.connect(lambda _t: self._filter_queue())
        bar.addWidget(self.queue_search, 1)
        self.queue_filter = QComboBox()
        for name, _statuses in self.QUEUE_FILTERS:
            self.queue_filter.addItem(name)
        self.queue_filter.setToolTip("Show only the encodes that are waiting, encoding, finished, failed, or "
                                     "that need a look (flagged, or waiting for the episode review)")
        self.queue_filter.currentIndexChanged.connect(lambda _i: self._filter_queue())
        bar.addWidget(self.queue_filter)
        self.queue_older_btn = QPushButton("Show older")
        self.queue_older_btn.setCheckable(True)
        self.queue_older_btn.setToolTip(f"Encodes that finished more than {self.FOLD_DAYS} days ago are folded "
                                        "away, so the list shows what's going on now. A search finds them too.")
        self.queue_older_btn.toggled.connect(lambda _on: self._filter_queue())
        self.queue_older_btn.setVisible(False)
        bar.addWidget(self.queue_older_btn)
        self.queue_seasons_btn = QPushButton("Season on one line")
        self.queue_seasons_btn.setCheckable(True)
        self.queue_seasons_btn.setChecked(self.cfg.behavior.season_on_one_line)
        self.queue_seasons_btn.setToolTip("Show a season's encodes as one line, like \"Firefly season 1: 9 of 14 "
                                          "done\". Click the line to see its episodes, and the first one's name to "
                                          "close it again.")
        self.queue_seasons_btn.toggled.connect(self.set_season_on_one_line)
        bar.addWidget(self.queue_seasons_btn)
        self._folded: dict = {}          # row of a season on one line -> all its rows
        self._season_rows: dict = {}     # the first row of each season -> which season
        self._open_seasons: set = set()  # opened by you
        self._season_opened = 0.0
        self._lengths: dict = {}         # each season's usual episode length
        self._queue_rows: list = []      # what each row shows now: (job id, cells, colour, tips)
        self._queue_hidden: list = []
        self._raw_sizes: dict = {}       # job id -> size of a rip that can't change any more
        return bar

    def _queue_cells(self, j, ahead: int = 0):
        """(cells, status colour, tooltips) of one encode's row; `ahead`: how many are encoded before it."""
        from discrip import libcheck
        from discrip.gui import newview
        from discrip.gui.queueinfo import status_tip, sure_tip, took
        from discrip.gui.seasonrows import season_of
        from discrip.sure import is_guess
        odd = libcheck.odd_length(j, self._lengths.get(season_of(j))) if j.status != FAILED else ""
        info = j.error if j.status == FAILED else (j.flag or odd or ("naming waits for review" if j.review else ""))
        if j.xxx == "wanted" and j.status != FAILED:
            info = "; ".join(x for x in (info, "XXX warning is added after the encode") if x)
        if j.danish and j.status != FAILED:
            words = {"due": "Danish subtitles are looked for " + ("now" if j.status == DONE else "after the encode"),
                     "added": "Danish subtitles from OpenSubtitles.com",
                     "filled": "Danish subtitles from OpenSubtitles.com; a computer translated some missing lines",
                     "machine": "Danish subtitles translated by a computer"}.get(j.danish, f"no Danish subtitles: {j.danish_why}")
            info = "; ".join(x for x in (info, words) if x)
        if j.status == PENDING and j.away:
            info = "waits for the library drive"
        elif j.by_processor and j.status in (PENDING, RUNNING):
            info = "; ".join(x for x in ("with the processor: the graphics card couldn't", info) if x)
        raw, enc = self._job_sizes(j)
        length = newview.fmt_length(j.expected_duration) if j.expected_duration else ""
        encoded = newview.fmt_size(enc) + ("…" if enc and j.status == RUNNING else "")
        status = "cancelled" if j.cancelled else j.status
        cells = (status, j.label + ("  · a guess" if is_guess(j.sure) else ""), length, newview.fmt_size(raw), encoded,
                 j.dst, info, took(j))
        tips = [""] * len(cells)
        if enc and raw:
            tips[4] = (f"{enc / raw * 100:.0f}% of the {newview.fmt_size(raw)} rip"
                       + (" (written so far)" if j.status == RUNNING else ""))
        tips[0] = status_tip(j, ahead=ahead, paused=proc.user_paused(proc.ENCODE), disc_first=self.queue.disc_first
                             and not self.cfg.behavior.encode_while_ripping)
        for c in (1, 5, 6):
            tips[c] = cells[c]                  # the whole text, when the column cuts it short
        tips[1] += sure_tip(j)
        return cells, STATUS_COLORS.get(status, "#000"), tuple(tips)

    def _season_cells(self, jobs):
        """The cells of a season on one line: everything added up."""
        from discrip.gui import newview, seasonrows
        state = seasonrows.status_of(jobs)
        sizes = [self._job_sizes(j) for j in jobs]
        raw, enc = (sum(s[i] or 0 for s in sizes) for i in (0, 1))
        length = sum(j.expected_duration or 0 for j in jobs)
        look = [j for j in jobs if j.status != FAILED and (j.flag or j.review)]
        info = "; ".join([f"{j.label}: {j.error}" for j in jobs if j.status == FAILED][:1]
                         + ([f"{len(look)} need{'s' if len(look) == 1 else ''} a look"] if look else []))
        cells = (state, seasonrows.SHUT + seasonrows.line(jobs), newview.fmt_length(length) if length else "",
                 newview.fmt_size(raw), newview.fmt_size(enc) + ("…" if enc and state == RUNNING else ""),
                 str(Path(jobs[0].dst).parent), info, "")
        tips = ["", "Click to see the episodes", "", "", "", cells[5], cells[6], ""]
        return cells, STATUS_COLORS.get(state, "#000"), tuple(tips)

    def _fold_seasons(self, jobs, hidden):
        """Which rows stand for a whole season now; the other rows of those seasons become hidden."""
        from discrip.gui import seasonrows
        self._folded, self._season_rows = {}, {}
        if not self.cfg.behavior.season_on_one_line or self.queue_search.text().strip() \
                or self.queue_filter.currentIndex() > 0:
            return                                            # you're looking for certain encodes: show them
        every: dict = {}
        for r, j in enumerate(jobs):
            key = seasonrows.season_of(j)
            if key:
                every.setdefault((key[0].lower(), key[1]), []).append(r)
        for first, (key, rows) in seasonrows.seasons(jobs, hidden).items():
            self._season_rows[first] = key
            if key not in self._open_seasons:
                self._folded[first] = every[key]
                for r in rows[1:]:
                    hidden[r] = True

    def _fill_queue_table(self, jobs):
        from discrip import libcheck
        from discrip.gui import seasonrows
        table = self.queue_table
        self._lengths = libcheck.season_lengths(jobs)
        hide = self._queue_hides(jobs)
        self._fold_seasons(jobs, hide)
        if table.rowCount() != len(jobs):
            table.setRowCount(len(jobs))
        rows = self._queue_rows
        del rows[len(jobs):]
        rows.extend([None] * (len(jobs) - len(rows)))
        cache = self.__dict__.setdefault("_done_cells", {})
        turn = {j.id: n for n, j in enumerate(self.queue.in_turn(self.cfg.behavior.shortest_first))}
        running = sum(j.status == RUNNING for j in jobs)
        for r, j in enumerate(jobs):
            if j.status in (DONE, FAILED):       # a finished encode's row only changes when you change it
                key = (j.status, j.label, j.dst, j.flag, j.error, j.review, j.xxx, j.raw_size, j.expected_duration,
                       j.sure, j.danish, j.danish_why)
                hit = cache.get(j.id)
                if hit is None or hit[0] != key:
                    hit = cache[j.id] = (key, self._queue_cells(j))
                cells, colour, tips = hit[1]
            else:
                cache.pop(j.id, None)
                cells, colour, tips = self._queue_cells(j, running + turn.get(j.id, 0))    # encoded before it
            if r in self._folded:
                cells, colour, tips = self._season_cells([jobs[m] for m in self._folded[r]])
            elif r in self._season_rows:
                cells = (cells[0], seasonrows.OPEN + cells[1], *cells[2:])
            now = (j.id, cells, colour, tips)
            if rows[r] == now:
                continue                         # nothing changed in this row
            old = rows[r]
            for c, v in enumerate(cells):
                if old is not None and old[0] == j.id and old[1][c] == v and old[3][c] == tips[c] \
                        and old[2] == colour:
                    continue
                it = table.item(r, c)
                if it is None:
                    it = QTableWidgetItem(v)
                    if c in (2, 3, 4, 7):
                        it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    table.setItem(r, c, it)
                else:
                    it.setText(v)
                it.setToolTip(tips[c])
                if c == 0:
                    it.setForeground(QColor(colour))
                    it.setData(Qt.UserRole, j.id)
                elif cells[0] == FAILED:         # the whole row, so it stands out in a long list
                    it.setForeground(QColor(colour))
                else:
                    it.setData(Qt.ForegroundRole, None)
            rows[r] = now
        hidden = self._queue_hidden
        del hidden[len(jobs):]
        hidden.extend([False] * (len(jobs) - len(hidden)))
        for r, h in enumerate(hide):
            if h != hidden[r] or table.isRowHidden(r) != h:
                table.setRowHidden(r, h)
                hidden[r] = h

    def _fold_before(self) -> str:
        """Finished before this time ('YYYY-MM-DD HH:MM:SS', like Job.finished) = folded away."""
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - self.FOLD_DAYS * 86400))

    def _follow_encode(self, jobs):
        """The queue scrolls to the encode that has just begun (not while you're in the list yourself)."""
        r = next((r for r, j in enumerate(jobs) if j.status == RUNNING and not j.stage), None)
        now = jobs[r].id if r is not None else None
        if now == getattr(self, "_followed", None):
            return
        table = self.queue_table
        if r is None:
            return
        if table.underMouse() or table.verticalScrollBar().isSliderDown():
            return                                       # tried again at the next look
        self._followed = now
        if table.isRowHidden(r):                         # its season is on one line
            r = next((top for top, rows in self._folded.items() if r in rows), r)
        item = table.item(r, 0)
        if item is not None and not table.isRowHidden(r):
            table.scrollToItem(item)

    def _filter_queue(self):
        """The search box, the status menu or the folding changed."""
        self._fill_queue_table(list(self.queue.jobs))

    def _queue_hides(self, jobs) -> list[bool]:
        """For each row: do the search box, the status menu or the folding leave it out?"""
        text = self.queue_search.text().strip().lower()
        wanted = self.QUEUE_FILTERS[max(0, self.queue_filter.currentIndex())][1]
        before = self._fold_before()
        old = [j.status == DONE and bool(j.finished) and j.finished < before for j in jobs]
        n_old = sum(old)
        self.queue_older_btn.setVisible(bool(n_old))
        self.queue_older_btn.setText(f"Show {n_old} older" if not self.queue_older_btn.isChecked()
                                     else f"Hide {n_old} older")
        fold = not self.queue_older_btn.isChecked() and not text
        out = []
        for r, j in enumerate(jobs):
            hide = fold and old[r]
            if not hide and wanted == "look":
                hide = not (j.flag or j.review or j.status == FAILED)
            elif not hide and wanted:
                hide = j.status not in wanted
            if not hide and text:
                hide = all(text not in (v or "").lower() for v in (j.label, j.dst, j.src))
            out.append(bool(hide))
        return out

    # threads that write to your files, by name
    FILE_WORK = {"danish-subtitles": "adding subtitles", "xxx-warning": "joining the XXX warning on",
                 "background": "working on your files", "episode-check": "checking episode names",
                 "wrong-show": "fixing names", "pcsetup": "installing programs"}

    def _working_on(self) -> str:
        """What a shutdown would cut off ("ripping a disc and encoding"); "" when nothing goes on. Encodes that wait
        for their turn count too, so nothing slips in between two of them."""
        encoding = bool(self.worker and self.worker.busy) or (
            self.worker is not None and any(j.status == PENDING and not j.away for j in list(self.queue.jobs)))
        what = [w for w, on in (("ripping a disc", self.busy()), ("encoding", encoding)) if on]
        names = {t.name for t in threading.enumerate()}
        what += [w for name, w in self.FILE_WORK.items() if name in names]
        return " and ".join(what)

    def _windows_asks(self, flags: int) -> bool:
        """Windows wants to shut down. True: "no, not now". When you asked for the shutdown, DiscRip remembers it and
        shuts the PC down itself when everything is done."""
        from discrip import power
        self._hold_windows()                             # as it is right now, not two seconds ago
        if not self._restart_guard.active or flags & power.CRITICAL:       # critical: Windows doesn't listen any more
            return False
        log.warning("Windows wanted to restart or shut down; DiscRip said no (%s).", self._restart_guard.reason)
        if power.shutdown_by_hand(flags):
            QTimer.singleShot(0, self._shut_down_later)
        return True

    def _shut_down_later(self):
        self._work_seen = True
        if self.shutdown_box.isChecked():
            return
        self.shutdown_box.setChecked(True)
        text = ("DiscRip isn't done yet, so the PC stays on. It shuts down by itself when everything is done. To keep it "
                "on, untick \"Shut down the PC\" in DiscRip.")
        log.warning("%s", text)
        self.notify("The shutdown waits for DiscRip", text)

    def _hold_windows(self):
        """While DiscRip works, Windows may not shut down or restart."""
        what = self._working_on() if not self._quitting else ""
        reason = f"DiscRip is {what}. " + (
            "It is paused: press Resume in DiscRip, or it never gets done." if proc.user_paused() else
            "Press Cancel: DiscRip finishes first.") if what else ""
        self._restart_guard.hold(int(self.winId()), reason)
        waits = any(j.status in (PENDING, RUNNING) for j in self.queue.jobs) and not self._quitting
        if waits != self._opens_again:
            from discrip import power
            self._opens_again = waits
            power.open_after_restart(waits)

    def _warn_restart_waiting(self):
        """Before a long unattended run: Windows may force a restart for an update that is already in."""
        from discrip import power
        if not power.restart_waiting():
            return
        text = ("Windows has installed an update and wants to restart. DiscRip asks it to wait, but Windows can "
                "force it. Restart the PC first if this is going to run through the night.")
        log.warning("%s", text)
        self.bridge.notify.emit("Windows wants to restart", text)

    def refresh_queue(self):
        self._hold_windows()
        self._check_update_when_done()
        self._check_series_end()
        self._count_notes()
        jobs = list(self.queue.jobs)
        self._check_away(jobs)
        self._check_show_films(jobs)
        self._fill_queue_table(jobs)
        self._follow_encode(jobs)
        left = sum(j.status in (PENDING, RUNNING) for j in jobs)
        self.tabs.setTabText(self.tabs.indexOf(self.queue_table.parentWidget()),
                             f"Encode queue · {left}" if left else "Encode queue")
        self._update_queue_buttons()
        if not any(j.status == RUNNING for j in jobs):
            self._enc_moved = None
            pending = sum(j.status == PENDING for j in jobs)
            self.enc_label.setText(f"Encoding: idle" + (f" ({pending} waiting)" if pending else ""))
            stepped, self._enc_stepped = getattr(self, "_enc_stepped", False), False
            last = self.queue.get(self._enc_fraction[0])
            all_done = not pending and not (last and last.cancelled) and (self.enc_bar.value() > 0 or stepped) and any(j.status == DONE for j in jobs)
            if all_done:                    # everything encoded: a full, green bar
                self.enc_bar.setRange(0, 1000)
                self.enc_bar.setValue(1000)
                self.enc_bar.setFormat("Done")
                self._mark_done(self.enc_bar, True)
            elif self.enc_bar.value() >= 1000 or stepped or not pending:
                self._mark_done(self.enc_bar, False)
                self.enc_bar.setValue(0)
                self.enc_bar.setFormat("")
            if not all_done:
                self._enc_poster_for = None
                self.enc_poster.clear()
        self._stuck = self._stuck_why()
        self._check_suspect_jobs(jobs)
        self._tell_names(jobs)
        self._check_shutdown(jobs)
        self._show_total(jobs)
        self._show_timeline(jobs)
        self._refresh_studio(jobs)
        self._show_encode_step(jobs)
        # last: while a disc rips, say why encoding stands still
        if self.queue.disc_first and not self.cfg.behavior.encode_while_ripping:
            current = self.worker.current if self.worker else None
            if current is not None:
                self.enc_label.setText(f"Encoding {current.label}  —  paused while the disc rips")
            elif any(j.status == PENDING for j in jobs):
                self.enc_label.setText("Encoding starts when the disc is ripped")
        elif self.worker and self.worker.waits_for and not any(j.status == RUNNING for j in jobs):
            self.enc_label.setText(f"The next encode starts when {self.worker.waits_for}")
        if proc.user_paused(proc.ENCODE):         # last of all: paused by you
            current = self.worker.current if self.worker else None
            self.enc_label.setText(f"Encoding {current.label}  —  paused, press Resume to carry on" if current
                                   else "Encoding: paused, press Resume to carry on")
        self._update_pause_button()
        if self._boxes_width() != getattr(self, "_boxes_fitted", None):      # longer numbers in the boxes
            self._fit_width()
        self._show_outside(jobs)

    def _show_outside(self, jobs):
        """The taskbar button's progress, and the number of waiting encodes on the icon by the clock."""
        from discrip.gui import taskbar
        if not hasattr(self, "_taskbar"):
            self._taskbar = taskbar.TaskbarProgress()
        reading = self.rip_thread is not None
        encoding = any(j.status == RUNNING for j in jobs)
        state, at = taskbar.progress_state(
            self.rip_bar.value() / 1000 if reading else None, max(0, self.enc_bar.value()) / 1000 if encoding else None,
            scanning=reading and self.rip_bar.maximum() == 0, paused=proc.user_paused(proc.RIP if reading else proc.ENCODE),
            trouble=bool(self._stuck or (reading and self._rip_trouble)))
        self._taskbar.show(int(self.winId()), state, at)
        waiting = sum(j.status == PENDING for j in jobs)
        if self.tray and waiting != self._tray_count:
            self._tray_count = waiting
            self.tray.setIcon(taskbar.count_icon(disc_icon(), waiting))
            self.tray.setToolTip("DiscRip" + (f": {waiting} encode{'s' if waiting != 1 else ''} waiting" if waiting else ""))

    # ------------------------------------------------------------------ series
    def _store(self):
        return series.SessionStore(self.cfg.state_dir)

    def refresh_session(self):
        s = self._store().active()
        if not s:
            self.session_label.setText("<b>No series session.</b><br>Start one before ripping a season, so episode "
                                       "numbers continue from disc to disc.")
            self.end_session_btn.setEnabled(False)
            self.rename_session_btn.setEnabled(False)
            self.review_btn.setVisible(False)
            return
        rows = "".join(f"<tr><td>{d.get('when', '')}</td><td>{d.get('label', k)}</td><td>"
                       f"{', '.join(f'E{e:02d}' for e in d.get('episodes', [])) or '–'}</td></tr>"
                       for k, d in s.discs.items())
        pending = f"<p><b>{len(s.pending_review)} disc(s) wait for review.</b></p>" if s.pending_review else ""
        missing = self._missing(s)
        if missing:
            pending = ("<p>Missing from your library: " + ", ".join(
                series.episode_label(s, n) + (f" (on {series.disc_with(s, n)})" if series.disc_with(s, n) else "")
                for n in missing) + "</p>") + pending
        skipped = series.skipped_before(self.cfg, self._store().all(), s, "", pipeline._on_the_way(self.queue, s),
                                        self._library_have)
        if skipped:
            pending = f"<p>Skipped for now, still to rip: {series.skipped_text(skipped)}</p>" + pending
        if s.box_progress():
            pending = f"<p>{s.box_progress()}</p>" + pending
        if s.language_answer is not None:              # asked once for the show, not on every disc
            from discrip.config import describe_extra
            said = f"also {describe_extra(s.language_answer)}" if s.language_answer else "no"
            pending += (f"<p>Other languages: {said} (your answer on an earlier disc, used for the rest) "
                        f"<a href='ask-languages'>Ask again</a></p>")
        self.session_label.setText(
            f"<h3>{s.show} — season {s.season}</h3><p>Next disc starts at episode <b>{s.next_episode}</b>.</p>"
            f"{pending}<table cellspacing=6><tr><th align=left>When</th><th align=left>Disc</th>"
            f"<th align=left>Episodes</th></tr>{rows}</table>")
        self.end_session_btn.setEnabled(True)
        self.rename_session_btn.setEnabled(True)
        self.review_btn.setVisible(bool(s.pending_review))   # only after `discrip watch` left names to you

    def _library_have(self, s):
        """The season's episode numbers in your library, looked up at most every 30 s (a NAS can be slow)."""
        if s is None:
            return None
        cache = self.__dict__.setdefault("_library_cache", {})
        key, now = (s.show, s.season), time.monotonic()
        hit = cache.get(key)
        if hit is None or now - hit[0] > 30:
            hit = cache[key] = (now, series.library_episodes(self.cfg, s.show, s.season, s.year,
                                                                        s.tmdb_id, s.imdb_id))
        return hit[1]

    def _missing(self, s) -> list[int]:
        """The season's episodes that are neither in your library nor waiting in the queue."""
        have = self._library_have(s) | pipeline._on_the_way(self.queue, s)
        return [n for n in range(1, series.season_length(s) + 1) if n not in have]

    def _missing_text(self, s) -> str:
        """What's missing from a show's season in your library, and which disc each one is on."""
        from html import escape
        total = series.season_length(s)
        if not total:
            return f"<p><b>{escape(s.show)}</b> season {s.season}: how many episodes it has isn't known yet.</p>"
        missing = self._missing(s)
        if not missing:
            return f"<p>All {total} episodes of <b>{escape(s.show)}</b> season {s.season} are in your library.</p>"
        items = "".join(f"<li>{escape(series.episode_label(s, n))}"
                        f"{' — on ' + escape(series.disc_with(s, n)) if series.disc_with(s, n) else ''}</li>"
                        for n in missing)
        return (f"<p><b>{escape(s.show)}</b> season {s.season}: {total - len(missing)} of {total} episodes are in "
                f"your library. Missing:</p><ul>{items}</ul><p>Put the disc in and press Rip. A disc you ripped "
                f"before rips only what's missing.</p>")

    def _session_link(self, link: str):
        """Ask again: the next disc of the show asks about other languages again."""
        if link != "ask-languages":
            return
        store = self._store()
        s = store.active()
        if s is not None:
            s.language_answer = None
            store.save(s)
            log.info("%s: the next disc asks about other languages again", s.show)
        self.refresh_session()

    def continue_show(self):
        """Pick a show you ripped before: its session becomes the current one, and you're told which
        episodes are missing from your library and which disc they are on."""
        store = self._store()
        sessions = store.all()
        if not sessions:
            QMessageBox.information(self, "Continue a show", "No show has been ripped as a series yet.")
            return
        self.__dict__.pop("_library_cache", None)          # look again: files may have been moved
        items = []
        for s in sessions:
            total = series.season_length(s)
            have = len(self._library_have(s) & set(range(1, total + 1)))
            items.append(f"{s.show} — season {s.season}  ({have} of {total or '?'} in your library)")
        active = store.active()
        current = next((i for i, s in enumerate(sessions) if active and s.file_name == active.file_name), 0)
        pick, ok = QInputDialog.getItem(self, "Continue a show", "Which show do you want to carry on with?",
                                        items, current, False)
        if not ok:
            return
        s = sessions[items.index(pick)]
        store.start(s.show, s.season)
        self.mode_group.button(2).setChecked(True)
        self.refresh_session()
        QMessageBox.information(self, "Continue a show", self._missing_text(s))

    def start_session(self):
        d = StartSessionDialog(self)
        if d.exec() != QDialog.Accepted:
            return
        show, season, episode, year = d.values()
        if not show:
            return
        s = self._store().start(show, season, episode, year)
        if series.fill_titles(s, self.cfg):
            self._store().save(s)
        self.mode_group.button(2).setChecked(True)
        self.refresh_session()

    def rename_session(self):
        store = self._store()
        s = store.active()
        if not s:
            return
        d = StartSessionDialog(self, show=s.show, season=s.season, rename=True)
        if d.exec() != QDialog.Accepted:
            return
        show, season, _, _ = d.values()
        try:
            for m in pipeline.rename_session(self.cfg, self.queue, store, s, show, season):
                log.info("%s", m)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Not renamed", str(exc))
        self.refresh_session()
        self.refresh_queue()

    def end_session(self):
        s = self._store().active()
        self._store().end()
        self.mode_group.button(0).setChecked(True)
        self.refresh_session()
        if s is not None:
            self._show_missing(s, "The series session is ended.")

    def _show_missing(self, s, why: str = "") -> bool:
        """A quick look at what's missing from the season, when its last disc is in or you end the show;
        nothing is shown when every episode is in the library or on its way (or the season's length isn't
        known). Not a window you must answer."""
        try:
            if not series.season_length(s) or not self._missing(s):
                return False
        except Exception as exc:  # noqa: BLE001 - only a heads-up
            log.debug("missing episodes: %s", exc)
            return False
        log.info("%s season %d: missing %s", s.show, s.season,
                 ", ".join(f"E{n:02d}" for n in self._missing(s)))
        box = QMessageBox(self)
        box.setWindowTitle(f"Missing from {s.show}")
        box.setIcon(QMessageBox.Information)
        box.setTextFormat(Qt.RichText)
        box.setText((f"<p>{why}</p>" if why else "") + self._missing_text(s))
        box.setModal(False)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.show()
        return True

    def _missing_at_last_disc(self, result):
        """The box set's last disc is ripped: what's missing, if anything."""
        if not getattr(result, "last_disc", False):
            return
        s = self._store().active()
        if s is not None:
            self._show_missing(s, "That was the last disc.")

    def review_pending(self):
        from discrip.robot import AP_DURATION, AP_SOURCE_FILE, Title
        store = self._store()
        s = store.active()
        for entry in list(s.pending_review if s else []):
            plans = []
            for e in entry["plans"]:
                d = int(e["duration"])
                t = Title(e["title_id"], {AP_DURATION: f"{d // 3600}:{d % 3600 // 60:02d}:{d % 60:02d}",
                                          AP_SOURCE_FILE: e["source_file"]})
                plans.append(series.EpisodePlan(t, True, e["season"], e["episode"], e.get("episode_title", ""),
                                                e.get("kind", "episode"), "unattended rip",
                                                whole_show=bool(e.get("whole_show"))))
            dlg = EpisodeReviewDialog(plans, s.show, self.cfg.series.naming, series.first_number(plans, 1), s, self,
                                      self.cfg.state_dir)
            dlg.setWindowTitle(f"Review {entry.get('label', '')}")
            if dlg.exec() != QDialog.Accepted:
                continue
            for m in pipeline.apply_review(self.cfg, self.queue, s, entry, plans):
                log.info("  %s", m)
            store.save(s)
        self.refresh_session()
        self.refresh_queue()

    # ------------------------------------------------------------------ settings
    def _recheck(self):
        self.tools = detect_tools(self.cfg)
        if self.worker:
            self.worker.tools = self.tools
        self._report_tools()
        self.poll_drives()

    def toggle_mail(self, on):
        """The e-mail switch: remembered in config.toml ([email] enabled)."""
        from discrip import mailer
        from discrip.tomledit import update_toml
        if on and ("@" not in self.cfg.email.address or not mailer.load_password(self.cfg.state_dir)):
            QMessageBox.information(self, "E-mail", "First give your e-mail address and app password in "
                                    "Settings > Behaviour (and try \"Send test\").")
            self.mail_box.blockSignals(True)
            self.mail_box.setChecked(False)
            self.mail_box.blockSignals(False)
            self.open_settings()
            on = "@" in self.cfg.email.address and bool(mailer.load_password(self.cfg.state_dir))
            if not on:
                return
            self.mail_box.blockSignals(True)
            self.mail_box.setChecked(True)
            self.mail_box.blockSignals(False)
        self.cfg.email.enabled = on                     # the worker shares this config: next queue end
        if self.cfg.source is not None:
            try:
                path = self.cfg.source
                path.write_text(update_toml(path.read_text(encoding="utf-8"), {"email": {"enabled": on}}),
                                encoding="utf-8")
            except OSError as exc:
                log.warning("Could not save the e-mail setting: %s", exc)
        log.info("E-mail when the encodes are done: %s", "on" if on else "off")

    def open_settings(self):
        if self.cfg.source is None:
            return
        d = SettingsDialog(self.cfg.source, self, state_dir=self.cfg.state_dir, about_preset=self._preset_words())
        if d.exec() != QDialog.Accepted:
            return
        try:
            cfg, warnings = load_config(self.cfg.source)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Settings", str(exc))
            return
        for w in warnings:
            log.warning("config: %s", w)
        self.cfg = cfg
        self.mail_box.blockSignals(True)
        self.mail_box.setChecked(cfg.email.enabled)          # Settings may have switched it
        self.mail_box.blockSignals(False)
        self.shortest_act.blockSignals(True)
        self.shortest_act.setChecked(cfg.behavior.shortest_first)
        self.shortest_act.blockSignals(False)
        for button, on in ((self.queue_seasons_btn, cfg.behavior.season_on_one_line),
                           (self.on_top_box, cfg.behavior.stay_on_top)):
            button.blockSignals(True)
            button.setChecked(on)
            button.blockSignals(False)
        self.library_tab.cfg = cfg
        self._preset_seen = None                    # read the preset again
        self.refresh_queue()
        self.tools = detect_tools(cfg)
        from PySide6.QtWidgets import QApplication
        from discrip.gui import theme
        theme.apply(QApplication.instance(), cfg.behavior.theme)
        self._retint()
        self.set_poster_size(cfg.behavior.poster_size)
        self._show_server_link()
        self._look_at_server()
        self.resizer.keep_changed()                 # Keep my sizes switched on (store) or off (forget)
        self._prepare_xxx_card()                    # a new XXX warning video: its card, taken here
        self.set_extra_languages([c for c in self.extra_languages if c.partition("/")[0] not in cfg.languages.audio])
        if self.worker:
            self.worker.cfg, self.worker.tools = cfg, self.tools   # used from the next job on
        log.info("Settings saved.")
        self._report_tools()
        self.poll_drives()

    # ------------------------------------------------------------------ closing
    def show_normal(self):
        if self._small is not None and self._small.isVisible():
            self._small.hide()
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def _check_update_when_done(self):
        """"Update and restart when everything is done": once no rip runs and the encode queue has
        nothing running or waiting, close, update and open again."""
        if getattr(self, "_restart_when_free", False) and not self._quitting and not self.jobs_running():
            self._restart_when_free = False         # encodes still waiting carry on after the restart
            QTimer.singleShot(0, self.restart_discrip)
            return
        after_rip = getattr(self, "_update_after_rip", False)
        if not (after_rip or getattr(self, "_update_when_done", False)) or self._quitting \
                or getattr(self, "_finishing_rip", False):
            return
        if self.busy() if after_rip else self._work_left():
            return
        self._update_when_done = self._update_after_rip = False
        log.info(f"{'The rip' if after_rip else 'Everything'} is done: DiscRip updates itself and opens again.")
        self._update_on_quit = True
        self._quitting = True
        QTimer.singleShot(0, self.close)

    def jobs_running(self) -> bool:
        return self.busy() or bool(self.worker and self.worker.busy)

    def closeEvent(self, event):
        update = self._self_update
        if self._quitting or (not self.jobs_running() and update is None):
            self.shutdown()
            event.accept()
            return
        if not self.jobs_running():                 # nothing running, a new DiscRip is ready
            box = QMessageBox(self)
            box.setWindowTitle("Close DiscRip")
            box.setText(f"{update.text()}\n\nUpdate and restart gets it now: DiscRip closes, updates "
                        "itself and opens again.")
            upd_btn = box.addButton("Update and restart", QMessageBox.AcceptRole)
            close_btn = box.addButton("Just close", QMessageBox.DestructiveRole)
            box.addButton("Keep open", QMessageBox.RejectRole)
            box.setDefaultButton(upd_btn)
            box.exec()
            clicked = box.clickedButton()
            if clicked is upd_btn:
                self._update_on_quit = True
                self.shutdown()
                event.accept()
            elif clicked is close_btn:
                self.shutdown()
                event.accept()
            else:
                event.ignore()
            return
        box = QMessageBox(self)
        box.setWindowTitle("DiscRip is busy")
        box.setText("A rip or encode is still running." + (f"\n\n{update.text()}" if update else ""))
        ripping = self.rip_thread is not None and self.rip_thread.is_alive()
        after_btn = box.addButton("Quit after this rip", QMessageBox.AcceptRole) if ripping else None
        done_upd_btn = box.addButton("Update and restart when everything is done", QMessageBox.AcceptRole) \
            if update else None
        tray_btn = box.addButton("Minimize to tray", QMessageBox.AcceptRole) if self.tray else None
        cancel_btn = box.addButton("Cancel jobs and quit", QMessageBox.DestructiveRole)
        cancel_upd_btn = box.addButton("Cancel jobs, update and restart", QMessageBox.DestructiveRole) \
            if update else None
        box.addButton("Keep open", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if after_btn is not None and clicked is after_btn:
            event.ignore()
            self._quit_after_rip = True
            log.info("DiscRip quits when this rip is done (waiting encodes stay in the queue).")
            return
        if done_upd_btn is not None and clicked is done_upd_btn:
            event.ignore()
            self._update_when_done, self._update_after_rip = True, False
            self._show_version()
            log.info("DiscRip updates itself and opens again when the rip and every encode in the queue are done.")
            return
        if tray_btn is not None and clicked is tray_btn:
            event.ignore()
            self.hide()
            self.notify("DiscRip", "Still working in the background.")
        elif clicked is not None and clicked in (cancel_btn, cancel_upd_btn):
            self._update_on_quit = clicked is cancel_upd_btn
            self.shutdown()
            event.accept()
        else:
            event.ignore()

    def quit_app(self):
        self._quitting = not self.jobs_running()
        self.close()

    def shutdown(self):
        """Cancel = kill child processes + restore MakeMKV settings; interrupted encodes resume next time."""
        self._quitting = True
        self.poll_timer.stop()
        self.queue_timer.stop()
        self.stop.set()
        if self.worker:
            self.worker.stop()
        proc.kill_all()
        deadline = time.monotonic() + 20
        for t in (self.scan_thread, self.rip_thread, self.worker):
            if t is not None and t.is_alive():
                t.join(max(0.1, deadline - time.monotonic()))
        if self._update_on_quit:                    # "Update and restart": everything has stopped now
            from discrip import selfupdate
            before = selfupdate.head_commit()
            ok, msg = selfupdate.apply()
            self.updated_from = before if ok else ""
            (log.info if ok else log.warning)("%s", msg)
            if not ok and self._auto_updating:      # nobody may be there to press OK
                self._note_not_updated(msg)
            elif not ok:
                QMessageBox.warning(self, "DiscRip wasn't updated", f"{msg}.\n\nDiscRip opens again as it was.")
            self.restart_after = True
        if self._opens_again and time.monotonic() - self._windows_ends > 120:       # you closed it, not Windows
            from discrip import power
            power.open_after_restart(False)
        self._keep_series_on(self.restart_after)
        self._save_window()
        log.removeHandler(self._log_handler)
        if self.tray:
            self.tray.hide()
        if hasattr(self, "_taskbar"):
            self._taskbar.show(int(self.winId()), 0)
        from PySide6.QtWidgets import QApplication
        QApplication.quit()

    WINDOW_FILE = "window.json"

    # A window that isn't full screen: below these widths the parts you can do without give their room to
    # the disc in the middle. The left pane (drives, queue, recent) is also in the drive list and the Encode
    # queue tab; Rip later is in the Disc menu; the CPU meter is just for show.
    # The smallest windows do without the disc's picture too.
    NARROW, NARROWER, STACK, TINY = 1280, 1200, 1100, 900

    def _boxes_width(self) -> int:
        """The width Ripping and Encoding need beside each other."""
        if not getattr(self, "_poster_boxes", None):
            return 0
        around = self._prog_box.layout().contentsMargins()
        return (sum(b.minimumSizeHint().width() for b in self._poster_boxes) + max(0, self._sides.spacing())
                + around.left() + around.right())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_width()

    def _fit_width(self):
        panes = getattr(self, "_studio_panes", None)
        if not panes:
            return
        w = self.width()
        from PySide6.QtWidgets import QBoxLayout, QStyle
        sides = getattr(self, "_sides", None)
        beside = self._boxes_fitted = self._boxes_width()   # what the middle needs: text is wider on some PCs
        room = w - 20 - 12 - self.PANES[2] - self.style().pixelMetric(QStyle.PM_ScrollBarExtent) - 4
        panes[0].setVisible(w >= self.NARROW and room - 12 - self.PANES[0] >= beside)
        self.disc_spin.setVisible(w >= self.TINY)
        if hasattr(self, "resizer"):
            self.resizer.fit_panes()
        self._show_need_drive()
        if sides is not None:
            want = QBoxLayout.TopToBottom if w < self.STACK or room < beside else QBoxLayout.LeftToRight
            if sides.direction() != want:
                sides.setDirection(want)
                self.set_poster_size(self.rip_poster.width())      # the boxes' heights are worked out again
        if hasattr(self, "studio_status"):
            self._place_version()
            self.small_btn.setText("Small window" if w >= self.NARROW else "Small")

    def _smallest(self, screen=None):
        """The smallest the window goes: never bigger than the screen it is on (a small screen, big text)."""
        from PySide6.QtGui import QGuiApplication
        screen = screen or QGuiApplication.primaryScreen()
        room = screen.availableGeometry() if screen is not None else None
        self.setMinimumSize(*((min(900, room.width()), min(560, room.height() - 40)) if room else (900, 560)))

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._still_on_top)
        handle = self.windowHandle()
        if handle is not None and not getattr(self, "_follows_screen", False):
            self._follows_screen = True
            handle.screenChanged.connect(lambda sc: QTimer.singleShot(0, lambda: self._fit_screen(sc)))
            self._fit_screen(handle.screen())

    def _fit_screen(self, screen):
        """On another screen (or opened on a smaller one than last time): never bigger than that screen."""
        if screen is None or self._quitting:
            return
        self._smallest(screen)
        if self.isMaximized() or self.isFullScreen() or self.isMinimized():
            return                                    # Windows gives it the screen's own size
        room, frame = screen.availableGeometry(), self.frameGeometry()
        extra_w, extra_h = frame.width() - self.width(), frame.height() - self.height()
        w, h = min(self.width(), room.width() - extra_w), min(self.height(), room.height() - extra_h)
        if (w, h) != (self.width(), self.height()):
            self.resize(w, h)
            self.move(max(room.left(), min(frame.left(), room.right() + 1 - w - extra_w)),
                      max(room.top(), min(frame.top(), room.bottom() + 1 - h - extra_h)))

    def _restore_window(self):
        """Open where it was last time: the same size, place and screen, maximized if it was. A screen that
        is gone (a laptop off its dock) puts the window back on the main screen at its normal size."""
        import base64
        try:
            data = json.loads((self.cfg.state_dir / self.WINDOW_FILE).read_text(encoding="utf-8"))
            geometry = base64.b64decode(data["geometry"])
        except (OSError, ValueError, KeyError, TypeError):
            return
        from PySide6.QtCore import QByteArray
        from PySide6.QtGui import QGuiApplication
        if not self.restoreGeometry(QByteArray(geometry)):
            return
        frame = self.frameGeometry()
        if not any(sc.availableGeometry().intersects(frame) for sc in QGuiApplication.screens()):
            self.resize(1440, 920)
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                self.move(screen.availableGeometry().topLeft())

    def open_window(self):
        """Show the window: as it was last time, or filling the screen the first time on a PC (the standard)."""
        if self._open_as_before():
            return
        if (self.cfg.state_dir / self.WINDOW_FILE).is_file():
            self.show()
        else:
            self.showMaximized()

    def _save_window(self):
        """The window's size and place, for next time."""
        import base64
        path = self.cfg.state_dir / self.WINDOW_FILE
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"geometry": base64.b64encode(bytes(self.saveGeometry())).decode()}),
                            encoding="utf-8")
        except OSError as exc:
            log.debug("Couldn't keep the window's size and place: %s", exc)
