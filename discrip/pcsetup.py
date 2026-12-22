"""Set up this PC: install or update the programs DiscRip uses (with winget, on Windows) and load the
HandBrake presets that come with DiscRip, fitted to this PC's graphics card.

The presets travel with DiscRip itself (discrip/presets/handbrake-presets.json), so every PC that
downloads DiscRip from GitHub gets the same ones. "Save this PC's presets for other PCs" writes that file
from the presets you use here."""

from __future__ import annotations

import copy
import json
import platform
import re
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from discrip import proc
from discrip.logsetup import log

IS_WINDOWS = platform.system() == "Windows"
PRESETS_NAME = "handbrake-presets.json"


@dataclass(frozen=True)
class Program:
    name: str
    winget_id: str
    why: str
    careful: bool = False     # a big version jump DiscRip hasn't been tried with: off unless you tick it


PROGRAMS = (
    Program("MakeMKV", "GuinpinSoft.MakeMKV", "reads the discs", careful=True),
    Program("HandBrakeCLI", "HandBrake.HandBrake.CLI", "encodes the films and episodes"),
    Program("HandBrake", "HandBrake.HandBrake", "the window where you make and change presets"),
    Program("MKVToolNix", "MoritzBunkus.MKVToolNix", "checks every rip and encode"),
    Program("Subtitle Edit", "Nikse.SubtitleEdit", "reads subtitle tracks to check their language"),
    Program("VLC", "VideoLAN.VLC", "plays a title so you can see what it is"),
)

NEWEST = "is already the newest"      # how install() ends its line when nothing was changed

Runner = Callable[[list[str], float], "proc.subprocess.CompletedProcess"]


def _run(cmd: list[str], timeout: float):
    return proc.capture(cmd, timeout=timeout)


def winget() -> str | None:
    return shutil.which("winget") if IS_WINDOWS else None


def _winget_args(*args: str) -> list[str]:
    return ["winget", *args, "--accept-source-agreements", "--disable-interactivity"]


def installed_version(p: Program, run: Runner = _run) -> str | None:
    """The version winget sees installed, "" if installed but unknown, None if not installed."""
    try:
        r = run(_winget_args("list", "--id", p.winget_id, "--exact"), 120)
    except Exception as exc:                     # noqa: BLE001 - winget missing or hung
        log.warning("winget list %s: %s", p.winget_id, exc)
        return None
    text = (r.stdout or "") if isinstance(r.stdout, str) else (r.stdout or b"").decode("utf-8", "replace")
    for line in text.splitlines():
        if p.winget_id.lower() in line.lower():
            after = line[line.lower().index(p.winget_id.lower()) + len(p.winget_id):].split()
            m = re.match(r"v?(\d\S*)", after[0]) if after else None      # MakeMKV's is written "v1.18.2"
            return m.group(1) if m else ""
    return None


def install_command(p: Program, installed: bool) -> list[str]:
    verb = "upgrade" if installed else "install"
    return _winget_args(verb, "--id", p.winget_id, "--exact", "--silent", "--accept-package-agreements")


# winget's "nothing to do" answers are fine too: already the newest, or no newer version found
_WINGET_OK = {0, 0x8A15002B, 0x8A150061, -1978335189, -1978335135}


def install(p: Program, run: Runner = _run) -> tuple[bool, str]:
    """Install or update one program. (worked, a line saying what happened)"""
    have = installed_version(p, run)
    try:
        r = run(install_command(p, have is not None), 1800)
    except Exception as exc:                     # noqa: BLE001
        return False, f"{p.name}: could not run winget ({exc})"
    if r.returncode in _WINGET_OK:
        now = installed_version(p, run)
        if have is not None and now == have:
            return True, f"{p.name}: {have or 'installed'} {NEWEST}"
        if have is not None:
            return True, f"{p.name}: updated from {have or '?'} to {now or 'the newest'}"
        return True, f"{p.name}: installed {now or ''}".rstrip()
    out = r.stdout if isinstance(r.stdout, str) else (r.stdout or b"").decode("utf-8", "replace")
    last = next((ln.strip() for ln in reversed(out.splitlines()) if ln.strip()), "")
    return False, f"{p.name}: winget stopped with code {r.returncode}" + (f" ({last})" if last else "")


# --------------------------------------------------------------------------- graphics card

VENDOR_NAMES = {"nvenc": "NVIDIA", "qsv": "Intel", "vce": "AMD", "": "the processor (no graphics encoder)"}
VENDOR_ORDER = ("nvenc", "qsv", "vce")          # which graphics encoder to use when the preset's isn't here
_SOFTWARE = {"h264": "x264", "h265": "x265", "av1": "svt_av1"}
# speed tiers, so "medium" on NVIDIA becomes "balanced" on AMD and Intel
_TIERS = {
    "nvenc": {"fast": "fast", "balanced": "medium", "quality": "slow"},
    "qsv": {"fast": "speed", "balanced": "balanced", "quality": "quality"},
    "vce": {"fast": "speed", "balanced": "balanced", "quality": "quality"},
    "x264": {"fast": "fast", "balanced": "medium", "quality": "slow"},
    "x265": {"fast": "fast", "balanced": "medium", "quality": "slow"},
    "svt_av1": {"fast": "8", "balanced": "6", "quality": "4"},
}
_TIER_OF = {
    "fastest": "fast", "faster": "fast", "fast": "fast", "speed": "fast", "ultrafast": "fast",
    "superfast": "fast", "veryfast": "fast",
    "medium": "balanced", "balanced": "balanced",
    "slow": "quality", "slower": "quality", "slowest": "quality", "quality": "quality",
    "veryslow": "quality", "placebo": "quality",
}
SOFTWARE_QUALITY_STEP = 2   # x264/x265 at the same number look better than a graphics encoder, and are slower


def encoders_from_help(text: str) -> set[str]:
    """The video encoders HandBrakeCLI --help lists: only the ones this PC's hardware has."""
    names, inside = set(), False
    for line in text.splitlines():
        if re.search(r"-e, --encoder\b", line):
            inside = True
            continue
        if inside:
            m = re.fullmatch(r"\s+([A-Za-z0-9_]+)\s*", line)
            if not m:
                break
            names.add(m.group(1))
    return names


def available_encoders(handbrake_cmd: list[str], run: Runner = _run, wait: float = 10) -> set[str]:
    """The video encoders this PC has; an empty set when HandBrakeCLI doesn't say. Raises proc.Blocked when
    Windows won't let it start, also not after two more tries `wait` seconds apart."""
    for tries_left in (2, 1, 0):
        try:
            r = run([*handbrake_cmd, "--help"], 60)
            break
        except proc.Blocked:
            if not tries_left:
                raise
            time.sleep(wait)
        except Exception as exc:                 # noqa: BLE001
            log.warning("HandBrakeCLI --help: %s", exc)
            return set()
    out = r.stdout if isinstance(r.stdout, str) else (r.stdout or b"").decode("utf-8", "replace")
    return encoders_from_help(out)


def split_encoder(name: str) -> tuple[str, str, bool]:
    """'vce_h265_10bit' -> ('vce', 'h265', True); 'x265_10bit' -> ('', 'h265', True)."""
    ten = name.endswith("_10bit")
    base = name[:-6] if ten else name
    m = re.fullmatch(r"(nvenc|qsv|vce|mf)_(h264|h265|av1)", base)
    if m:
        return m.group(1), m.group(2), ten
    soft = {"x264": "h264", "x265": "h265", "svt_av1": "av1"}
    return "", soft.get(base, base), ten


def _name(vendor: str, codec: str, ten: bool) -> str:
    base = f"{vendor}_{codec}" if vendor else _SOFTWARE.get(codec, codec)
    return base + ("_10bit" if ten else "")


def pick_encoder(wanted: str, available: set[str]) -> str:
    """The encoder to use here for a preset that asks for `wanted`: an NVIDIA card's if this PC has one
    (always a real graphics card, while AMD and Intel may be the small chip built into the processor),
    then the wanted one, then the same format on other graphics, then the processor (x264/x265)."""
    vendor, codec, ten = split_encoder(wanted)
    if vendor and codec in _SOFTWARE and _name("nvenc", codec, ten) in available:
        return _name("nvenc", codec, ten)
    if not available or wanted in available:
        return wanted
    if codec not in _SOFTWARE:
        return wanted                            # an unusual encoder: leave it alone
    for v in ((vendor,) if vendor else ()) + tuple(x for x in VENDOR_ORDER if x != vendor):
        for bits in (ten, False):                # AMD has no 10-bit H.264: plain H.264 then
            if _name(v, codec, bits) in available:
                return _name(v, codec, bits)
    return _name("", codec, ten)


def _family(encoder: str) -> str:
    vendor, codec, _ = split_encoder(encoder)
    return vendor or _SOFTWARE.get(codec, "")


def fit_preset(preset: dict, available: set[str]) -> tuple[dict, str]:
    """A copy of `preset` that uses an encoder this PC has. Only the video encoder and its own speed and
    quality settings change; size, audio, subtitles and languages stay as they are."""
    p = copy.deepcopy(preset)
    old = str(p.get("VideoEncoder") or "")
    new = pick_encoder(old, available)
    if new == old:
        return p, ""
    old_fam, new_fam = _family(old), _family(new)
    p["VideoEncoder"] = new
    tier = _TIER_OF.get(str(p.get("VideoPreset", "")).lower(), "balanced")
    if new_fam in _TIERS:
        p["VideoPreset"] = _TIERS[new_fam][tier]
    if split_encoder(old)[0] and not split_encoder(new)[0]:
        q = p.get("VideoQualitySlider")
        if isinstance(q, (int, float)):
            p["VideoQualitySlider"] = min(51, q + SOFTWARE_QUALITY_STEP)
    if old_fam != new_fam:
        p["VideoProfile"] = "auto"
        p["VideoLevel"] = "auto"
        p["VideoTune"] = ""
        p["VideoOptionExtra"] = ""
        if "VideoHWDecode" in p:
            p["VideoHWDecode"] = 0
    where = VENDOR_NAMES.get(split_encoder(new)[0], new)
    return p, f"{p.get('PresetName')}: changed from {old} to {new} ({where}) for this PC"


# --------------------------------------------------------------------------- presets that come with DiscRip

def bundled_presets_file() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "discrip" / "presets" / PRESETS_NAME


def _walk(items: list) -> list[dict]:
    out = []
    for p in items or []:
        if isinstance(p, dict):
            if p.get("Folder") or p.get("ChildrenArray"):
                out.extend(_walk(p.get("ChildrenArray", [])))
            else:
                out.append(p)
    return out


def read_bundle(path: Path | None = None) -> dict | None:
    path = path or bundled_presets_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and _walk(data.get("PresetList", [])) else None


def make_bundle(store: Path, names: dict[str, str]) -> dict:
    """The file other PCs load: the presets named in `names` (role -> preset name), copied from
    HandBrake's preset store `store` exactly as they are."""
    data = json.loads(Path(store).read_text(encoding="utf-8"))
    found = {p.get("PresetName"): p for p in _walk(data.get("PresetList", []))}
    missing = [n for n in names.values() if n and n not in found]
    if missing:
        raise ValueError("Not in your HandBrake presets: " + ", ".join(missing))
    wanted = list(dict.fromkeys(n for n in names.values() if n))
    out = {k: data[k] for k in ("VersionMajor", "VersionMinor", "VersionMicro") if k in data}
    out["PresetList"] = [copy.deepcopy(found[n]) for n in wanted]
    out["DiscRip"] = {"roles": {k: v for k, v in names.items() if v}, "saved": time.strftime("%Y-%m-%d")}
    return out


def _replace_or_add(items: list, preset: dict) -> bool:
    for i, p in enumerate(items):
        if not isinstance(p, dict):
            continue
        if p.get("Folder") or p.get("ChildrenArray"):
            if _replace_or_add(p.setdefault("ChildrenArray", []), preset):
                return True
        elif p.get("PresetName") == preset.get("PresetName"):
            items[i] = preset
            return True
    return False


def load_into_handbrake(bundle: dict, store: Path, available: set[str]) -> tuple[list[str], Path | None]:
    """Put the bundle's presets, fitted to this PC, into HandBrake's own preset store (presets with the
    same name are replaced, the rest are kept; the old file is backed up first).
    Nothing is written when they are all there already.
    Returns (lines saying what happened, the backup file)."""
    store = Path(store)
    backup = None
    if store.is_file():
        data = json.loads(store.read_text(encoding="utf-8"))
    else:
        data = {k: v for k, v in bundle.items() if k.startswith("Version")}
        data["PresetList"] = []
    lines, changed = [], False
    for preset in _walk(bundle.get("PresetList", [])):
        fitted, note = fit_preset(preset, available)
        fitted["Type"] = 1                       # a user preset, which HandBrake lets you change
        fitted["Default"] = False
        if fitted in _walk(data.get("PresetList", [])):
            lines.append(f"{preset.get('PresetName')}: already loaded and fitted to this PC")
            continue
        changed = True
        if not _replace_or_add(data.setdefault("PresetList", []), fitted):
            data["PresetList"].append(fitted)
        lines.append(note or f"{preset.get('PresetName')}: uses {preset.get('VideoEncoder')}, which this PC has")
    if changed:
        store.parent.mkdir(parents=True, exist_ok=True)
        if store.is_file():
            backup = store.with_name(f"presets.backup-{time.strftime('%Y-%m-%d-%H%M%S')}.json")
            shutil.copy2(store, backup)
        store.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return lines, backup


def handbrake_window_open(run: Runner = _run) -> bool:
    """HandBrake writes its presets file when it closes, which would undo what was loaded."""
    if not IS_WINDOWS:
        return False
    try:
        r = run(["tasklist", "/FI", "IMAGENAME eq HandBrake.exe", "/NH"], 20)
    except Exception:                            # noqa: BLE001
        return False
    out = r.stdout if isinstance(r.stdout, str) else (r.stdout or b"").decode("utf-8", "replace")
    return "handbrake.exe" in out.lower()
