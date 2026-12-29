"""Parser for makemkvcon robot-mode (-r) output."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Attribute ids (from MakeMKV's apdefs.h)
AP_TYPE = 1
AP_NAME = 2
AP_LANG_CODE = 3
AP_LANG_NAME = 4
AP_CODEC_ID = 5
AP_CODEC_SHORT = 6
AP_CODEC_LONG = 7
AP_CHAPTER_COUNT = 8
AP_DURATION = 9
AP_DISK_SIZE = 10
AP_DISK_SIZE_BYTES = 11
AP_BITRATE = 13
AP_AUDIO_CHANNELS = 14
AP_ANGLE = 15                 # 1, 2...: one playlist filmed or drawn in several versions
AP_SOURCE_FILE = 16
AP_STREAM_FLAGS = 22
AP_SEGMENTS_COUNT = 25
AP_SEGMENTS_MAP = 26
AP_OUTPUT_FILE = 27
AP_METADATA_LANG_CODE = 28
AP_TREE_INFO = 30
AP_VOLUME_NAME = 32
AP_ORDER_WEIGHT = 33
AP_MKV_FLAGS_TEXT = 39
AP_CHANNEL_LAYOUT = 40

# Stream flags (ap_iaStreamFlags)
FLAG_DIRECTORS_COMMENTS = 1
FLAG_ALT_DIRECTORS_COMMENTS = 2
FLAG_VISUALLY_IMPAIRED = 4
FLAG_CORE_AUDIO = 256
FLAG_SECONDARY_AUDIO = 512
FLAG_HAS_CORE_AUDIO = 1024
FLAG_DERIVED = 2048
FLAG_FORCED_SUBTITLES = 4096

# Drive states (DRV second field)
DRIVE_EMPTY_CLOSED = 0
DRIVE_EMPTY_OPEN = 1
DRIVE_INSERTED = 2
DRIVE_LOADING = 3
DRIVE_NO_DRIVE = 256
DRIVE_UNMOUNTING = 257

UNTAGGED = {"", "und", "zxx", "mis"}


def split_fields(payload: str) -> list[str]:
    """Split a robot-mode payload on commas, honouring "quoted" strings with \\-escapes."""
    out: list[str] = []
    cur: list[str] = []
    in_q = False
    i, n = 0, len(payload)
    while i < n:
        c = payload[i]
        if in_q:
            if c == "\\" and i + 1 < n:
                cur.append(payload[i + 1])
                i += 1
            elif c == '"':
                in_q = False
            else:
                cur.append(c)
        elif c == '"':
            in_q = True
        elif c == ",":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


def parse_line(line: str) -> tuple[str, list[str]] | None:
    m = re.match(r"^([A-Z]{3,6}):(.*)$", line.strip())
    if not m:
        return None
    return m.group(1), split_fields(m.group(2))


def _int(s: str, default: int = 0) -> int:
    try:
        return int(s)
    except (TypeError, ValueError):
        return default


def parse_duration(s: str) -> int:
    """'2:16:37' -> seconds."""
    parts = [p for p in s.strip().split(":") if p != ""]
    total = 0
    for p in parts:
        if not p.isdigit():
            return 0
        total = total * 60 + int(p)
    return total


def parse_segments(seg_map: str) -> list[int]:
    """'983,985,984' -> [983, 985, 984]; also expands 'a-b' ranges. [] if unparseable."""
    out: list[int] = []
    for part in (seg_map or "").split(","):
        part = part.strip()
        if not part:
            continue
        if part.isdigit():
            out.append(int(part))
        elif re.fullmatch(r"\d+-\d+", part):
            a, b = (int(x) for x in part.split("-"))
            if b < a or b - a > 10000:
                return []
            out.extend(range(a, b + 1))
        else:
            return []
    return out


# --------------------------------------------------------------------------- data

@dataclass
class Drive:
    index: int
    state: int
    flags: int
    drive_name: str
    disc_name: str
    device: str

    @property
    def present(self) -> bool:
        return self.state != DRIVE_NO_DRIVE and bool(self.drive_name or self.device)

    @property
    def has_disc(self) -> bool:
        return self.state == DRIVE_INSERTED

    @property
    def source(self) -> str:
        return f"disc:{self.index}"


@dataclass
class Stream:
    index: int
    attrs: dict[int, str] = field(default_factory=dict)

    @property
    def type(self) -> str:
        t = self.attrs.get(AP_TYPE, "").lower()
        if t.startswith("video"):
            return "video"
        if t.startswith("audio"):
            return "audio"
        if t.startswith("subtitle"):
            return "subtitle"
        return t or "unknown"

    @property
    def lang(self) -> str:
        return self.attrs.get(AP_LANG_CODE, "").strip().lower()

    @property
    def untagged(self) -> bool:
        return self.lang in UNTAGGED

    @property
    def flags(self) -> int:
        return _int(self.attrs.get(AP_STREAM_FLAGS, "0"))

    @property
    def codec(self) -> str:
        return self.attrs.get(AP_CODEC_SHORT) or self.attrs.get(AP_CODEC_ID, "")

    @property
    def is_mvc(self) -> bool:
        return "MVC" in self.attrs.get(AP_CODEC_ID, "").upper()

    @property
    def is_core(self) -> bool:
        return bool(self.flags & FLAG_CORE_AUDIO)

    @property
    def forced(self) -> bool:
        return bool(self.flags & FLAG_FORCED_SUBTITLES)

    def describe(self) -> str:
        bits = [self.type, self.lang or "untagged"]
        if self.attrs.get(AP_LANG_NAME):
            bits[1] += f" ({self.attrs[AP_LANG_NAME]})"
        if self.codec:
            bits.append(self.codec)
        if self.attrs.get(AP_CHANNEL_LAYOUT):
            bits.append(self.attrs[AP_CHANNEL_LAYOUT])
        if self.is_core:
            bits.append("core")
        if self.forced:
            bits.append("forced")
        if self.commentary:
            bits.append("commentary")
        if self.flags & FLAG_VISUALLY_IMPAIRED:
            bits.append("audio description")
        if self.flags & FLAG_SECONDARY_AUDIO:
            bits.append("secondary")
        name = self.attrs.get(AP_NAME, "").strip()
        if name and name.lower() not in " / ".join(bits).lower():
            bits.append(f'"{name}"')
        return " / ".join(bits)

    @property
    def commentary(self) -> bool:
        return bool(self.flags & (FLAG_DIRECTORS_COMMENTS | FLAG_ALT_DIRECTORS_COMMENTS)) or \
            "comment" in self.attrs.get(AP_NAME, "").lower()


@dataclass
class Title:
    id: int
    attrs: dict[int, str] = field(default_factory=dict)
    streams: list[Stream] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.attrs.get(AP_NAME, "")

    @property
    def duration(self) -> int:
        return parse_duration(self.attrs.get(AP_DURATION, ""))

    @property
    def size_bytes(self) -> int:
        return _int(self.attrs.get(AP_DISK_SIZE_BYTES, "0"))

    @property
    def size_human(self) -> str:
        return self.attrs.get(AP_DISK_SIZE, "")

    @property
    def chapters(self) -> int:
        return _int(self.attrs.get(AP_CHAPTER_COUNT, "0"))

    @property
    def output_file(self) -> str:
        return self.attrs.get(AP_OUTPUT_FILE, "")

    @property
    def source_file(self) -> str:
        return self.attrs.get(AP_SOURCE_FILE, "")

    @property
    def angle(self) -> int:
        """1, 2... for a title that is one angle of its playlist; 0 when it has only one."""
        return _int(self.attrs.get(AP_ANGLE, "0"))

    @property
    def segment_map(self) -> str:
        return self.attrs.get(AP_SEGMENTS_MAP, "")

    @property
    def segments(self) -> list[int]:
        """Segment numbers in play order; [] if the map isn't a plain number list."""
        return parse_segments(self.segment_map)

    @property
    def segment_count(self) -> int:
        return _int(self.attrs.get(AP_SEGMENTS_COUNT, "0")) or len(self.segments)

    def stream(self, idx: int) -> Stream:
        while len(self.streams) <= idx:
            self.streams.append(Stream(len(self.streams)))
        return self.streams[idx]


@dataclass
class Message:
    code: int
    flags: int
    text: str


@dataclass
class DiscInfo:
    attrs: dict[int, str] = field(default_factory=dict)
    titles: list[Title] = field(default_factory=list)
    title_count: int = 0
    drives: list[Drive] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)
    raw_lines: list[str] = field(default_factory=list, repr=False)

    @property
    def name(self) -> str:
        return self.attrs.get(AP_NAME, "")

    @property
    def volume_name(self) -> str:
        return self.attrs.get(AP_VOLUME_NAME, "")

    @property
    def label(self) -> str:
        """Best name to derive a movie title from."""
        return self.volume_name or self.name

    def title(self, tid: int) -> Title:
        for t in self.titles:
            if t.id == tid:
                return t
        t = Title(tid)
        self.titles.append(t)
        return t

    @property
    def version(self) -> str:
        for m in self.messages:
            mm = re.search(r"MakeMKV v(\d+(?:\.\d+)+)", m.text)
            if mm:
                return mm.group(1)
        return ""


def parse_info(lines) -> DiscInfo:
    info = DiscInfo()
    for line in lines:
        line = line.rstrip("\r\n")
        info.raw_lines.append(line)
        parsed = parse_line(line)
        if not parsed:
            continue
        kind, f = parsed
        if kind == "DRV" and len(f) >= 7:
            info.drives.append(Drive(_int(f[0]), _int(f[1]), _int(f[3]), f[4], f[5], f[6]))
        elif kind == "TCOUNT" and f:
            info.title_count = _int(f[0])
        elif kind == "CINFO" and len(f) >= 3:
            info.attrs[_int(f[0])] = f[2]
        elif kind == "TINFO" and len(f) >= 4:
            info.title(_int(f[0])).attrs[_int(f[1])] = f[3]
        elif kind == "SINFO" and len(f) >= 5:
            info.title(_int(f[0])).stream(_int(f[1])).attrs[_int(f[2])] = f[4]
        elif kind == "MSG" and len(f) >= 4:
            info.messages.append(Message(_int(f[0]), _int(f[1]), f[3]))
    info.titles.sort(key=lambda t: t.id)
    return info


def parse_drives(lines) -> list[Drive]:
    return [d for d in parse_info(lines).drives if d.present]


@dataclass
class ProgressState:
    """Tracks PRGV / PRGT / PRGC lines during a rip."""
    current_title: str = ""   # PRGT: overall operation name
    current_task: str = ""    # PRGC: current sub-operation
    current: float = 0.0      # fraction of the current sub-operation
    total: float = 0.0        # fraction of the whole operation

    def feed(self, line: str) -> bool:
        """Returns True if the line was a progress line."""
        parsed = parse_line(line)
        if not parsed:
            return False
        kind, f = parsed
        if kind == "PRGV" and len(f) >= 3:
            mx = _int(f[2], 65536) or 65536
            self.current = _int(f[0]) / mx
            self.total = _int(f[1]) / mx
            return True
        if kind == "PRGT" and len(f) >= 3:
            self.current_title = f[2]
            return True
        if kind == "PRGC" and len(f) >= 3:
            self.current_task = f[2]
            return True
        return False


def message_text(line: str) -> Message | None:
    parsed = parse_line(line)
    if parsed and parsed[0] == "MSG" and len(parsed[1]) >= 4:
        f = parsed[1]
        return Message(_int(f[0]), _int(f[1]), f[3])
    return None
