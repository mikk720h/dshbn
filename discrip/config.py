"""Loading and validating config.toml."""

from __future__ import annotations

import os
import platform
import re
import sys
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

CONFIG_NAME = "config.toml"
LANG_RE = re.compile(r"^[a-z]{3}$")
DUPLICATE_MODES = ("all", "first", "best", "most", "ask")
SUBTITLE_MODES = DUPLICATE_MODES + ("dub",)      # "dub": the one whose timing follows that language's audio
PORTABLE_MARKER = "portable.txt"                 # next to the program: settings and data live beside it
TITLE_MODES = ("longest", "auto", "all", "ask")  # longest/auto = automatic pick
CUTS = ("ask", "theatrical", "extended", "all")
SELECTION_METHODS = ("settings", "profile", "auto")
OUTPUT_EXTS = ("auto", "mkv", "mp4", "m4v", "webm")   # auto = each preset's own container


class ConfigError(Exception):
    """Raised for missing or invalid configuration (shown to the user as-is)."""


@dataclass
class PathsConfig:
    rip_dir: Path
    output_dir: Path
    series_dir: Path | None = None
    makemkvcon: str = ""
    handbrake: str = ""
    mkvmerge: str = ""
    ffprobe: str = ""
    subtitleedit: str = ""      # optional: reads DVD/Blu-ray subtitle pictures as text, to check their language


@dataclass
class MakeMKVConfig:
    min_length_seconds: int = 3600
    drive: str = "disc:0"
    title_mode: str = "longest"
    restore_makemkv_settings: bool = True
    selection_method: str = "settings"
    settings_file: str = ""  # blank = OS default (~/.MakeMKV/settings.conf / registry)
    selection_rule: str = ""  # blank = generated from [languages]
    # MakeMKV's read retry count for the first try of every rip (0 = leave MakeMKV's own setting).
    # Low = a scratched spot doesn't stall the rip; when that try hits read errors, a second try
    # re-reads many more times.
    read_retries: int = 10
    # A series DVD: rip all its titles in one MakeMKV run. MakeMKV checks the whole disc before every
    # rip (minutes on some DVDs), so one run instead of one per episode saves that check each time.
    dvd_one_run: bool = True


@dataclass
class LanguagesConfig:
    audio: list[str] = field(default_factory=lambda: ["dan", "eng"])
    subtitles: list[str] = field(default_factory=lambda: ["dan", "eng"])
    keep_untagged: bool = True
    preferred: str = "dan"
    # Two or more tracks of the same kind + language (e.g. English and English commentary):
    # "all" keeps them all, "first" keeps the first, "best" keeps the best one (main track, best format,
    # most channels; subtitles: the first that isn't a commentary; on anime the first that translates everything), "most"
    # (subtitles) keeps the one with the most lines (on anime the English-dub captions), "ask" asks which (first when nobody can answer).
    duplicate_audio: str = "all"
    duplicate_subtitles: str = "all"
    # Forced subtitles (only signs / foreign-language lines). False = drop them when the same
    # language has a full subtitle track (a language with only a forced track keeps it).
    keep_forced_subtitles: bool = True
    # Read a few minutes of each DVD subtitle track as text (with Subtitle Edit, when it is installed)
    # and re-tag a track whose text is in another language than its tag (One Piece: tagged Japanese,
    # but English). False = trust the tags (and the line counts).
    check_subtitle_text: bool = True
    # Commentary audio (MakeMKV's "director's comments" tracks). False = not ripped at all. A
    # commentary that runs for only part of a DVD play-all title (One Piece: episode 1 only) breaks
    # the timestamps of an episode cut where it has no audio, so false is the safe choice for those.
    keep_commentary: bool = True
    # A disc's "This film contains violence..." line at the start of a subtitle track is taken out of the
    # finished file (warnline.py; picture subtitles need Tesseract).
    drop_warning_line: bool = True
    extra: list[str] = field(default_factory=list)    # one-time languages added for this disc (with_extra)

    def with_extra(self, codes: list[str]) -> LanguagesConfig:
        """A copy that also keeps `codes`, e.g. German for one disc: "ger" = audio and subtitles,
        "ger/a" = audio only, "ger/s" = subtitles only (see split_extra)."""
        if not codes:
            return self
        audio, subs = split_extra(codes)
        add = lambda lst, new: lst + [c for c in new if c not in lst]   # noqa: E731
        return replace(self, audio=add(self.audio, audio), subtitles=add(self.subtitles, subs),
                       extra=add(self.extra, list(dict.fromkeys(audio + subs))))

    def own_subtitles(self) -> list[str]:
        """The subtitle languages from Settings, without this disc's one-time extras."""
        return [c for c in self.subtitles if c not in self.extra]


def split_extra(codes: list[str]) -> tuple[list[str], list[str]]:
    """(audio codes, subtitle codes) from one-time extras: "jpn" both, "jpn/a" audio, "jpn/s" subtitles."""
    audio, subs = [], []
    for entry in codes:
        code, _, kind = entry.partition("/")
        if kind in ("", "a") and code not in audio:
            audio.append(code)
        if kind in ("", "s") and code not in subs:
            subs.append(code)
    return audio, subs


def describe_extra(codes: list[str]) -> str:
    """'jpn (audio), ger' for the window and the log."""
    names = {"a": " (audio)", "s": " (subtitles)"}
    return ", ".join(c.partition("/")[0] + names.get(c.partition("/")[2], "") for c in codes)


def parse_language_codes(text: str) -> tuple[list[str], list[str]]:
    """'ger, swe' -> (['ger', 'swe'], []); returns (codes, invalid entries)."""
    codes, bad = [], []
    for item in re.split(r"[\s,;]+", text.strip().lower()):
        if not item:
            continue
        if not LANG_RE.match(item):
            bad.append(item)
        elif item not in codes:
            codes.append(item)
    return codes, bad


@dataclass
class HandBrakeConfig:
    preset_file: Path | None = None
    preset_name: str = ""
    output_ext: str = "mkv"
    force_language_override: bool = False
    grayscale_for_bw: bool = True            # a black-and-white film is encoded in grayscale (checked with VLC)
    fix_interlaced_dvds: bool = True         # DVDs: HandBrake fixes interlaced/telecined frames (interlace.py)
    series_preset_file: Path | None = None   # None = by disc type, like movies (DVD / Blu-ray preset)
    series_preset_name: str = ""
    dvd_preset_file: Path | None = None      # None = DVD movies use the movie preset too
    dvd_preset_name: str = ""

    def movie_preset(self, disc_kind: str | None) -> tuple[Path | None, str]:
        """(preset file, preset name) for a movie: the DVD preset for DVDs, else the main one
        (Blu-ray / BD-ROM and anything unknown)."""
        if disc_kind == "dvd" and self.dvd_preset_file:
            return self.dvd_preset_file, self.dvd_preset_name
        return self.preset_file, self.preset_name

    def series_preset(self, disc_kind: str | None) -> tuple[Path | None, str]:
        """(preset file, preset name) for a TV series: the series preset if one is set, else the same
        choice as for a movie from this kind of disc (DVD preset for DVDs, main preset for Blu-ray)."""
        if self.series_preset_file:
            return self.series_preset_file, self.series_preset_name
        return self.movie_preset(disc_kind)


@dataclass
class SeriesConfig:
    min_episode_seconds: int = 900
    max_episode_seconds: int = 5400
    naming: str = "{show} - S{season:02}E{episode:02} - {episode_title}"
    rip_extras: bool = False
    remember_tracks: bool = True   # reuse a track choice (counted or asked) on later discs of the show
    # where episode titles come from: "thediscdb" (TheDiscDB, then TMDB), "imdb" (IMDb's original
    # titles: "Shito, Shuurai"), "imdb-english" (IMDb's main titles: "Angel Attack") or "imdb-both"
    # ("Shito, Shuurai (Angel Attack)"). IMDb's go
    # even over TheDiscDB's; TMDB when IMDb doesn't know the show
    episode_titles: str = "thediscdb"
    # False: every episode of a show in one folder named after the show (TV/Show/Show - S01E03.mkv);
    # True: a "Season 01" folder per season (TV/Show/Season 01/...)
    season_folders: bool = False
    # which episode is which number: "dvd" (the order on the discs, TMDB's DVD order: Firefly's pilot
    # Serenity is episode 1) or "aired" (the order on TV: Serenity is episode 11). "dvd" falls back to
    # "aired" for a show TMDB has no DVD order for. Needs [tmdb] api_key.
    episode_order: str = "dvd"


EPISODE_ORDERS = ("dvd", "aired")
EPISODE_TITLE_SOURCES = ("thediscdb", "imdb", "imdb-english", "imdb-both")


@dataclass
class TheDiscDBConfig:
    enabled: bool = True
    api_key: str = ""
    api_key_header: str = "X-API-Key"   # unverified: TheDiscDB doesn't need a key today
    preferred_cut: str = "ask"


@dataclass
class TMDBConfig:
    api_key: str = ""


@dataclass
class IMDbConfig:
    enabled: bool = True        # IMDb's data files (about 250 MB, weekly): names when TheDiscDB and TMDB have none


TRANSLATE_ENGINES = ("google", "local", "deepl")


@dataclass
class TranslateConfig:
    # File > Translate subtitles (only when you click it): English <-> Danish, added as a new track.
    # "google": Google Translate's free web address (no key); "deepl": DeepL (needs deepl_key,
    # free at deepl.com/pro-api, 500,000 characters a month). Only the subtitle text is sent.
    # "local": the translator on this PC (translator.py), which Set up this PC downloads into `folder`.
    engine: str = "google"
    deepl_key: str = ""
    folder: str = ""


@dataclass
class OpenSubtitlesConfig:
    api_key: str = ""                    # DiscRip's key from OpenSubtitles.com
    username: str = ""                   # a login there: more subtitles a day; the password is saved encrypted


@dataclass
class JellyfinConfig:
    address: str = ""                    # "http://192.168.1.10:8096"
    username: str = ""                   # a user made for DiscRip, not an administrator; the password is saved encrypted


@dataclass
class EmailConfig:
    enabled: bool = False                # an e-mail when every encode in the queue is done
    address: str = ""                    # sent from and to this address (e.g. your Gmail)
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587                 # STARTTLS; the password is saved encrypted, not in this file


@dataclass
class BehaviorConfig:
    delete_raw_after_encode: bool = True
    eject_when_done: bool = True
    naming: str = "{title} ({year})"
    poll_interval_seconds: int = 5
    encode_while_ripping: bool = False   # False = rip the whole disc first, so it comes out sooner
    read_test: bool = True               # a quick read test (30 s at most) before each rip (readtest.py)
    danish_track_names: bool = False     # the finished file's tracks are called "Dansk tale", "Engelske undertekster"
    season_on_one_line: bool = True      # the queue shows "Firefly season 1: 9 of 14 done" (gui/seasonrows.py)
    stay_on_top: bool = False            # the window stays in front of other programs' windows
    quiet_from: str = ""                 # no sounds or pop-ups between these times ("22:00", "8:00"; blank = never)
    quiet_to: str = ""
    shortest_first: bool = False         # the queue encodes the shortest first, not in the order it is listed
    sound_when_done: bool = True         # a sound when a disc is ripped (time to swap) or a rip fails
    done_sound: str = ""                 # your own .wav for "disc done" (blank = DiscRip's, "windows" = Windows' sound)
    done_volume: int = 75                # how loud it is played, 0-100, whatever the file's own volume (sounds.py)
    theme: str = "auto"                  # auto (follow Windows) | light | dark
    server_link: str = ""                # your server's address: a button on the main page (blank = none)
    server_films: str = ""               # the films' folder on your server, only looked at (serverfilms.py)
    server_movies_folder: str = ""       # your server's Movies and TV folders: links are made there, only when you
    server_tv_folder: str = ""           # press "Make the links on my server" (showlinks.py)
    poster_size: int = 150               # the posters: width in pixels (80-400; height x1.5)
    keep_awake: bool = True              # the PC doesn't go to sleep while ripping or encoding
    check_episodes: bool = True          # read each disc's episode subtitles and hold them up against TMDB
    check_playback: bool = True          # play a moment at the start, middle and end of each encode (VLC)
    check_updates: bool = True           # look for new MakeMKV / HandBrake / MKVToolNix once a week
    auto_update: bool = True             # get a newer DiscRip by itself when nothing is going on
    xxx_warning_video: str = ""         # a short warning video joined onto the start of an XXX film
                                         # (TMDB's "adult" films, and any film you press XXX warning for)
    xxx_warning_seconds: int = 20        # the card held still with a burning countdown this long
                                         # (at least 5; 0 = the warning video as it is)
    keep_sizes: bool = False             # columns dragged wider, panes moved, bigger text (Ctrl + scroll):
                                         # kept, also after a restart (off: back to normal on another tab)
    # The film's IMDb and TMDB ids in its folder name, so Jellyfin/Plex can't mix it up with a namesake
    # or a remake: "jellyfin" -> "Alien (1979) [imdbid-tt0078748] [tmdbid-348]",
    # "plex" -> "Alien (1979) {imdb-tt0078748} {tmdb-348}", "none"
    folder_ids: str = "jellyfin"
    find_short_films: bool = True        # a bonus short film on a movie disc (Paperman on Wreck-It Ralph):
                                         # ripped as a film of its own, nothing asked (needs [tmdb] api_key)


POSTER_MIN, POSTER_MAX = 80, 400       # [behavior] poster_size is kept within these


@dataclass
class Config:
    paths: PathsConfig
    makemkv: MakeMKVConfig
    languages: LanguagesConfig
    handbrake: HandBrakeConfig
    behavior: BehaviorConfig
    series: SeriesConfig = field(default_factory=SeriesConfig)
    thediscdb: TheDiscDBConfig = field(default_factory=TheDiscDBConfig)
    tmdb: TMDBConfig = field(default_factory=TMDBConfig)
    imdb: IMDbConfig = field(default_factory=IMDbConfig)
    email: EmailConfig = field(default_factory=EmailConfig)
    translate: TranslateConfig = field(default_factory=TranslateConfig)
    opensubtitles: OpenSubtitlesConfig = field(default_factory=OpenSubtitlesConfig)
    jellyfin: JellyfinConfig = field(default_factory=JellyfinConfig)
    source: Path | None = None  # the file this was loaded from

    @property
    def state_dir(self) -> Path:
        return user_config_dir()

    @property
    def cache_dir(self) -> Path:
        return self.state_dir / "cache"


# --------------------------------------------------------------------------- locations

def user_config_dir() -> Path:
    """%APPDATA%\\discrip on Windows, $XDG_CONFIG_HOME/discrip (~/.config/discrip) elsewhere."""
    override = os.environ.get("DISCRIP_HOME")
    if override:
        return Path(override)
    if is_portable():
        return program_dir() / "data"
    if platform.system() == "Windows":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "discrip"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "discrip"


def is_portable() -> bool:
    """Portable mode: a portable.txt next to the program keeps settings and data in its "data" folder."""
    return (program_dir() / PORTABLE_MARKER).is_file()


def set_portable(on: bool) -> Path:
    """Switch portable mode; the settings and data are copied to the new place when it is empty.
    Returns the folder used from the next start."""
    import shutil
    old = user_config_dir()
    marker = program_dir() / PORTABLE_MARKER
    if on:
        marker.write_text("DiscRip keeps its settings and data in the 'data' folder next to this file.\n"
                          "Delete this file to use your user folder again.\n", encoding="utf-8")
    else:
        marker.unlink(missing_ok=True)
    new = user_config_dir()
    if new != old and old.is_dir() and not (new.is_dir() and any(new.iterdir())):
        shutil.copytree(old, new, dirs_exist_ok=True)
    return new


def handbrake_gui_presets() -> Path | None:
    """HandBrake's own preset store: the presets you made in the HandBrake window."""
    override = os.environ.get("DISCRIP_HANDBRAKE_PRESETS")
    if override is not None:                     # tests (and odd installs) point this elsewhere; "" = none
        return Path(override) if override and Path(override).is_file() else None
    home = Path.home()
    system = platform.system()
    if system == "Windows":
        appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
        candidates = [appdata / "HandBrake" / "presets.json"]
    elif system == "Darwin":
        candidates = [home / "Library" / "Application Support" / "HandBrake" / "UserPresets.json"]
    else:
        xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
        candidates = [xdg / "ghb" / "presets.json",
                      home / ".var" / "app" / "fr.handbrake.ghb" / "config" / "ghb" / "presets.json"]
    return next((p for p in candidates if p.is_file()), None)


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
    known = {"paths", "makemkv", "languages", "handbrake", "behavior", "series", "thediscdb", "tmdb", "imdb", "email", "translate",
             "opensubtitles", "jellyfin"}
    for key in raw:
        if key not in known:
            warnings.append(f"unknown section [{key}] ignored")

    s = _Section("paths", raw.get("paths", {}), errors)
    rip_dir = s.str("rip_dir")
    output_dir = s.str("output_dir")
    series_dir = s.str("series_dir")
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
        series_dir=_resolve(base_dir, series_dir) if series_dir else None,
        makemkvcon=s.str("makemkvcon"),
        handbrake=s.str("handbrake"),
        mkvmerge=s.str("mkvmerge"),
        ffprobe=s.str("ffprobe"),
        subtitleedit=s.str("subtitleedit"),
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
        selection_rule=s.str("selection_rule").strip(),
        read_retries=s.int("read_retries", 10, minimum=0),
        dvd_one_run=s.bool("dvd_one_run", True),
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
        duplicate_audio=s.choice("duplicate_audio", "all", DUPLICATE_MODES),
        duplicate_subtitles=s.choice("duplicate_subtitles", "all", SUBTITLE_MODES),
        keep_forced_subtitles=s.bool("keep_forced_subtitles", True),
        check_subtitle_text=s.bool("check_subtitle_text", True),
        keep_commentary=s.bool("keep_commentary", True),
        drop_warning_line=s.bool("drop_warning_line", True),
    )
    if not langs.audio:
        errors.append("[languages] audio must list at least one language")
    if langs.preferred and not LANG_RE.match(langs.preferred):
        errors.append(f"[languages] preferred must be a 3-letter code, got {langs.preferred!r}")
    s.warn_unknown(warnings)

    s = _Section("handbrake", raw.get("handbrake", {}), errors)
    preset_file = s.str("preset_file")
    series_preset = s.str("series_preset_file")
    dvd_preset = s.str("dvd_preset_file")
    # Blank preset_file = the presets you made in the HandBrake window (its own presets.json).
    main_file = _resolve(base_dir, preset_file) if preset_file else handbrake_gui_presets()
    hb = HandBrakeConfig(
        preset_file=main_file,
        preset_name=s.str("preset_name"),
        output_ext=s.str("output_ext", "mkv").lstrip(".").lower(),
        force_language_override=s.bool("force_language_override", False),
        grayscale_for_bw=s.bool("grayscale_for_bw", True),
        fix_interlaced_dvds=s.bool("fix_interlaced_dvds", True),
        series_preset_name="" if s.str("series_preset_name").strip().lower() == "auto" else s.str("series_preset_name"),
        dvd_preset_name=s.str("dvd_preset_name"),
    )
    # A DVD / series preset given by name only lives in the same file as the main preset.
    if series_preset:
        hb.series_preset_file = _resolve(base_dir, series_preset)
    elif hb.series_preset_name:
        hb.series_preset_file = main_file
    if dvd_preset:
        hb.dvd_preset_file = _resolve(base_dir, dvd_preset)
    elif hb.dvd_preset_name:
        hb.dvd_preset_file = main_file
    if hb.series_preset_file and not hb.series_preset_name:
        errors.append("[handbrake] series_preset_name is required when series_preset_file is set")
    if hb.dvd_preset_file and not hb.dvd_preset_name:
        errors.append("[handbrake] dvd_preset_name is required when dvd_preset_file is set")
    if hb.output_ext not in OUTPUT_EXTS:
        errors.append(f"[handbrake] output_ext must be {', '.join(OUTPUT_EXTS)}; got {hb.output_ext!r}")
    if not hb.preset_file:
        errors.append("[handbrake] preset_file is required: make a preset in the HandBrake window (it is then "
                      "found by itself), or export one (Presets -> Export) and set preset_file")
    if not hb.preset_name:
        errors.append("[handbrake] preset_name is required (the name shown in HandBrake's preset list)")
    s.warn_unknown(warnings)

    s = _Section("behavior", raw.get("behavior", {}), errors)
    bh = BehaviorConfig(
        delete_raw_after_encode=s.bool("delete_raw_after_encode", True),
        eject_when_done=s.bool("eject_when_done", True),
        naming=s.str("naming", "{title} ({year})"),
        poll_interval_seconds=s.int("poll_interval_seconds", 5, minimum=1),
        encode_while_ripping=s.bool("encode_while_ripping", False),
        read_test=s.bool("read_test", True),
        danish_track_names=s.bool("danish_track_names", False),
        season_on_one_line=s.bool("season_on_one_line", True),
        stay_on_top=s.bool("stay_on_top", False),
        quiet_from=s.str("quiet_from", ""), quiet_to=s.str("quiet_to", ""),
        shortest_first=s.bool("shortest_first", False),
        sound_when_done=s.bool("sound_when_done", True),
        done_sound=s.str("done_sound"),
        done_volume=min(max(s.int("done_volume", 75), 0), 100),
        theme=s.choice("theme", "auto", ("auto", "light", "dark")),
        server_link=s.str("server_link").strip(),
        server_films=s.str("server_films").strip(),
        server_movies_folder=s.str("server_movies_folder").strip(),
        server_tv_folder=s.str("server_tv_folder").strip(),
        poster_size=min(max(s.int("poster_size", 150), POSTER_MIN), POSTER_MAX),
        keep_awake=s.bool("keep_awake", True),
        check_episodes=s.bool("check_episodes", True),
        check_playback=s.bool("check_playback", True),
        check_updates=s.bool("check_updates", True),
        auto_update=s.bool("auto_update", True),
        keep_sizes=s.bool("keep_sizes", False),
        xxx_warning_video=s.str("xxx_warning_video"),
        xxx_warning_seconds=max(0, s.int("xxx_warning_seconds", 20)),
        find_short_films=s.bool("find_short_films", True),
        folder_ids=s.choice("folder_ids", "jellyfin", ("jellyfin", "plex", "none")),
    )
    if "{title}" not in bh.naming:
        errors.append("[behavior] naming must contain {title}")
    else:
        try:
            bh.naming.format(title="x", year="2000")
        except (KeyError, IndexError, ValueError) as exc:
            errors.append(f"[behavior] naming: only {{title}} and {{year}} are allowed ({exc})")
    s.str("window")              # the window layout setting of v0.6-v0.9.2: one window now, so it is ignored
    s.warn_unknown(warnings)

    s = _Section("series", raw.get("series", {}), errors)
    se = SeriesConfig(
        min_episode_seconds=s.int("min_episode_seconds", 900, minimum=0),
        max_episode_seconds=s.int("max_episode_seconds", 5400, minimum=1),
        naming=s.str("naming", "{show} - S{season:02}E{episode:02} - {episode_title}"),
        rip_extras=s.bool("rip_extras", False),
        remember_tracks=s.bool("remember_tracks", True),
        episode_titles=s.choice("episode_titles", "thediscdb", EPISODE_TITLE_SOURCES),
        season_folders=s.bool("season_folders", False),
        episode_order=s.choice("episode_order", "dvd", EPISODE_ORDERS),
    )
    if se.max_episode_seconds <= se.min_episode_seconds:
        errors.append("[series] max_episode_seconds must be larger than min_episode_seconds")
    try:
        se.naming.format(show="x", season=1, episode=1, episode_title="t")
    except (KeyError, IndexError, ValueError) as exc:
        errors.append(f"[series] naming: only {{show}}, {{season}}, {{episode}}, {{episode_title}} are allowed ({exc})")
    s.warn_unknown(warnings)

    s = _Section("thediscdb", raw.get("thediscdb", {}), errors)
    db = TheDiscDBConfig(
        enabled=s.bool("enabled", True),
        api_key=s.str("api_key"),
        api_key_header=s.str("api_key_header", "X-API-Key"),
        preferred_cut=s.choice("preferred_cut", "ask", CUTS),
    )
    s.warn_unknown(warnings)

    s = _Section("tmdb", raw.get("tmdb", {}), errors)
    tm = TMDBConfig(api_key=s.str("api_key"))
    s.warn_unknown(warnings)

    s = _Section("imdb", raw.get("imdb", {}), errors)
    im = IMDbConfig(enabled=s.bool("enabled", True))
    s.warn_unknown(warnings)

    s = _Section("email", raw.get("email", {}), errors)
    em = EmailConfig(enabled=s.bool("enabled", False), address=s.str("address"),
                     smtp_host=s.str("smtp_host", "smtp.gmail.com"), smtp_port=s.int("smtp_port", 587, minimum=1))
    if em.enabled and "@" not in em.address:
        errors.append("[email] address must be an e-mail address when enabled = true")
    s.warn_unknown(warnings)

    s = _Section("translate", raw.get("translate", {}), errors)
    tr = TranslateConfig(engine=s.choice("engine", "google", TRANSLATE_ENGINES), deepl_key=s.str("deepl_key"),
                         folder=s.str("folder"))
    if tr.engine == "deepl" and not tr.deepl_key:
        errors.append('[translate] engine = "deepl" needs deepl_key')
    s.warn_unknown(warnings)

    s = _Section("opensubtitles", raw.get("opensubtitles", {}), errors)
    osub = OpenSubtitlesConfig(api_key=s.str("api_key"), username=s.str("username"))
    s.warn_unknown(warnings)

    s = _Section("jellyfin", raw.get("jellyfin", {}), errors)
    jf = JellyfinConfig(address=s.str("address").strip(), username=s.str("username").strip())
    s.warn_unknown(warnings)

    if errors:
        raise ConfigError("Invalid configuration:\n  - " + "\n  - ".join(errors))
    if paths.series_dir is None:
        paths.series_dir = paths.output_dir
    return Config(paths=paths, makemkv=mk, languages=langs, handbrake=hb, behavior=bh,
                  series=se, thediscdb=db, tmdb=tm, imdb=im, email=em, translate=tr,
                  opensubtitles=osub, jellyfin=jf), warnings
