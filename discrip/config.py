"""Loading and validating config.toml."""

from __future__ import annotations

import os
import platform
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_NAME = "config.toml"
LANG_RE = re.compile(r"^[a-z]{3}$")
TITLE_MODES = ("longest", "all", "ask")
SELECTION_METHODS = ("settings", "profile", "auto")


class ConfigError(Exception):
    """Raised for missing or invalid configuration (shown to the user as-is)."""


@dataclass
class PathsConfig:
    rip_dir: Path
    output_dir: Path
    makemkvcon: str = ""
    handbrake: str = ""
    mkvmerge: str = ""
    ffprobe: str = ""


@dataclass
class MakeMKVConfig:
    min_length_seconds: int = 3600
    drive: str = "disc:0"
    title_mode: str = "longest"
    restore_makemkv_settings: bool = True
    selection_method: str = "settings"
    settings_file: str = ""  # blank = OS default (~/.MakeMKV/settings.conf); ignored on Windows


@dataclass
class LanguagesConfig:
    audio: list[str] = field(default_factory=lambda: ["dan", "eng"])
    subtitles: list[str] = field(default_factory=lambda: ["dan", "eng"])
    keep_untagged: bool = True
    preferred: str = "dan"


@dataclass
class HandBrakeConfig:
    preset_file: Path | None = None
    preset_name: str = ""
    output_ext: str = "mkv"
    force_language_override: bool = False


@dataclass
class BehaviorConfig:
    delete_raw_after_encode: bool = True
    eject_when_done: bool = True
    naming: str = "{title} ({year})"
    poll_interval_seconds: int = 5


@dataclass
class Config:
    paths: PathsConfig
    makemkv: MakeMKVConfig
    languages: LanguagesConfig
    handbrake: HandBrakeConfig
    behavior: BehaviorConfig
    source: Path | None = None  # the file this was loaded from

    @property
    def state_dir(self) -> Path:
        return user_config_dir()


# --------------------------------------------------------------------------- locations

def user_config_dir() -> Path:
    """%APPDATA%\\discrip on Windows, $XDG_CONFIG_HOME/discrip (~/.config/discrip) elsewhere."""
    override = os.environ.get("DISCRIP_HOME")
    if override:
        return Path(override)
    if platform.system() == "Windows":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "discrip"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "discrip"


def program_dir() -> Path:
    """Folder holding the program: the .exe for PyInstaller builds, else the project root."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def candidate_paths() -> list[Path]:
    seen: list[Path] = []
    for p in (Path.cwd() / CONFIG_NAME, program_dir() / CONFIG_NAME, user_config_dir() / CONFIG_NAME):
        if p not in seen:
            seen.append(p)
    return seen


def find_config(explicit: str | os.PathLike | None = None) -> Path:
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_file():
            raise ConfigError(f"Config file not found: {p}")
        return p
    for p in candidate_paths():
        if p.is_file():
            return p
    looked = "\n  ".join(str(p) for p in candidate_paths())
    raise ConfigError(
        f"No {CONFIG_NAME} found. Looked in:\n  {looked}\n"
        f"Copy config.example.toml to one of those places (or run 'discrip init')."
    )


# --------------------------------------------------------------------------- validation helpers

class _Section:
    """Typed accessor over one TOML table that collects readable errors."""

    def __init__(self, name: str, data: dict, errors: list[str]):
        self.name = name
        self.data = data if isinstance(data, dict) else {}
        self.errors = errors
        if not isinstance(data, dict):
            errors.append(f"[{name}] must be a table")
        self.used: set[str] = set()

    def _get(self, key, default, types, type_name):
        self.used.add(key)
        if key not in self.data:
            return default
        val = self.data[key]
        # bool is a subclass of int; don't accept true/false as a number
        if not isinstance(val, types) or (types is int and isinstance(val, bool)):
            self.errors.append(f"[{self.name}] {key} must be {type_name}, got {val!r}")
            return default
        return val

    def str(self, key, default=""):
        return self._get(key, default, str, "a string")

    def bool(self, key, default):
        return self._get(key, default, bool, "true or false")

    def int(self, key, default, minimum=None):
        val = self._get(key, default, int, "a whole number")
        if minimum is not None and val < minimum:
            self.errors.append(f"[{self.name}] {key} must be >= {minimum}, got {val}")
        return val

    def choice(self, key, default, choices):
        val = self.str(key, default)
        if val not in choices:
            self.errors.append(f"[{self.name}] {key} must be one of {', '.join(choices)}; got {val!r}")
            return default
        return val

    def langs(self, key, default):
        val = self._get(key, default, list, "a list of 3-letter ISO 639-2 codes")
        out = []
        for item in val:
            code = item.strip().lower() if isinstance(item, str) else item
            if not isinstance(code, str) or not LANG_RE.match(code):
                self.errors.append(
                    f"[{self.name}] {key}: {item!r} is not a 3-letter ISO 639-2 code (e.g. \"dan\", \"eng\")"
                )
            elif code not in out:
                out.append(code)
        return out

    def warn_unknown(self, warnings: list[str]):
        for key in self.data:
            if key not in self.used:
                warnings.append(f"[{self.name}] unknown setting '{key}' ignored")


def _resolve(base: Path, value: str) -> Path:
    p = Path(os.path.expandvars(value)).expanduser()
    return p if p.is_absolute() else (base / p)


# --------------------------------------------------------------------------- loading

def load_config(path: str | os.PathLike | None = None) -> tuple[Config, list[str]]:
    """Load + validate. Returns (config, warnings). Raises ConfigError listing every problem."""
    cfg_path = find_config(path)
    try:
        with open(cfg_path, "rb") as fh:
            raw = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{cfg_path}: invalid TOML: {exc}") from None
    cfg, warnings = parse_config(raw, base_dir=cfg_path.parent)
    cfg.source = cfg_path
    return cfg, warnings


def parse_config(raw: dict, base_dir: Path) -> tuple[Config, list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    known = {"paths", "makemkv", "languages", "handbrake", "behavior"}
    for key in raw:
        if key not in known:
            warnings.append(f"unknown section [{key}] ignored")

    s = _Section("paths", raw.get("paths", {}), errors)
    rip_dir = s.str("rip_dir")
    output_dir = s.str("output_dir")
    if platform.system() != "Windows":
        for key, val in (("rip_dir", rip_dir), ("output_dir", output_dir)):
            if re.match(r"^[A-Za-z]:[/\\]", val):
                warnings.append(f"[paths] {key} = {val!r} is a Windows path; on this OS it is treated as relative")
    if not rip_dir:
        errors.append("[paths] rip_dir is required")
    if not output_dir:
        errors.append("[paths] output_dir is required")
    paths = PathsConfig(
        rip_dir=_resolve(base_dir, rip_dir or "."),
        output_dir=_resolve(base_dir, output_dir or "."),
        makemkvcon=s.str("makemkvcon"),
        handbrake=s.str("handbrake"),
        mkvmerge=s.str("mkvmerge"),
        ffprobe=s.str("ffprobe"),
    )
    s.warn_unknown(warnings)

    s = _Section("makemkv", raw.get("makemkv", {}), errors)
    mk = MakeMKVConfig(
        min_length_seconds=s.int("min_length_seconds", 3600, minimum=0),
        drive=s.str("drive", "disc:0"),
        title_mode=s.choice("title_mode", "longest", TITLE_MODES),
        restore_makemkv_settings=s.bool("restore_makemkv_settings", True),
        selection_method=s.choice("selection_method", "settings", SELECTION_METHODS),
        settings_file=s.str("settings_file"),
    )
    if not re.match(r"^(disc:\d+|dev:.+|iso:.+|file:.+)$", mk.drive):
        errors.append(f"[makemkv] drive must look like disc:0, dev:/dev/sr0, iso:<file> or file:<folder>; got {mk.drive!r}")
    s.warn_unknown(warnings)

    s = _Section("languages", raw.get("languages", {}), errors)
    langs = LanguagesConfig(
        audio=s.langs("audio", ["dan", "eng"]),
        subtitles=s.langs("subtitles", ["dan", "eng"]),
        keep_untagged=s.bool("keep_untagged", True),
        preferred=s.str("preferred", "dan").strip().lower(),
    )
    if not langs.audio:
        errors.append("[languages] audio must list at least one language")
    if langs.preferred and not LANG_RE.match(langs.preferred):
        errors.append(f"[languages] preferred must be a 3-letter code, got {langs.preferred!r}")
    s.warn_unknown(warnings)

    s = _Section("handbrake", raw.get("handbrake", {}), errors)
    preset_file = s.str("preset_file")
    hb = HandBrakeConfig(
        preset_file=_resolve(base_dir, preset_file) if preset_file else None,
        preset_name=s.str("preset_name"),
        output_ext=s.str("output_ext", "mkv").lstrip(".").lower(),
        force_language_override=s.bool("force_language_override", False),
    )
    if hb.output_ext not in ("mkv", "mp4", "m4v", "webm"):
        errors.append(f"[handbrake] output_ext must be mkv, mp4, m4v or webm; got {hb.output_ext!r}")
    if not hb.preset_file:
        errors.append("[handbrake] preset_file is required (export your preset from the HandBrake GUI)")
    if not hb.preset_name:
        errors.append("[handbrake] preset_name is required (the name shown in HandBrake's preset list)")
    s.warn_unknown(warnings)

    s = _Section("behavior", raw.get("behavior", {}), errors)
    bh = BehaviorConfig(
        delete_raw_after_encode=s.bool("delete_raw_after_encode", True),
        eject_when_done=s.bool("eject_when_done", True),
        naming=s.str("naming", "{title} ({year})"),
        poll_interval_seconds=s.int("poll_interval_seconds", 5, minimum=1),
    )
    if "{title}" not in bh.naming:
        errors.append("[behavior] naming must contain {title}")
    else:
        try:
            bh.naming.format(title="x", year="2000")
        except (KeyError, IndexError, ValueError) as exc:
            errors.append(f"[behavior] naming: only {{title}} and {{year}} are allowed ({exc})")
    s.warn_unknown(warnings)

    if errors:
        raise ConfigError("Invalid configuration:\n  - " + "\n  - ".join(errors))
    return Config(paths=paths, makemkv=mk, languages=langs, handbrake=hb, behavior=bh), warnings
