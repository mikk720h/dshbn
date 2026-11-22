"""The main window: drive status, movie/series toggle, rip + encode progress, queue, series, log."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap, QRadialGradient
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QComboBox, QDialog, QGridLayout, QGroupBox,
                               QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMainWindow, QMenu, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QSystemTrayIcon,
                               QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from discrip import discplatform, makemkv, pipeline, proc, series, sounds
from discrip.config import Config, load_config
from discrip.gui.bridge import Bridge, GuiUI, QtLogHandler, Request
from discrip.gui.dialogs import (EpisodeReviewDialog, ExtraLanguageDialog, SettingsDialog, SubtitleCheckDialog, StartSessionDialog, TitlePickerDialog,
                                 TrackPickerDialog)
from discrip.jobqueue import DONE, FAILED, PENDING, RUNNING, EncodeQueue, EncodeWorker
from discrip.logsetup import log
from discrip.progress import fmt_duration
from discrip.tools import ToolNotFound, detect_tools
from discrip.watcher import watch_loop

STATUS_COLORS = {DONE: "#2e7d32", FAILED: "#c62828", RUNNING: "#1565c0", PENDING: "#555", "held": "#8d6e00"}


def disc_icon(size: int = 64) -> QIcon:
    """A small drawn disc, so no image files have to be shipped."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    g = QRadialGradient(size / 2, size / 2, size / 2)
    g.setColorAt(0.0, QColor("#e0e0e0"))
    g.setColorAt(0.5, QColor("#90caf9"))
    g.setColorAt(0.8, QColor("#ce93d8"))
    g.setColorAt(1.0, QColor("#80deea"))
    p.setBrush(g)
    p.setPen(QColor("#455a64"))
    p.drawEllipse(2, 2, size - 4, size - 4)
    p.setBrush(QColor("#fafafa"))
    hole = size // 5
    p.drawEllipse(size // 2 - hole // 2, size // 2 - hole // 2, hole, hole)
    p.end()
    return QIcon(pm)


class MainWindow(QMainWindow):
    def __init__(self, cfg: Config, start_encoder: bool = True):
        super().__init__()
        self.cfg = cfg
        self.bridge = Bridge()
        self.stop = threading.Event()             # cancels the current rip / watch loop
        self.rip_thread: threading.Thread | None = None
        self.watching = False
        self._polling = False
        self._quitting = False
        self.drives = []
        self.queue = EncodeQueue(cfg.state_dir / "queue.json")
        self.queue.recover()
        self.tools = detect_tools(cfg)
        self.worker: EncodeWorker | None = None

        self.setWindowTitle("DiscRip")
        self.setWindowIcon(disc_icon())
        self.resize(1000, 680)
        self._build_ui()
        self._build_tray()
        self._connect()
        self._log_handler = QtLogHandler(self.bridge)
        log.addHandler(self._log_handler)
        if log.getEffectiveLevel() > logging.INFO:   # the Log tab shows INFO and up
            log.setLevel(logging.INFO)

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.poll_drives)
        self.poll_timer.start(max(2, cfg.behavior.poll_interval_seconds) * 1000)
        self.queue_timer = QTimer(self)
        self.queue_timer.timeout.connect(self.refresh_queue)
        self.queue_timer.start(2000)
        QTimer.singleShot(0, self.poll_drives)
        self.refresh_queue()
        self.refresh_session()
        if start_encoder:
            self.start_encoder()
        self._report_tools()

    # ------------------------------------------------------------------ layout
    def _build_ui(self):
        central = QWidget()
        root = QVBoxLayout(central)

        top = QGroupBox("Disc")
        g = QGridLayout(top)
        self.drive_combo = QComboBox()
        self.drive_combo.setMinimumWidth(320)
        self.drive_status = QLabel("Looking for drives…")
        g.addWidget(QLabel("Drive:"), 0, 0)
        g.addWidget(self.drive_combo, 0, 1)
        g.addWidget(self.drive_status, 0, 2, 1, 3)
        g.addWidget(QLabel("Disc is a:"), 1, 0)
        modes = QHBoxLayout()
        self.mode_group = QButtonGroup(self)
        for i, (key, text) in enumerate((("auto", "Detect"), ("movie", "Movie"), ("series", "Series"))):
            rb = QRadioButton(text)
            rb.setProperty("mode", key)
            self.mode_group.addButton(rb, i)
            modes.addWidget(rb)
            if key == "auto":
                rb.setChecked(True)
        modes.addStretch()
        g.addLayout(modes, 1, 1)
        self.rip_btn = QPushButton("Rip disc")
        self.watch_btn = QPushButton("Watch")
        self.watch_btn.setCheckable(True)
        self.watch_btn.setToolTip("Keep going: rip every disc you insert, eject it, encode in the background")
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        g.addWidget(self.rip_btn, 1, 2)
        g.addWidget(self.watch_btn, 1, 3)
        g.addWidget(self.cancel_btn, 1, 4)
        # One-time extra language (e.g. a German disc): only for the next "Rip disc".
        self.extra_languages: list[str] = []
        g.addWidget(QLabel("Languages:"), 2, 0)
        self.lang_label = QLabel()
        self.lang_label.setTextFormat(Qt.RichText)
        g.addWidget(self.lang_label, 2, 1)
        self.extra_lang_btn = QPushButton("Extra language…")
        self.extra_lang_btn.setToolTip("Keep one more language (audio + subtitles) on the next rip only")
        g.addWidget(self.extra_lang_btn, 2, 2)
        self.clear_lang_btn = QPushButton("Clear")
        self.clear_lang_btn.setToolTip("Back to the languages from Settings")
        g.addWidget(self.clear_lang_btn, 2, 3)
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
        sb.addWidget(self.setup_settings_btn)
        sb.addWidget(self.setup_recheck_btn)
        sb.addStretch()
        sl.addLayout(sb)
        root.addWidget(self.setup_box)
        root.addWidget(top)
        self.help_label = QLabel("<b>How to rip:</b> put a disc in the drive, wait for <i>Disc inserted</i>, then "
                                 "press <b>Rip disc</b>. Encoding starts by itself and the finished file lands in "
                                 "your Movies (or TV) folder. <b>Watch</b> does this for every disc you insert.")
        self.help_label.setWordWrap(True)
        root.addWidget(self.help_label)

        prog = QGroupBox("Progress")
        pg = QGridLayout(prog)
        self.rip_label = QLabel("Ripping: idle")
        self.rip_bar = QProgressBar()
        self.enc_label = QLabel("Encoding: idle")
        self.enc_bar = QProgressBar()
        pg.addWidget(self.rip_label, 0, 0)
        pg.addWidget(self.rip_bar, 1, 0)
        pg.addWidget(self.enc_label, 2, 0)
        pg.addWidget(self.enc_bar, 3, 0)
        root.addWidget(prog)

        self.tabs = QTabWidget()
        # queue tab
        qw = QWidget()
        ql = QVBoxLayout(qw)
        self.queue_table = QTableWidget(0, 4)
        self.queue_table.setHorizontalHeaderLabels(["Status", "Name", "Destination", "Info"])
        self.queue_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.queue_table.verticalHeader().hide()
        hh = self.queue_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        ql.addWidget(self.queue_table)
        qb = QHBoxLayout()
        self.retry_btn = QPushButton("Retry failed")
        self.clear_failed_btn = QPushButton("Clear failed")
        self.clear_failed_btn.setToolTip("Remove failed encodes from the list (raw files that are left stay on disk)")
        self.clear_btn = QPushButton("Clear finished")
        self.rename_job_btn = QPushButton("Rename…")
        self.rename_job_btn.setToolTip("Change the file name of the selected encode")
        self.remove_job_btn = QPushButton("Remove")
        self.remove_job_btn.setToolTip("Remove the selected encode from the list (no files are deleted)")
        for b in (self.retry_btn, self.clear_failed_btn, self.clear_btn, self.rename_job_btn, self.remove_job_btn):
            qb.addWidget(b)
        self.queue_table.setContextMenuPolicy(Qt.CustomContextMenu)
        qb.addStretch()
        ql.addLayout(qb)
        self.tabs.addTab(qw, "Encode queue")
        # series tab
        sw = QWidget()
        sl = QVBoxLayout(sw)
        self.session_label = QLabel()
        self.session_label.setTextFormat(Qt.RichText)
        self.session_label.setAlignment(Qt.AlignTop)
        sl.addWidget(self.session_label, 1)
        sb = QHBoxLayout()
        self.start_session_btn = QPushButton("Start session…")
        self.end_session_btn = QPushButton("End session")
        self.rename_session_btn = QPushButton("Rename…")
        self.rename_session_btn.setToolTip("Change the show name or season of this session")
        self.review_btn = QPushButton("Review unattended discs…")
        for b in (self.start_session_btn, self.rename_session_btn, self.end_session_btn, self.review_btn):
            sb.addWidget(b)
        sb.addStretch()
        sl.addLayout(sb)
        self.tabs.addTab(sw, "Series")
        # log tab
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.tabs.addTab(self.log_view, "Log")
        root.addWidget(self.tabs, 1)
        self.setCentralWidget(central)

        menu = self.menuBar().addMenu("&File")
        act = QAction("Check &subtitles in a file…", self)
        act.triggered.connect(lambda: self.check_subtitles())
        menu.addAction(act)
        act = QAction("&Settings…", self)
        act.triggered.connect(self.open_settings)
        menu.addAction(act)
        act = QAction("&Quit", self)
        act.triggered.connect(self.quit_app)
        menu.addAction(act)

    def _build_tray(self):
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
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
        b.encode_progress.connect(self.on_encode_progress)
        b.queue_changed.connect(self.refresh_queue)
        b.request.connect(self.on_request)
        b.drives.connect(self.on_drives)
        b.rip_finished.connect(self.on_rip_finished)
        b.watch_finished.connect(self.on_watch_finished)
        b.notify.connect(self.notify)
        self.rip_btn.clicked.connect(self.start_rip)
        self.watch_btn.toggled.connect(self.toggle_watch)
        self.cancel_btn.clicked.connect(self.cancel)
        self.extra_lang_btn.clicked.connect(self.pick_extra_language)
        self.clear_lang_btn.clicked.connect(lambda: self.set_extra_languages([]))
        self.retry_btn.clicked.connect(lambda: (self.queue.retry_failed(), self.refresh_queue()))
        self.clear_btn.clicked.connect(lambda: (self.queue.clear_done(), self.refresh_queue()))
        self.clear_failed_btn.clicked.connect(self.clear_failed)
        self.rename_job_btn.clicked.connect(lambda: self.rename_job())
        self.remove_job_btn.clicked.connect(lambda: self.remove_job())
        self.queue_table.customContextMenuRequested.connect(self.queue_menu)
        self.queue_table.itemSelectionChanged.connect(self._update_queue_buttons)
        self.rename_session_btn.clicked.connect(self.rename_session)
        self.start_session_btn.clicked.connect(self.start_session)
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
        return (self.rip_thread is not None and self.rip_thread.is_alive()) or self.watching

    def _set_busy(self, busy: bool):
        missing = getattr(self, "setup_missing", [])
        why = "Finish setting up first: " + ", ".join(i.name for i in missing) if missing else ""
        self.rip_btn.setEnabled(not busy and not missing)
        self.rip_btn.setToolTip(why or "Rip the disc in the drive, then encode and file it")
        self.cancel_btn.setEnabled(busy)
        if not self.watching:
            self.watch_btn.setEnabled(not busy and not missing)
            self.watch_btn.setToolTip(why or "Keep going: rip every disc you insert, eject it, encode in the background")

    def _report_tools(self):
        """Refresh the setup checklist; Rip/Watch only work once everything required is there."""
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
        self.setup_label.setText("<br>".join(rows))
        self.setup_box.setVisible(bool(self.setup_missing))
        for i in self.setup_missing:
            log.warning("Setup: %s — %s", i.name, i.hint)
        self._set_busy(self.busy())

    def append_log(self, text: str, level: int):
        if level >= logging.ERROR:
            text = f"ERROR: {text}"
        elif level >= logging.WARNING:
            text = f"WARNING: {text}"
        self.log_view.appendPlainText(text)

    def notify(self, title: str, text: str):
        if self.tray:
            self.tray.showMessage(title, text, disc_icon(), 8000)

    # ------------------------------------------------------------------ drives
    def poll_drives(self):
        if self._polling or self.busy() or self.tools.makemkvcon is None:
            if self.tools.makemkvcon is None:
                self.drive_status.setText("makemkvcon not found (File → Settings)")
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
            return
        current = self.source
        self.drives = drives
        self.drive_combo.blockSignals(True)
        self.drive_combo.clear()
        for d in drives:
            self.drive_combo.addItem(f"{d.drive_name or 'Drive'} ({d.device or d.source})", d.source)
        idx = self.drive_combo.findData(current)
        self.drive_combo.setCurrentIndex(max(0, idx))
        self.drive_combo.blockSignals(False)
        d = next((d for d in drives if d.source == self.source), None)
        if not drives:
            self.drive_status.setText("No optical drive found")
        elif d and d.has_disc:
            self.drive_status.setText(f"<b>Disc inserted:</b> {d.disc_name or '(no label)'}")
        else:
            self.drive_status.setText("No disc")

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
        if self.extra_languages:
            extra = ", ".join(self.extra_languages)
            self.lang_label.setText(f"{always} <b style='color:#1565c0'>+ {extra}</b> (next rip only)")
        else:
            self.lang_label.setText(always)
        self.clear_lang_btn.setVisible(bool(self.extra_languages))

    def set_extra_languages(self, codes: list[str]):
        self.extra_languages = list(codes)
        self._show_languages()

    def pick_extra_language(self):
        dlg = ExtraLanguageDialog(self.cfg.languages.audio, self.extra_languages, self)
        if dlg.exec() == QDialog.Accepted:
            self.set_extra_languages(dlg.values() or [])

    def start_rip(self):
        if self.busy() or not self._ensure_tools("makemkvcon", "handbrake"):
            return
        self.stop.clear()
        ui = GuiUI(self.bridge, self.stop, interactive=True)
        opts = pipeline.RipOptions(source=self.source, mode=self.mode, extra_languages=list(self.extra_languages))
        cfg, tools, queue, bridge = self.cfg, self.tools, self.queue, self.bridge

        def run():
            result, error = None, None
            try:
                result = pipeline.rip_disc(cfg, tools, queue, opts, ui)
                if result.ripped and cfg.behavior.eject_when_done and opts.source.startswith(("disc:", "dev:")):
                    discplatform.eject(discplatform._drive_for(tools.makemkvcon, opts.source), opts.source)
            except BaseException as exc:  # noqa: BLE001 - reported in the GUI
                error = exc
            bridge.rip_finished.emit(result, error)

        self.rip_thread = threading.Thread(target=run, name="rip", daemon=True)
        self._set_busy(True)
        self.rip_label.setText("Scanning disc…")
        self.rip_bar.setRange(0, 0)  # busy indicator until the first progress
        self.rip_thread.start()

    def on_rip_progress(self, fraction: float, status: str):
        if self.rip_bar.maximum() == 0:
            self.rip_bar.setRange(0, 1000)
        self.rip_bar.setValue(int(fraction * 1000))
        self.rip_bar.setFormat(f"{fraction * 100:.1f}%  {status}")

    def on_rip_finished(self, result, error):
        self.rip_thread = None
        self.rip_bar.setRange(0, 1000)
        self._set_busy(False)
        self.refresh_queue()
        self.refresh_session()
        if error is not None:
            if self.stop.is_set():
                self.rip_label.setText("Ripping: cancelled")
                return
            self.rip_label.setText("Ripping: failed")
            sounds.disc_done(self.cfg, ok=False)
            log.error("%s", error)
            QMessageBox.warning(self, "Rip failed", str(error))
            return
        if result.skipped:
            self.rip_label.setText(f"Skipped: {result.skipped}")
            return
        self.rip_bar.setValue(1000)
        self.rip_label.setText(f"Ripped {len(result.ripped)} title(s) from {result.label}")
        if result.ripped:
            sounds.disc_done(self.cfg)
        if self.extra_languages and result.ripped:
            log.info("Extra language %s was for that disc only; back to %s.", ", ".join(self.extra_languages),
                     ", ".join(self.cfg.languages.audio))
            self.set_extra_languages([])           # one time: the next disc uses Settings again
        msg = "Rip done — insert the next disc." + (f" Flagged: {result.flagged}" if result.flagged else "")
        self.notify("DiscRip", msg)

    def toggle_watch(self, on: bool):
        if on:
            if self.busy() or not self._ensure_tools("makemkvcon", "handbrake"):
                self.watch_btn.setChecked(False)
                return
            self.stop.clear()
            self.watching = True
            self._set_busy(True)
            self.watch_btn.setText("Watching…")
            ui = GuiUI(self.bridge, self.stop, interactive=False)
            cfg, tools, queue, bridge, source, mode = self.cfg, self.tools, self.queue, self.bridge, self.source, self.mode

            def on_result(result, error):
                bridge.queue_changed.emit()
                if error is not None:
                    bridge.notify.emit("DiscRip", f"Disc failed: {error}")
                elif result and not result.skipped:
                    bridge.notify.emit("DiscRip", "Rip done — insert the next disc."
                                       + (f" Flagged: {result.flagged}" if result.flagged else ""))

            def run():
                try:
                    watch_loop(cfg, tools, queue, source, self.stop, ui=ui, mode=mode, on_result=on_result)
                except Exception as exc:  # noqa: BLE001
                    log.error("Watch stopped: %s", exc)
                bridge.watch_finished.emit()

            self.rip_thread = threading.Thread(target=run, name="watch", daemon=True)
            self.rip_thread.start()
            log.info("Watching %s — insert discs; Cancel stops.", source)
        elif self.watching:
            self.cancel()

    def on_watch_finished(self):
        self.watching = False
        self.rip_thread = None
        self.watch_btn.blockSignals(True)
        self.watch_btn.setChecked(False)
        self.watch_btn.blockSignals(False)
        self.watch_btn.setText("Watch")
        self.watch_btn.setEnabled(True)
        self._set_busy(False)
        self.rip_label.setText("Ripping: idle")
        self.refresh_session()

    def cancel(self):
        """Stop the rip/watch: kills makemkvcon; MakeMKV settings are restored by the rip thread."""
        self.stop.set()
        proc.terminate_matching("makemkvcon")   # encodes keep running; they're in the queue
        proc.terminate_matching("mkvmerge")     # cutting a title into episodes
        log.warning("Cancelling…")

    # ------------------------------------------------------------------ dialogs requested by the core
    def on_request(self, req: Request):
        self.show_normal()
        try:
            if req.kind == "titles":
                d = TitlePickerDialog(*req.args, parent=self)
                req.result = d.selected_ids() if d.exec() == QDialog.Accepted else None
            elif req.kind == "confirm":
                question, default = req.args
                r = QMessageBox.question(self, "DiscRip", question, QMessageBox.Yes | QMessageBox.No,
                                         QMessageBox.Yes if default else QMessageBox.No)
                req.result = r == QMessageBox.Yes
            elif req.kind == "text":
                question, default = req.args
                text, ok = QInputDialog.getText(self, "DiscRip", question, text=default)
                req.result = text if ok else None
            elif req.kind == "review":
                plans, show, naming, first, session = req.args
                d = EpisodeReviewDialog(plans, show, naming, first, session, parent=self)
                req.result = d.exec() == QDialog.Accepted
            elif req.kind == "tracks":
                d = TrackPickerDialog(*req.args, parent=self)
                req.result = d.selection() if d.exec() == QDialog.Accepted else None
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
                bridge.notify.emit("Encode finished", job.label)
            elif job.status == FAILED:
                bridge.notify.emit("Encode failed", f"{job.label}: {job.error[:120]}")

        self.worker = EncodeWorker(self.queue, self.cfg, self.tools, on_progress=progress, on_finished=finished)
        self.worker.start()

    def on_encode_progress(self, job_id, label, fraction, status, eta):
        self.enc_bar.setRange(0, 1000)
        self.enc_bar.setValue(int(fraction * 1000))
        self.enc_bar.setFormat(f"{fraction * 100:.1f}%")
        self.enc_label.setText(f"Encoding {label}  —  ETA {fmt_duration(eta)}" + (f"  ({status})" if status else ""))

    def selected_job(self):
        rows = {i.row() for i in self.queue_table.selectedIndexes()}
        if len(rows) != 1:
            return None
        item = self.queue_table.item(rows.pop(), 0)
        return self.queue.get(item.data(Qt.UserRole)) if item else None

    def _update_queue_buttons(self):
        job = self.selected_job()
        ok = job is not None and job.status != RUNNING
        self.rename_job_btn.setEnabled(ok)
        self.remove_job_btn.setEnabled(ok)
        self.clear_failed_btn.setEnabled(any(j.status == FAILED for j in self.queue.jobs))
        self.retry_btn.setEnabled(any(j.status == FAILED for j in self.queue.jobs))

    def queue_menu(self, pos):
        job = self.selected_job()
        if job is None:
            return
        menu = QMenu(self)
        ren = menu.addAction("Rename…")
        rem = menu.addAction("Remove from list")
        retry = menu.addAction("Retry") if job.status == FAILED else None
        subs = menu.addAction("Check subtitles…")
        subs.setEnabled(job.status != RUNNING and (Path(job.src).is_file() or Path(job.dst).is_file()))
        for a in (ren, rem):
            a.setEnabled(job.status != RUNNING)
        chosen = menu.exec(self.queue_table.viewport().mapToGlobal(pos))
        if chosen is ren:
            self.rename_job(job)
        elif chosen is rem:
            self.remove_job(job)
        elif chosen is subs:
            self.check_subtitles(job)
        elif retry is not None and chosen is retry:
            self.queue.update(job, status=PENDING, error="")
            self.refresh_queue()

    # ------------------------------------------------------------------ check subtitles
    def check_subtitles(self, job=None):
        """Open the subtitle check for a queue entry (its waiting rip, or its finished file) or for a
        file picked by hand. Reading the tracks runs in the background."""
        from PySide6.QtWidgets import QFileDialog
        from discrip.jobqueue import HELD
        if job is not None and job.status in (PENDING, HELD) and Path(job.src).is_file():
            path, mode = Path(job.src), "queue"
        elif job is not None and Path(job.dst).is_file():
            path, mode = Path(job.dst), "file"
        else:
            start = str(self.cfg.paths.series_dir or self.cfg.paths.output_dir)
            name, _ = QFileDialog.getOpenFileName(self, "Check subtitles in…", start, "Matroska video (*.mkv)")
            if not name:
                return
            path, mode = Path(name), "file"
        tools = self.tools
        self._background(f"Reading the subtitles of {path.name}…", lambda: self._read_subtitles(tools, path),
                         lambda result: self._show_subtitles(path, mode, job, result))

    @staticmethod
    def _read_subtitles(tools, path):
        from discrip import subcheck
        reports = subcheck.check_file(tools.mkvmerge, path)
        moments = subcheck.sample_moments(reports)
        for r in reports:                       # decode the sample pictures here, not in the window
            for t in moments:
                e = subcheck.shown_at(r, t)
                if e is not None:
                    e.render()
        return reports, moments

    def _show_subtitles(self, path, mode, job, result):
        if isinstance(result, Exception):
            QMessageBox.warning(self, "Check subtitles", str(result))
            return
        reports, moments = result
        if not reports:
            QMessageBox.information(self, "Check subtitles", f"{path.name} has no subtitle tracks.")
            return
        dlg = SubtitleCheckDialog(path, reports, moments, mode, self)
        if dlg.exec() != QDialog.Accepted:
            return
        picks = dlg.picks()
        if mode == "queue":
            n = pipeline.use_subtitles_for_disc(self.cfg, self.queue, job, picks)
            self.refresh_queue()
            QMessageBox.information(self, "Check subtitles",
                                    f"Subtitle {', '.join(map(str, picks))} will be kept in {n} waiting encode(s)"
                                    + (" and on later discs of this show." if job.kind != "movie" else "."))
            return
        if len(picks) == len(reports):
            return                                  # everything ticked: nothing to remove
        from discrip import subcheck
        tools = self.tools
        self._background(f"Removing the other subtitle tracks from {path.name}…",
                         lambda: subcheck.keep_subtitles(tools.mkvmerge, path, picks),
                         lambda r: QMessageBox.warning(self, "Check subtitles", str(r)) if isinstance(r, Exception)
                         else QMessageBox.information(self, "Check subtitles",
                                                      f"{path.name} now keeps subtitle {', '.join(map(str, picks))}."))

    def _background(self, text, work, done):
        """Run work() in a thread while a busy indicator shows; then done(result or exception)."""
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

    def remove_job(self, job=None):
        job = job or self.selected_job()
        if job is not None and self.queue.remove(job):
            log.info("Removed %s from the queue (files are left as they are).", job.label)
        self.refresh_queue()

    def clear_failed(self):
        n = self.queue.clear_failed()
        log.info("Removed %d failed encode(s) from the list.", n)
        self.refresh_queue()

    def refresh_queue(self):
        jobs = list(self.queue.jobs)
        self.queue_table.setRowCount(len(jobs))
        for r, j in enumerate(jobs):
            info = j.error if j.status == FAILED else (j.flag or ("naming waits for review" if j.review else ""))
            for c, v in enumerate((j.status, j.label, j.dst, info)):
                it = QTableWidgetItem(v)
                if c == 0:
                    it.setForeground(QColor(STATUS_COLORS.get(j.status, "#000")))
                    it.setData(Qt.UserRole, j.id)
                self.queue_table.setItem(r, c, it)
        self._update_queue_buttons()
        if not any(j.status == RUNNING for j in jobs):
            pending = sum(j.status == PENDING for j in jobs)
            self.enc_label.setText(f"Encoding: idle" + (f" ({pending} waiting)" if pending else ""))
            if self.enc_bar.value() >= 1000 or not pending:
                self.enc_bar.setValue(0)
                self.enc_bar.setFormat("")
        # last: while a disc rips, say why encoding stands still
        if self.queue.is_ripping and not self.cfg.behavior.encode_while_ripping:
            current = self.worker.current if self.worker else None
            if current is not None:
                self.enc_label.setText(f"Encoding {current.label}  —  paused while the disc rips")
            elif any(j.status == PENDING for j in jobs):
                self.enc_label.setText("Encoding starts when the disc is ripped")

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
            self.review_btn.setEnabled(False)
            return
        rows = "".join(f"<tr><td>{d.get('when', '')}</td><td>{d.get('label', k)}</td><td>"
                       f"{', '.join(f'E{e:02d}' for e in d.get('episodes', [])) or '–'}</td></tr>"
                       for k, d in s.discs.items())
        pending = f"<p><b>{len(s.pending_review)} disc(s) wait for review.</b></p>" if s.pending_review else ""
        self.session_label.setText(
            f"<h3>{s.show} — season {s.season}</h3><p>Next disc starts at episode <b>{s.next_episode}</b>.</p>"
            f"{pending}<table cellspacing=6><tr><th align=left>When</th><th align=left>Disc</th>"
            f"<th align=left>Episodes</th></tr>{rows}</table>")
        self.end_session_btn.setEnabled(True)
        self.rename_session_btn.setEnabled(True)
        self.review_btn.setEnabled(bool(s.pending_review))

    def start_session(self):
        d = StartSessionDialog(self)
        if d.exec() != QDialog.Accepted:
            return
        show, season, episode, year = d.values()
        if not show:
            return
        s = self._store().start(show, season, episode, year)
        if self.cfg.tmdb.api_key:
            series.tmdb_fill_titles(s, self.cfg.tmdb.api_key)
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
        self._store().end()
        self.mode_group.button(0).setChecked(True)
        self.refresh_session()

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
                                                e.get("kind", "episode"), "unattended rip"))
            dlg = EpisodeReviewDialog(plans, s.show, self.cfg.series.naming, series.first_number(plans, 1), s, self)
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

    def open_settings(self):
        if self.cfg.source is None:
            return
        if SettingsDialog(self.cfg.source, self).exec() != QDialog.Accepted:
            return
        try:
            cfg, warnings = load_config(self.cfg.source)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Settings", str(exc))
            return
        for w in warnings:
            log.warning("config: %s", w)
        self.cfg = cfg
        self.tools = detect_tools(cfg)
        self.set_extra_languages([c for c in self.extra_languages if c not in cfg.languages.audio])
        if self.worker:
            self.worker.cfg, self.worker.tools = cfg, self.tools   # used from the next job on
        log.info("Settings saved.")
        self._report_tools()
        self.poll_drives()

    # ------------------------------------------------------------------ closing
    def show_normal(self):
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def jobs_running(self) -> bool:
        return self.busy() or bool(self.worker and self.worker.current)

    def closeEvent(self, event):
        if self._quitting or not self.jobs_running():
            self.shutdown()
            event.accept()
            return
        box = QMessageBox(self)
        box.setWindowTitle("DiscRip is busy")
        box.setText("A rip or encode is still running.")
        tray_btn = box.addButton("Minimize to tray", QMessageBox.AcceptRole) if self.tray else None
        cancel_btn = box.addButton("Cancel jobs and quit", QMessageBox.DestructiveRole)
        box.addButton("Keep open", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if tray_btn is not None and clicked is tray_btn:
            event.ignore()
            self.hide()
            self.notify("DiscRip", "Still working in the background.")
        elif clicked is cancel_btn:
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
        for t in (self.rip_thread, self.worker):
            if t is not None and t.is_alive():
                t.join(max(0.1, deadline - time.monotonic()))
        log.removeHandler(self._log_handler)
        if self.tray:
            self.tray.hide()
        from PySide6.QtWidgets import QApplication
        QApplication.quit()
