"""What still has to be set up before ripping works (shown by the GUI, and by `discrip check`)."""

from __future__ import annotations

import platform
import re
from dataclasses import dataclass

from discrip.config import Config
from discrip.handbrake import HandBrakeError, load_preset
from discrip.tools import Toolset

IS_WINDOWS = platform.system() == "Windows"


@dataclass
class SetupItem:
    name: str
    ok: bool
    required: bool
    hint: str        # what to do when not ok


def _windows_path(p) -> bool:
    return not IS_WINDOWS and bool(re.search(r"(^|/)[A-Za-z]:(/|$)", str(p).replace("\\", "/")))


def setup_items(cfg: Config, tools: Toolset) -> list[SetupItem]:
    items = [
        SetupItem("MakeMKV", tools.makemkvcon is not None, True,
                  "Install MakeMKV (makemkv.com; on Linux the makemkv-bin + makemkv-oss packages)."),
        SetupItem("HandBrakeCLI", tools.handbrake is not None, True,
                  "Install HandBrakeCLI: Windows — the separate 'Command Line Version' from handbrake.fr; "
                  "Linux — the handbrake-cli package or the HandBrake Flatpak."),
    ]
    preset_ok, hint = False, ""
    if cfg.handbrake.preset_file is None or not cfg.handbrake.preset_file.is_file():
        hint = ("Export your preset in HandBrake (Presets → Export), then pick the file in "
                "Settings → HandBrake.")
    else:
        try:
            load_preset(cfg.handbrake.preset_file, cfg.handbrake.preset_name)
            preset_ok = True
        except HandBrakeError as exc:
            hint = f"{exc} — set the preset name in Settings → HandBrake."
    items.append(SetupItem("Your HandBrake preset", preset_ok, True, hint))
    bad = [p for p in (cfg.paths.rip_dir, cfg.paths.output_dir, cfg.paths.series_dir) if _windows_path(p)]
    items.append(SetupItem("Folders for rips, movies and series", not bad, True,
                           "Choose the folders in Settings → Folders (they still point at Windows drives)."))
    items.append(SetupItem("mkvmerge or ffprobe (optional)", bool(tools.mkvmerge or tools.ffprobe), False,
                           "Optional: install MKVToolNix or FFmpeg so every rip and encode is checked."))
    return items


def missing_required(items: list[SetupItem]) -> list[SetupItem]:
    return [i for i in items if i.required and not i.ok]
