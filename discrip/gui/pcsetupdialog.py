"""The "Set up this PC" window: install or update the programs, and load DiscRip's HandBrake presets
fitted to this PC's graphics card."""

from __future__ import annotations

import queue
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
                               QPushButton, QVBoxLayout)

from discrip import pcsetup, translator, vlcbluray
from discrip.config import Config, handbrake_gui_presets
from discrip.logsetup import log
from discrip.tomledit import update_toml

ROLES = ("preset_name", "dvd_preset_name", "series_preset_name")


def config_changes(bundle: dict) -> dict:
    """Settings that make DiscRip use the presets just loaded into HandBrake."""
    roles = (bundle.get("DiscRip") or {}).get("roles") or {}
    hb = {k: roles[k] for k in ROLES if roles.get(k)}
    if not hb:
        return {}
    hb["preset_file"] = ""                      # HandBrake's own presets, where they were loaded
    hb["output_ext"] = "auto"                   # each preset's own file type (the DVD preset makes .mp4)
    if "dvd_preset_name" in hb:
        hb["dvd_preset_file"] = ""
    if "series_preset_name" in hb:
        hb["series_preset_file"] = ""
    return {"handbrake": hb}


class SetupPcDialog(QDialog):
    def __init__(self, cfg: Config, handbrake_cmd: list[str] | None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Set up this PC")
        self.cfg = cfg
        self.handbrake_cmd = handbrake_cmd
        self.bundle = pcsetup.read_bundle()
        self.changed_settings = False
        self.changed = False                    # something is new on this PC: Restart DiscRip shows up
        self.restart_wanted = False
        self._lines: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None

        lay = QVBoxLayout(self)
        intro = QLabel("Installs or updates the programs DiscRip uses, and loads the HandBrake presets that "
                       "come with DiscRip, changed to use this PC's graphics card. Untick what you don't want.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        has_winget = pcsetup.winget() is not None
        self.boxes: list[tuple[QCheckBox, pcsetup.Program]] = []
        for p in pcsetup.PROGRAMS:
            text = f"{p.name}: {p.why}"
            if p.careful:
                text += " (off to begin with: a new MakeMKV may be a big jump DiscRip hasn't been tried with)"
            b = QCheckBox(text)
            b.setChecked(has_winget and not p.careful)
            b.setEnabled(has_winget)
            lay.addWidget(b)
            self.boxes.append((b, p))
        if not has_winget:
            note = QLabel("Installing programs needs winget, which comes with Windows 10 and 11 "
                          "(\"App Installer\" in the Microsoft Store). It wasn't found here.")
            note.setWordWrap(True)
            lay.addWidget(note)

        names = [p.get("PresetName") for p in pcsetup._walk((self.bundle or {}).get("PresetList", []))]
        self.preset_box = QCheckBox("Load the presets " + ", ".join(f'"{n}"' for n in names) +
                                    " and fit them to this PC's graphics card" if names else
                                    "Load presets (this copy of DiscRip has none yet)")
        self.preset_box.setChecked(bool(names))
        self.preset_box.setEnabled(bool(names))
        lay.addWidget(self.preset_box)
        self.vlc_box = QCheckBox("Let VLC play Blu-ray discs, also with DiscRip closed (Windows asks for your permission)")
        self.vlc_box.setToolTip("Copies a file that comes with MakeMKV into VLC's folder. Playing works as long as "
                                "MakeMKV does: with your key, or in its free period.")
        self.vlc_box.setChecked(pcsetup.IS_WINDOWS)
        self.vlc_box.setEnabled(pcsetup.IS_WINDOWS)
        lay.addWidget(self.vlc_box)

        have = translator.find(cfg)
        self.translator_folder = have or translator.new_folder(cfg)
        self.translator_box = QCheckBox()
        self.translator_box.setToolTip("When a computer has to translate subtitles, this PC does it instead of Google. It makes "
                                       "fewer mistakes, is free, and needs no key and no internet. If this PC can't do it, "
                                       "Google does. Delete the folder to remove it.")
        self.translator_box.setEnabled(pcsetup.IS_WINDOWS)
        self.folder_btn = QPushButton("Folder…")
        self.folder_btn.clicked.connect(self.pick_folder)
        self.folder_btn.setVisible(pcsetup.IS_WINDOWS and have is None)
        at = QHBoxLayout()
        at.addWidget(self.translator_box, 1)
        at.addWidget(self.folder_btn)
        lay.addLayout(at)
        self._name_translator(have is not None)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMinimumHeight(160)
        lay.addWidget(self.log_box)

        row = QHBoxLayout()
        self.save_btn = QPushButton("Save this PC's presets for other PCs…")
        self.save_btn.setToolTip("Copies the presets DiscRip uses here into DiscRip's own folder. Once that "
                                 "is on GitHub, every PC that downloads DiscRip gets them.")
        self.save_btn.clicked.connect(self.save_presets)
        self.save_btn.setVisible(not getattr(sys, "frozen", False))
        row.addWidget(self.save_btn)
        row.addStretch(1)
        self.start_btn = QPushButton("Start")
        self.start_btn.setDefault(True)
        self.start_btn.clicked.connect(self.start)
        self.restart_btn = QPushButton("Restart DiscRip")
        self.restart_btn.setToolTip("Close DiscRip and open it again, so it uses what was just changed")
        self.restart_btn.clicked.connect(self.restart)
        self.restart_btn.setVisible(False)          # only once something was changed
        self.close_btn = QPushButton("Close")
        self.close_btn.clicked.connect(self.accept)
        row.addWidget(self.restart_btn)
        row.addWidget(self.start_btn)
        row.addWidget(self.close_btn)
        lay.addLayout(row)
        self.resize(640, 480)

    def _name_translator(self, have: bool):
        self.translator_box.setText(f"Translate subtitles on this PC, with the translator in {self.translator_folder}" if have else
                                    "Translate subtitles on this PC: about 11 GB, for a graphics card with 12 GB of memory or "
                                    f"more\n({self.translator_folder})")
        self.translator_box.setChecked(have and self.cfg.translate.engine == "local")

    def pick_folder(self):
        name = QFileDialog.getExistingDirectory(self, "Where should the translator go?", str(self.translator_folder.parent))
        if name:
            self.translator_folder = Path(name) if translator.ready(Path(name)) else Path(name) / translator.NAME
            self._name_translator(False)
            self.translator_box.setChecked(True)

    # ------------------------------------------------------------------ the work, in the background
    def chosen(self) -> list[pcsetup.Program]:
        return [p for b, p in self.boxes if b.isChecked()]

    def start(self):
        progs, presets, vlc = self.chosen(), self.preset_box.isChecked(), self.vlc_box.isChecked()
        local = self.translator_box.isChecked()
        if not progs and not presets and not vlc and not local:
            return
        if presets and pcsetup.handbrake_window_open():
            QMessageBox.information(self, "Set up this PC", "Close the HandBrake window first: it saves its "
                                    "presets when it closes and would undo the new ones.")
            return
        self.start_btn.setEnabled(False)
        self.restart_btn.setEnabled(False)
        self.close_btn.setEnabled(False)
        self._thread = threading.Thread(target=self._work, args=(progs, presets, vlc, local), name="pcsetup", daemon=True)
        self._thread.start()
        QTimer.singleShot(200, self._poll)

    def _say(self, text: str):
        log.info("Set up this PC: %s", text)
        self._lines.put(text)

    def _work(self, progs, presets, vlc=False, local=False):
        bad = 0
        for p in progs:
            self._say(f"{p.name}: installing or updating…")
            ok, line = pcsetup.install(p)
            bad += not ok
            self.changed |= ok and not line.endswith(pcsetup.NEWEST)
            self._say(("✓ " if ok else "✗ ") + line)
        if presets:
            bad += not self._load_presets()
        if vlc:                                     # last: VLC and MakeMKV may just have been installed or updated
            ok, line = self._vlc_blu_ray()
            bad += not ok
            self.changed |= ok and not line.endswith(vlcbluray.ALREADY)
            self._say(("✓ " if ok else "✗ ") + line)
        if local:
            ok, line = translator.install(self.translator_folder, self._say)
            bad += not ok
            self.changed |= ok and not line.endswith(pcsetup.NEWEST)
            self._say(("✓ " if ok else "✗ ") + line)
            if ok and self.cfg.source:
                self._save({"translate": {"engine": "local", "folder": str(self.translator_folder)}})
        self._lines.put(None if not bad else False)

    def _save(self, changes: dict) -> None:
        """These settings into config.toml."""
        path = Path(self.cfg.source)
        old = path.read_text(encoding="utf-8")
        new = update_toml(old, changes)
        if new != old:
            path.write_text(new, encoding="utf-8")
            self.changed = True
        self.changed_settings = True

    def _handbrake(self) -> list[str] | None:
        if self.handbrake_cmd:
            return self.handbrake_cmd
        from discrip.tools import find_optional
        t = find_optional("handbrake")              # just installed: found in winget's folder
        return list(t.argv) if t else None

    def _vlc_blu_ray(self) -> tuple[bool, str]:
        from discrip.tools import find_optional
        from discrip.vlcplay import find_vlc
        paths = getattr(self.cfg, "paths", None)
        mk = find_optional("makemkvcon", getattr(paths, "makemkvcon", "") or "") or find_optional("makemkvcon")
        vlc = find_vlc()
        return vlcbluray.set_up(Path(mk.argv[0]) if mk else None, Path(vlc) if vlc else None)

    def _load_presets(self) -> bool:
        hb = self._handbrake()
        if not hb:
            self._say("✗ Presets: HandBrakeCLI isn't installed, so I can't see which graphics card it can use.")
            return False
        from discrip.proc import Blocked
        try:
            available = pcsetup.available_encoders(hb)
            why = "" if available else "HandBrakeCLI didn't say which graphics card it can use"
        except Blocked as exc:
            available, why = set(), str(exc)
        if not available:                         # never guess: that would undo presets that fit this PC
            self._say(f"✗ Presets: {why}. Your presets were not changed.")
            return False
        cards = sorted({pcsetup.VENDOR_NAMES[v] for v in pcsetup.VENDOR_ORDER
                        if any(e.startswith(v + "_") for e in available)})
        self._say("Graphics encoders on this PC: " + (", ".join(cards) if cards else "none (the processor encodes)"))
        store = handbrake_gui_presets() or self._default_store()
        before = pcsetup.read_bundle(store)
        try:
            lines, backup = pcsetup.load_into_handbrake(self.bundle, store, available)
        except (OSError, ValueError) as exc:
            self._say(f"✗ Presets: couldn't write {store} ({exc})")
            return False
        self.changed |= pcsetup.read_bundle(store) != before
        for ln in lines:
            self._say("✓ " + ln)
        if backup:
            self._say(f"Your old presets are kept in {backup}")
        changes = config_changes(self.bundle)
        if changes and self.cfg.source:
            self._save(changes)
            self._say("✓ DiscRip now uses these presets (Settings → HandBrake).")
        return True

    @staticmethod
    def _default_store() -> Path:
        import os
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "HandBrake" / "presets.json"

    def _poll(self):
        while True:
            try:
                line = self._lines.get_nowait()
            except queue.Empty:
                break
            if line is None or line is False:
                self._finished(ok=line is None)
                self.close_btn.setEnabled(True)
                return
            self.log_box.appendPlainText(line)
        QTimer.singleShot(200, self._poll)

    def _finished(self, ok: bool):
        text = "All done." if ok else "Done, but something didn't work (✗ above)."
        if self.changed:
            text += " Press Restart DiscRip to use what was changed."
        elif ok:
            text += " Nothing had to be changed."
        self.log_box.appendPlainText("\n" + text)
        self.restart_btn.setVisible(self.changed)
        self.restart_btn.setEnabled(True)
        self.start_btn.setEnabled(True)

    def restart(self):
        self.restart_wanted = True
        self.accept()

    def reject(self):
        if self._thread and self._thread.is_alive():
            return                                     # wait for winget to finish
        super().reject()

    # ------------------------------------------------------------------ the main PC: share its presets
    def save_presets(self):
        hb = self.cfg.handbrake
        roles = {"preset_name": hb.preset_name, "dvd_preset_name": hb.dvd_preset_name,
                 "series_preset_name": hb.series_preset_name}
        store = hb.preset_file or handbrake_gui_presets()
        if not store or not Path(store).is_file() or not any(roles.values()):
            QMessageBox.warning(self, "Set up this PC", "Choose your presets in Settings → HandBrake first.")
            return
        try:
            bundle = pcsetup.make_bundle(Path(store), roles)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Set up this PC", str(exc))
            return
        import json
        dest = pcsetup.bundled_presets_file()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        self.bundle = bundle
        self.preset_box.setText(f"Load the presets {', '.join(repr(p['PresetName']) for p in bundle['PresetList'])} "
                                "and fit them to this PC's graphics card")
        self.preset_box.setEnabled(True)
        names = ", ".join(f'"{p["PresetName"]}"' for p in bundle["PresetList"])
        self.log_box.appendPlainText(f"✓ Saved {names} to {dest}. They reach other PCs once this file is "
                                     "on GitHub.")
