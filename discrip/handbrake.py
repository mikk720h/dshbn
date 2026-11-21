"""HandBrakeCLI with the user's own exported preset. No encoder settings are hardcoded here."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from discrip import proc
from discrip.config import LanguagesConfig
from discrip.logsetup import log
from discrip.naming import long_path
from discrip.progress import ProgressBar
from discrip.tools import Tool

ProgressCallback = Callable[[float, str, float | None], None]  # (fraction, status, eta seconds)

PROGRESS_RE = re.compile(
    r"Encoding: task (\d+) of (\d+), ([\d.]+) %"
    r"(?: \(([\d.]+) fps, avg ([\d.]+) fps, ETA (\d+)h(\d+)m(\d+)s\))?"
)
_FORMAT_EXT = {"av_mkv": "mkv", "av_mp4": "mp4", "av_webm": "webm"}


class HandBrakeError(Exception):
    pass


# --------------------------------------------------------------------------- preset

def _walk(presets: list) -> list[dict]:
    out = []
    for p in presets or []:
        if not isinstance(p, dict):
            continue
        # HandBrake writes "ChildrenArray": [] on ordinary presets too: only real folders recurse.
        if p.get("Folder") or p.get("ChildrenArray"):
            out.extend(_walk(p.get("ChildrenArray", [])))
        else:
            out.append(p)
    return out


def load_preset(path: Path, name: str) -> dict:
    """Find preset `name` in an exported HandBrake preset JSON file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise HandBrakeError(f"Preset file not found: {path}\nExport it from the HandBrake GUI: "
                             f"Presets -> Export, and set [handbrake] preset_file.") from None
    except (OSError, ValueError) as exc:
        raise HandBrakeError(f"Can't read preset file {path}: {exc}") from None
    presets = _walk(data.get("PresetList", []) if isinstance(data, dict) else data)
    for p in presets:
        if p.get("PresetName") == name:
            return p
    names = ", ".join(repr(p.get("PresetName")) for p in presets) or "none"
    raise HandBrakeError(f"Preset {name!r} not found in {path}. Presets in that file: {names}")


@dataclass
class PresetCheck:
    problems: list[str] = field(default_factory=list)   # would lose/garble wanted tracks -> override
    notes: list[str] = field(default_factory=list)      # informational

    @property
    def needs_override(self) -> bool:
        return bool(self.problems)


def _missing(lang_list, wanted: list[str]) -> list[str]:
    lst = [str(x).lower() for x in (lang_list or [])]
    if not lst or "any" in lst:
        return []  # "Any" language: everything MakeMKV kept stays
    return [w for w in wanted if w not in lst]


def check_preset(preset: dict, langs: LanguagesConfig, output_ext: str = "mkv") -> PresetCheck:
    c = PresetCheck()
    a_beh = preset.get("AudioTrackSelectionBehavior", "first")
    a_missing = _missing(preset.get("AudioLanguageList"), langs.audio)
    if a_beh != "all":
        c.problems.append(f'AudioTrackSelectionBehavior is "{a_beh}", not "all" (only some audio tracks would be kept)')
    if a_missing:
        c.problems.append(f"AudioLanguageList {preset.get('AudioLanguageList')} lacks {', '.join(a_missing)}")
    if langs.subtitles:
        s_beh = preset.get("SubtitleTrackSelectionBehavior", "none")
        s_missing = _missing(preset.get("SubtitleLanguageList"), langs.subtitles)
        if s_beh != "all":
            c.problems.append(f'SubtitleTrackSelectionBehavior is "{s_beh}", not "all"')
        if s_missing:
            c.problems.append(f"SubtitleLanguageList {preset.get('SubtitleLanguageList')} lacks {', '.join(s_missing)}")
    if langs.keep_untagged:
        lst = [str(x).lower() for x in (preset.get("AudioLanguageList") or [])]
        if lst and "any" not in lst and "und" not in lst:
            c.notes.append("keep_untagged = true, but AudioLanguageList has no 'und': HandBrake will drop audio "
                           "tracks without a language tag")
    burn = preset.get("SubtitleBurnBehavior", "none")
    if burn not in ("none", None):
        c.notes.append(f'SubtitleBurnBehavior is "{burn}": a subtitle may be burned into the picture '
                       f"(set Burn-In Behaviour to None in the preset)")
    fmt = preset.get("FileFormat")
    if fmt in _FORMAT_EXT and _FORMAT_EXT[fmt] != output_ext:
        c.notes.append(f"preset container is {fmt} but output_ext is {output_ext!r}")
    if output_ext in ("mp4", "m4v") and langs.subtitles:
        c.notes.append("MP4 can't hold Blu-ray (PGS) subtitles; use output_ext = \"mkv\" to keep them")
    return c


def language_args(langs: LanguagesConfig) -> list[str]:
    """--audio-lang-list dan,eng --all-audio --subtitle-lang-list dan,eng --all-subtitles"""
    extra = ["und"] if langs.keep_untagged else []
    args = ["--audio-lang-list", ",".join(langs.audio + extra), "--all-audio"]
    if langs.subtitles:
        args += ["--subtitle-lang-list", ",".join(langs.subtitles + extra), "--all-subtitles"]
    return args


def build_command(tool: Tool, preset_file: Path, preset_name: str, src: Path, dst: Path,
                  extra: list[str] | None = None) -> list[str]:
    return tool.cmd("--preset-import-file", preset_file, "-Z", preset_name, "-i", src, "-o", dst, *(extra or []))


# --------------------------------------------------------------------------- progress

@dataclass
class EncodeProgress:
    fraction: float = 0.0
    eta: float | None = None
    fps: float | None = None
    task: int = 1
    tasks: int = 1

    def feed(self, line: str) -> bool:
        m = PROGRESS_RE.search(line)
        if not m:
            return False
        self.task, self.tasks = int(m.group(1)), max(1, int(m.group(2)))
        pct = float(m.group(3)) / 100
        self.fraction = min(1.0, ((self.task - 1) + pct) / self.tasks)
        if m.group(4):
            self.fps = float(m.group(5))
            task_eta = int(m.group(6)) * 3600 + int(m.group(7)) * 60 + int(m.group(8))
            # remaining passes take about as long as this one
            per_task = task_eta / max(1e-6, 1 - pct) if pct < 1 else 0
            self.eta = task_eta + per_task * (self.tasks - self.task)
        return True

    @property
    def status(self) -> str:
        parts = []
        if self.tasks > 1:
            parts.append(f"pass {self.task}/{self.tasks}")
        if self.fps:
            parts.append(f"{self.fps:.0f} fps")
        return ", ".join(parts)


# --------------------------------------------------------------------------- encode

def prepare(preset_file: Path, preset_name: str, langs: LanguagesConfig, output_ext: str,
            force_override: bool) -> list[str]:
    """Validate the preset; return the extra CLI args (language override) to use."""
    preset = load_preset(preset_file, preset_name)
    check = check_preset(preset, langs, output_ext)
    for n in check.notes:
        log.warning("HandBrake preset %r: %s", preset_name, n)
    if check.needs_override:
        for p in check.problems:
            log.warning("HandBrake preset %r: %s", preset_name, p)
        log.warning("Adding language options on the command line so Danish/English tracks are kept. "
                    "Fix the preset (Audio/Subtitles -> Selection Behavior: All matching selected languages) "
                    "and re-export it to silence this.")
    if check.needs_override or force_override:
        return language_args(langs)
    return []


def encode(tool: Tool, preset_file: Path, preset_name: str, src: Path, dst: Path,
           extra: list[str] | None = None, on_progress: ProgressCallback | None = None) -> Path:
    """Encode src -> dst. Writes to '<name>.incomplete.<ext>' first and renames on success."""
    dst = long_path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f"{dst.stem}.incomplete{dst.suffix}")
    tmp.unlink(missing_ok=True)
    state = EncodeProgress()
    bar = None if on_progress else ProgressBar(f"Encoding {src.name[:30]}")
    errors: list[str] = []

    def on_line(line: str) -> None:
        if state.feed(line):
            if on_progress:
                on_progress(state.fraction, state.status, state.eta)
            else:
                bar.update(state.fraction, state.status, state.eta)
            return
        low = line.lower()
        if "error" in low or "invalid" in low or "failed" in low or "no title found" in low:
            errors.append(line.strip())
        log.debug("HandBrake: %s", line)

    cmd = build_command(tool, preset_file, preset_name, src, tmp, extra)
    log.info("Encoding %s -> %s", src.name, dst)
    try:
        rc = proc.stream(cmd, on_line, split_cr=True, check=False, keep_tail=200)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        if bar:
            bar.done()
    if rc != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        detail = "\n    ".join(errors[-6:])
        raise HandBrakeError(f"HandBrakeCLI failed on {src.name} (exit code {rc})" + (f":\n    {detail}" if detail else ""))
    tmp.replace(dst)
    log.info("Encoded %s (%.2f GB, was %.2f GB)", dst.name, dst.stat().st_size / 1e9, src.stat().st_size / 1e9)
    return dst
