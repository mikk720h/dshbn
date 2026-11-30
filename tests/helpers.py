"""Shared test helpers: stub tools, synthetic discs, temporary state dirs."""

import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from discrip.config import Config, parse_config
from discrip.robot import (AP_CHAPTER_COUNT, AP_CODEC_ID, AP_DISK_SIZE_BYTES, AP_DURATION, AP_LANG_CODE,
                           AP_SEGMENTS_COUNT, AP_SEGMENTS_MAP, AP_SOURCE_FILE, AP_TYPE, AP_VOLUME_NAME,
                           DiscInfo, Stream, Title)
from discrip.tools import Tool

HERE = Path(__file__).resolve().parent
STUBS = HERE / "stubs"
FIXTURES = HERE / "fixtures"


def stub_tool(name: str, script: str) -> Tool:
    return Tool(name, (sys.executable, str(STUBS / script)))


def stub_cmdline(script: str) -> str:
    """A config-file value that runs a stub (tools.find_tool accepts command lines)."""
    return f'"{sys.executable}" "{STUBS / script}"'


def hms(seconds: int) -> str:
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def make_title(tid: int, duration: int, *, chapters: int = 20, source: str | None = None,
               segments: list[int] | None = None, audio=("eng",), subs=("eng",), size: int | None = None) -> Title:
    t = Title(tid)
    t.attrs[AP_DURATION] = hms(duration)
    t.attrs[AP_CHAPTER_COUNT] = str(chapters)
    t.attrs[AP_SOURCE_FILE] = source or f"{800 + tid:05d}.mpls"
    t.attrs[AP_DISK_SIZE_BYTES] = str(size if size is not None else duration * 4_000_000)
    if segments is not None:
        t.attrs[AP_SEGMENTS_MAP] = ",".join(map(str, segments))
        t.attrs[AP_SEGMENTS_COUNT] = str(len(segments))
    streams = [("Video", "", "V_MPEG4/ISO/AVC")]
    streams += [("Audio", a, "A_AC3") for a in audio]
    streams += [("Subtitles", s, "S_HDMV/PGS") for s in subs]
    for i, (typ, lang, codec) in enumerate(streams):
        s = Stream(i, {AP_TYPE: typ, AP_CODEC_ID: codec})
        if lang:
            s.attrs[AP_LANG_CODE] = lang
        t.streams.append(s)
    return t


def make_disc(titles: list[Title], label: str = "TEST_DISC") -> DiscInfo:
    info = DiscInfo(attrs={AP_VOLUME_NAME: label, 2: label.title()})
    info.titles = titles
    info.title_count = len(titles)
    return info


@contextmanager
def temp_home():
    """A throwaway DISCRIP_HOME so tests never touch the real config/state dirs."""
    with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"DISCRIP_HOME": d}):
        yield Path(d)


def make_config(base: Path, **sections) -> Config:
    raw = {
        "paths": {"rip_dir": str(base / "rips"), "output_dir": str(base / "movies"), "series_dir": str(base / "tv")},
        "makemkv": {"settings_file": str(base / "makemkv" / "settings.conf")},
        "handbrake": {"preset_file": str(base / "preset.json"), "preset_name": "My Preset",
                      "grayscale_for_bw": False},                       # never starts VLC in tests
        "thediscdb": {"enabled": False},
        "imdb": {"enabled": False},          # never downloads in tests
        "behavior": {"eject_when_done": False, "check_playback": False},   # never starts VLC in tests
    }
    for name, values in sections.items():
        raw.setdefault(name, {}).update(values)
    cfg, _ = parse_config(raw, base)
    return cfg
