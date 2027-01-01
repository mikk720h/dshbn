"""Pieces of the DiscRip window: rows, steps, sizes and colours, kept apart from Qt where they can be.

Colours mean one thing each: green = done, blue = working (ripping or encoding), grey = waiting,
red = failed or missing. Green is never used for something still in progress.

The pure helpers (disc_steps, disc_rows, box_states) take plain data and are tested on their own.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIntValidator, QPainter, QPen
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QSizePolicy, QWidget

from discrip.jobqueue import DONE, FAILED, PENDING, RUNNING

DONE_C, WORK_C, WAIT_C, BAD_C = "#2e9d42", "#3b82f6", "#888888", "#d23f3f"
MARK_C = "#f5b301"                  # yellow: something you wrote waits for you (not a state of a disc or file)
STATE_COLORS = {"done": DONE_C, "now": WORK_C, "todo": WAIT_C, "failed": BAD_C}
RUN_BAR_STYLE = ("QProgressBar { border: 1px solid #888; border-radius: 3px; text-align: center; }"
                 f"QProgressBar::chunk {{ background-color: {WORK_C}; }}")


def _no_poster_icon():
    """A plain grey card where TMDB has no poster, so the row isn't just a gap."""
    from PySide6.QtGui import QIcon, QPainter, QPixmap
    pix = QPixmap(46, 66)
    pix.fill(QColor(WAIT_C))
    p = QPainter(pix)
    p.setPen(QColor("white"))
    p.drawText(pix.rect(), Qt.AlignCenter, "no\nposter")
    p.end()
    return QIcon(pix)


def _fresh(path) -> bool:
    from discrip.series import poster_fresh
    return poster_fresh(path)


def chip_style(state: str) -> str:
    c = QColor(STATE_COLORS.get(state, WAIT_C))
    return (f"QLabel {{ background-color: rgba({c.red()},{c.green()},{c.blue()},40); color: {c.name()};"
            " border-radius: 4px; padding: 2px 8px; }")


# --------------------------------------------------------------------------- the steps of a disc

def disc_steps(disc: dict | None, jobs) -> list[tuple[str, str]]:
    """[(text, state)] for Scan › Identify › Review › Rip › Encode n of m › Done. state: done | now |
    todo | failed. `disc` is the window's record of the current disc (stage scan | rip | encode |
    done | failed | stopped, plus "identified", "reviewing", "reviewed", "jobs")."""
    if disc is None:
        return []
    stage = disc.get("stage", "scan")
    ident = bool(disc.get("identified"))
    mine = [j for j in jobs if j.id in (disc.get("jobs") or [])]
    finished = sum(j.status in (DONE, FAILED) for j in mine)
    failed = any(j.status == FAILED and not j.cancelled for j in mine)
    past_scan = stage != "scan"
    steps = [("Scan", "done" if past_scan or ident or disc.get("ready") else "now"),
             ("Identify", "done" if ident or past_scan else "todo")]
    if disc.get("reviewing"):
        steps.append(("Review", "now"))
    elif disc.get("reviewed") or past_scan:
        steps.append(("Review", "done"))
    else:
        steps.append(("Review", "todo"))
    if stage in ("failed", "stopped"):
        steps.append(("Rip failed" if stage == "failed" else "Rip stopped", "failed"))
        return steps
    steps.append(("Rip", "now" if stage == "rip" else ("done" if stage in ("encode", "done") else "todo")))
    enc_text = f"Encode {finished} of {len(mine)}" if mine else "Encode"
    if stage == "done" or (stage == "encode" and mine and finished == len(mine)):
        steps.append((enc_text, "failed" if failed else "done"))
        steps.append(("Done", "failed" if failed else "done"))
    else:
        steps.append((enc_text, "now" if stage == "encode" else "todo"))
        steps.append(("Done", "todo"))
    return steps


# --------------------------------------------------------------------------- the titles of a disc

_CODE_RE = re.compile(r"\bS(\d{2})E(\d{2,3})(?:-E(\d{2,3}))?\b")


def job_episodes(label: str) -> tuple[int, list[int]] | None:
    """'Firefly S01E01-E02 Serenity' -> (1, [1, 2])."""
    m = _CODE_RE.search(label or "")
    if not m:
        return None
    first = int(m.group(2))
    return int(m.group(1)), list(range(first, max(first, int(m.group(3) or first)) + 1))


def job_status(job, fraction: float | None = None) -> tuple[str, str]:
    """(text, state) of one encode job."""
    if job.status == DONE:
        return "In library", "done"
    if getattr(job, "cancelled", False):
        return "Ripped · encode cancelled", "todo"
    if job.status == FAILED:
        return "Encode failed", "failed"
    if job.status == RUNNING and getattr(job, "stage", "") in ("encoded", "checking"):
        step = getattr(job, "step", None)
        return f"{step.text} ({fmt_length(step.so_far()) or '0:00'})" if step else "Checking the file", "now"
    if job.status == RUNNING and getattr(job, "stage", "") == "moving":
        at = job.step.fraction if getattr(job, "step", None) else None
        return "Moving to the library" + (f" {at * 100:.0f}%" if at is not None else ""), "now"
    if job.status == RUNNING and fraction is None and getattr(job, "step", None):
        return "Getting ready to encode", "now"
    if job.status == RUNNING:
        return (f"Encoding {fraction * 100:.0f}%" if fraction is not None else "Encoding"), "now"
    if job.status == "held":
        return "Ripped · naming waits for review", "todo"
    return "Ripped · waiting to encode", "todo"


def fmt_length(seconds: int) -> str:
    """43:58, or 1:52:10 for a film."""
    if not seconds:
        return ""
    h, rest = divmod(int(seconds), 3600)
    return f"{h}:{rest // 60:02d}:{rest % 60:02d}" if h else f"{rest // 60}:{rest % 60:02d}"


def fmt_size(n: int) -> str:
    return f"{n / 1024 ** 3:.2f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB" if n else ""


TWO_LETTERS = {"dan": "DA", "eng": "EN", "swe": "SV", "nor": "NO", "ger": "DE", "deu": "DE", "fre": "FR",
               "fra": "FR", "spa": "ES", "ita": "IT", "jpn": "JA", "fin": "FI", "dut": "NL", "nld": "NL",
               "por": "PT", "pol": "PL", "rus": "RU", "chi": "ZH", "zho": "ZH", "kor": "KO"}
CODECS = {"AC3": "Dolby Digital", "E-AC3": "Dolby Digital Plus", "EAC3": "Dolby Digital Plus",
          "TRUEHD": "Dolby TrueHD", "DTS": "DTS", "DTSHD": "DTS-HD", "DTS-HD": "DTS-HD", "DTS-HDMA": "DTS-HD MA",
          "LPCM": "PCM", "PCM": "PCM", "AAC": "AAC", "MP2": "MPEG audio", "FLAC": "FLAC", "DD": "Dolby Digital",
          "DD+": "Dolby Digital Plus", "DDPLUS": "Dolby Digital Plus"}


def channels(stream) -> str:
    """'5.1', '2.0' ... of an audio stream ('' when MakeMKV doesn't say)."""
    from discrip.robot import AP_AUDIO_CHANNELS, AP_CHANNEL_LAYOUT
    layout = stream.attrs.get(AP_CHANNEL_LAYOUT, "").strip().lower()
    m = re.match(r"(\d+\.\d+)", layout)
    if m:
        return m.group(1)
    n = stream.attrs.get(AP_AUDIO_CHANNELS, "")
    n = int(n) if str(n).isdigit() else {"mono": 1, "stereo": 2}.get(layout, 0)
    return {1: "1.0", 2: "2.0", 3: "2.1", 6: "5.1", 7: "6.1", 8: "7.1"}.get(n, "")


def lang2(code: str) -> str:
    return TWO_LETTERS.get(code, (code or "??")[:2].upper())


def audio_short(streams) -> str:
    """'EN 5.1 · DA 2.0': a title's audio tracks in a few letters."""
    return " · ".join(" ".join(x for x in (lang2(s.lang), channels(s)) if x) for s in streams)


def track_text(stream) -> str:
    """'English · Dolby Digital 5.1', 'English · Commentary 2.0', 'English · forced only'."""
    from discrip.tracks import lang_name
    name = lang_name(stream.lang) if stream.lang else "Untagged"
    if stream.type == "subtitle":
        return f"{name} · forced only" if stream.forced else name
    if stream.commentary:
        return " ".join(x for x in (f"{name} · Commentary", channels(stream)) if x)
    raw = (stream.codec or "").upper().replace(" ", "").removeprefix("A_")
    codec = CODECS.get(raw, stream.codec or "")
    return " · ".join(x for x in (name, " ".join(x for x in (codec, channels(stream)) if x)) if x)


def _left_out(note: str) -> str:
    """Why a title is left out, for the Becomes column: 'Same as t03', 'Play all (every episode in one)'."""
    note = (note or "").removeprefix("skipped:").strip().split(";")[0].strip()   # the rest: the tooltip
    m = re.match(r"duplicate of (\d+)", note)
    if m:
        return f"Same as t{int(m.group(1)):02d}"
    nice = {"play all": "Play all (every episode in one)", "extra (short)": "Short extra"}
    return nice.get(note, note[:1].upper() + note[1:])


def encoded_size(job) -> int:
    """The encoded file's size in bytes: the finished file once the encode is done, the part written
    so far while it encodes (HandBrake's '<name>.incomplete.<ext>'); 0 before (or when it's gone)."""
    if job is None or not getattr(job, "dst", "") or job.status not in (DONE, RUNNING):
        return 0
    from discrip.jobqueue import encoding_file
    path = Path(job.dst) if job.status == DONE else encoding_file(job)
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _with_encoded_size(row: dict, job, disc_bytes: int = 0) -> dict:
    """The Encoded column: the file's size so far while it encodes ('1.10 GB…'), its size when done
    ('1.42 GB'); the tooltip says how much of the disc's size that is."""
    n = encoded_size(job)
    if n:
        busy = job.status == RUNNING
        row["encoded"] = fmt_size(n) + ("…" if busy else "")
        share = f" · {n / disc_bytes * 100:.0f}% of the {fmt_size(disc_bytes)} on the disc" if disc_bytes else ""
        row["encoded_tip"] = ("Written so far" if busy else "The file in your library") + share
    return row


def _title_cells(t) -> dict:
    return {"tid": f"t{t.id:02d}", "length": fmt_length(t.duration), "size": fmt_size(t.size_bytes), "encoded": "",
            "chapters": str(t.chapters or ""), "audio_streams": [s for s in t.streams if s.type == "audio"],
            "disc_title": t}


_NO_TITLE = {"tid": "", "length": "", "size": "", "encoded": "", "chapters": "", "audio_streams": [],
             "disc_title": None}


def rip_order(plans, ripped, key) -> list:
    """The ticked plans still to rip, in the rip's own order: episodes, then extras, then what you added."""
    left = [p for p in plans if getattr(p, "include", False) and not (key and key(p.title) in ripped)]
    return sorted(left, key=lambda p: (getattr(p, "added", 0), getattr(p, "kind", "") == "extra"))


def disc_rows(plans, jobs, ripping: bool, rip_fraction: float = 0.0, enc_job_id: str = "",
              enc_fraction: float | None = None, key=None, show_all: bool = False, titles=(),
              scanned: bool = False, film_titles=None, added=()) -> list[dict]:
    """One row per title of the current disc: {"ep", "title", "minutes", "status", "state", "note",
    "pick", "becomes", "tid", "length", "size", "chapters", "audio_streams"}.
    plans: the episode review's plans (empty for a film disc: then the disc's encode jobs are the
    rows); jobs: the encode jobs of this disc; key(title) -> the job's title_key. show_all: every
    title left out too (and, from `titles`, the clips too short to be in the plans). scanned: the disc is only scanned,
    so its `titles` are the rows. film_titles: the ids of a film disc's own titles (None = not known yet); added: the
    titles you added to it while it ripped. Each row's "disc_title" is its title on the disc, for the right-click menu."""
    rows = []
    if scanned:
        return [{"ep": "", "title": "", "minutes": t.duration // 60, "status": "Not ripped", "state": "todo",
                 "note": "", "pick": False, "becomes": "Gets its name when you rip", **_title_cells(t)}
                for t in sorted(titles, key=lambda t: t.id)]
    by_key = {j.title_key: j for j in jobs if j.title_key}
    now, nxt = (rip_order(plans, by_key, key) + [None, None])[:2] if ripping else (None, None)
    for p in plans:
        if not p.include:
            if show_all or p.note.startswith("skipped") or p.kind == "extra":
                skipped = p.note.startswith("skipped") or not p.episode_title
                rows.append({"ep": "—" if p.kind != "extra" else "extra",
                             "title": p.episode_title or p.note.split(":")[0],
                             "minutes": p.title.duration // 60, "status": "left out", "state": "skip", "note": "",
                             "pick": False, "why": p.note,
                             "becomes": _left_out(p.note) if skipped else f"Extra · {p.episode_title}",
                             **_title_cells(p.title)})
            continue
        job = by_key.get(key(p.title)) if key else None
        ep = p.code.split("E", 1)[1] if p.kind == "episode" and "E" in p.code else p.kind
        ep = "-".join(part.lstrip("0") or "0" for part in ep.replace("-E", "-").split("-"))
        note = "check length" if "check:" in (p.note or "") else ""
        if job is not None:
            text, state = job_status(job, enc_fraction if job.id == enc_job_id else None)
        elif p is now:
            text, state = f"Ripping {rip_fraction * 100:.0f}%", "now"
        elif p is nxt:
            text, state = "Next to rip", "todo"
        else:
            text, state = "Waiting", "todo"
        if p.kind == "extra":
            becomes = f"Extra · {p.episode_title or 'extra'}"
        elif p.kind == "film":
            becomes = p.episode_title or p.suggested or "Film"
        else:
            becomes = " ".join(x for x in (p.code, p.episode_title) if x)
        rows.append(_with_encoded_size(
            {"ep": ep, "title": p.episode_title, "minutes": p.title.duration // 60, "status": text,
             "state": state, "note": note, "pick": True, "becomes": becomes, **_title_cells(p.title)}, job,
            p.title.size_bytes))
    if plans and show_all:
        planned = {p.title.id for p in plans}
        for t in sorted(titles, key=lambda t: t.id):
            if t.id not in planned:
                rows.append({"ep": "—", "title": "", "minutes": t.duration // 60, "status": "left out",
                             "state": "skip", "note": "", "pick": False, "becomes": "Short clip",
                             **_title_cells(t)})
    if not plans:
        by_title = {key(t): t for t in titles} if key else {}
        for j in jobs:
            text, state = job_status(j, enc_fraction if j.id == enc_job_id else None)
            rows.append(_with_encoded_size(
                {"ep": "", "title": j.label, "minutes": (j.expected_duration or 0) // 60, "status": text,
                 "state": state, "note": j.flag and "check", "pick": True, "becomes": j.label,
                 **_NO_TITLE, "disc_title": by_title.get(j.title_key),
                 "length": fmt_length(j.expected_duration or 0)}, j))
        ripped = {j.title_key for j in jobs}
        own = [t for t in titles if t.id in (film_titles or ()) and key(t) not in ripped]
        extra = [t for t in added if key(t) not in ripped]
        for i, t in enumerate(extra):
            first = ripping and not own and i == 0          # the film's own titles go first
            rows.append({"ep": "", "title": "", "minutes": t.duration // 60, "pick": True, "note": "",
                         "becomes": "Extra (added by you)", "state": "now" if first else "todo",
                         "status": f"Ripping {rip_fraction * 100:.0f}%" if first else "Waiting", **_title_cells(t)})
        if show_all and film_titles:
            mine = {*film_titles, *(t.id for t in added)}
            rows += [{"ep": "—", "title": "", "minutes": t.duration // 60, "status": "left out", "state": "skip",
                      "note": "", "pick": False, "becomes": "Not picked", **_title_cells(t)}
                     for t in sorted(titles, key=lambda t: t.id) if t.id not in mine and key(t) not in ripped]
        if ripping and not (extra and film_titles and not own):
            rows.insert(len(jobs), {"ep": "", "title": "next title", "minutes": 0, "pick": True, "becomes": "next title",
                         "status": f"Ripping {rip_fraction * 100:.0f}%", "state": "now", "note": "", **_NO_TITLE})
    return rows


def make_pill_delegate(parent=None):
    """A table delegate that paints a cell's text as a rounded pill: green done, blue working, red
    trouble, grey waiting; 'left out' as plain grey text. The row's state is in Qt.UserRole."""
    from PySide6.QtCore import QRectF
    from PySide6.QtWidgets import QStyledItemDelegate

    class _Pill(QStyledItemDelegate):
        def paint(self, p, option, index):
            text = index.data() or ""
            state = index.data(Qt.UserRole) or ""
            if not text:
                return super().paint(p, option, index)
            colour = QColor({"done": DONE_C, "now": WORK_C, "failed": BAD_C}.get(state, WAIT_C))
            p.save()
            p.setRenderHint(QPainter.Antialiasing)
            fm = option.fontMetrics
            w = fm.horizontalAdvance(text) + 18
            h = fm.height() + 6
            r = option.rect
            box = QRectF(r.left() + 4, r.center().y() - h / 2, w, h)
            if state == "skip":
                p.setPen(colour)
                p.drawText(box, Qt.AlignCenter, text)
            else:
                fill = QColor(colour)
                fill.setAlpha(50)
                p.setPen(Qt.NoPen)
                p.setBrush(fill)
                p.drawRoundedRect(box, h / 2, h / 2)
                dark = option.palette.base().color().lightness() < 128
                p.setPen(colour.lighter(135) if dark else colour.darker(125))
                p.drawText(box, Qt.AlignCenter, text)
            p.restore()

        def sizeHint(self, option, index):
            s = super().sizeHint(option, index)
            s.setWidth(s.width() + 26)
            s.setHeight(max(s.height(), option.fontMetrics.height() + 14))
            return s

    return _Pill(parent)


class TrackCard(QWidget):
    """'Audio kept' / 'Subtitles kept': every track of the disc's main title, ticked when it's kept."""

    def __init__(self, title: str, parent=None):
        from PySide6.QtWidgets import QFrame, QVBoxLayout
        super().__init__(parent)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        frame = QFrame()
        frame.setObjectName("card")
        outer.addWidget(frame)
        self._lay = QVBoxLayout(frame)
        self._lay.setContentsMargins(12, 10, 12, 10)
        self._lay.setSpacing(6)
        head = QLabel(title)
        f = head.font()
        f.setBold(True)
        head.setFont(f)
        self._lay.addWidget(head)
        self._rows: list[QWidget] = []
        self._key = object()
        self.texts: list[str] = []

    def show_tracks(self, tracks: list[tuple[str, bool, str]], key=None):
        """tracks: (text, kept, tag): tag = 'original', 'forced' ... or ''."""
        from PySide6.QtWidgets import QCheckBox
        if key is not None and key == self._key:
            return
        self._key = key
        for w in self._rows:
            w.setParent(None)
            w.deleteLater()
        self._rows = []
        self.texts = [t for t, _, _ in tracks]
        for text, kept, tag in tracks or [("No tracks", False, "")]:
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            box = QCheckBox(text)
            box.setChecked(kept)
            box.setAttribute(Qt.WA_TransparentForMouseEvents)      # shows what is kept (Settings > Languages)
            box.setFocusPolicy(Qt.NoFocus)
            if not kept:
                box.setStyleSheet(f"color: {WAIT_C};")
            rl.addWidget(box, 1)
            if tag:
                t = QLabel(tag)
                t.setStyleSheet("background-color: palette(alternate-base); border-radius: 6px; padding: 1px 7px;"
                                f" color: {WAIT_C};")
                rl.addWidget(t)
            self._lay.addWidget(row)
            self._rows.append(row)


# --------------------------------------------------------------------------- box set

def box_states(session, jobs, library=None) -> tuple[list[tuple[int, str]], str]:
    """([(episode, state)], 'next: …') for the box-set squares of a series session. done = encoded
    (in your library), now = ripped or being worked on, todo = not ripped yet. With `library` (the
    episode numbers whose files are in your library) an episode is done only when its file is there."""
    if session is None:
        return [], ""
    ripped = {n for d in session.discs.values() for n in d.get("episodes", [])}
    show_jobs = [j for j in jobs if j.kind == "episode" and (j.label or "").startswith(session.show)]
    state: dict[int, str] = {}
    for j in show_jobs:
        found = job_episodes(j.label)
        if not found or found[0] != session.season:
            continue
        for n in found[1]:
            if j.status == DONE:
                state.setdefault(n, "done")
            else:
                state[n] = "failed" if j.status == FAILED else "now"
    from discrip.series import titled_episodes
    total = max([titled_episodes(session), session.next_episode - 1, *ripped, *state, 0])
    have = ripped if library is None else set(library)
    if library is not None:
        state = {n: st for n, st in state.items() if st != "done"}
    squares = [(n, state.get(n, "done" if n in have else "todo")) for n in range(1, total + 1)]
    nxt = f"next: episode {session.next_episode}"
    if session.box_discs:
        have = {d.get("disc") for d in session.discs.values() if d.get("disc")}
        left = [n for n in range(1, session.box_discs + 1) if n not in have]
        nxt = f"next: disc {left[0]} of {session.box_discs}" if left else "box set ripped"
    return squares, nxt


class RipSpeed:
    """How fast the drive is reading, over the last 10 seconds. `sample()` -> bytes per second, or
    None (nothing being read). `progress()` -> (title, bytes read so far) from MakeMKV's own progress
    and the title's size; without it, the growth of the file MakeMKV is writing (Windows often
    reports a file that is still being written at its old size, so that is only the fallback)."""

    WINDOW = 10.0

    def __init__(self, folder, clock=None, progress=None):
        import time
        self.folder = Path(folder)
        self.clock = clock or time.monotonic
        self.progress = progress
        self.points: list[tuple[float, int]] = []
        self.file = None

    def _newest(self):
        try:
            files = [f for f in self.folder.rglob("*.mkv") if f.is_file() and ".encoding" not in f.parts]
            return max(files, key=lambda f: f.stat().st_mtime) if files else None
        except OSError:
            return None

    def reset(self):
        self.points, self.file = [], None

    def sample(self) -> float | None:
        now = self.clock()
        done = self.progress() if self.progress else None
        if done is not None:
            f, size = done
        else:
            f = self._newest()
            if f is None:
                self.reset()
                return None
            try:
                size = f.stat().st_size
            except OSError:
                return None
        if f != self.file:                      # a new title started: start counting again
            self.file, self.points = f, []
        self.points = [(t, b) for t, b in self.points if now - t <= self.WINDOW] + [(now, size)]
        (t0, b0), (t1, b1) = self.points[0], self.points[-1]
        if t1 - t0 < 2 or b1 < b0:
            return None
        return (b1 - b0) / (t1 - t0)


class SlowWatch:
    """Notices that the drive reads much slower than it did a few minutes ago on the same title: a dirty disc
    or a scratch, before MakeMKV has to give up on it. `feed(title, bytes per second)` -> how fast it reads
    now as a part of before (0.2 = a fifth) when that is news, else None. Once for each title."""

    BEFORE, NOW, SLOW = 300.0, 75.0, 0.35

    def __init__(self, clock=None):
        import time
        self.clock = clock or time.monotonic
        self.title, self.points, self.told = None, [], False

    def feed(self, title, bps: float | None) -> float | None:
        if title != self.title:
            self.title, self.points, self.told = title, [], False
        if title is None or bps is None or self.told:
            return None
        now = self.clock()
        self.points = [(t, b) for t, b in self.points if now - t <= self.BEFORE + self.NOW] + [(now, bps)]
        late = [b for t, b in self.points if now - t <= self.NOW]
        early = [b for t, b in self.points if now - t > self.NOW]
        if len(early) < 5 or len(late) < 5 or now - self.points[0][0] < 2 * self.NOW:
            return None
        was = sorted(early)[len(early) // 2]
        part = sum(late) / len(late) / was if was > 0 else 1.0
        if part >= self.SLOW:
            return None
        self.told = True
        return part


ONE_X = {"dvd": 1_385_000, "bluray": 4_500_000}    # bytes a second at the disc's 1x speed


def times_speed(bps: float | None, disc_format: str) -> str:
    """'6.1×': the drive's speed as a multiple of the disc's 1x ('' when either is unknown)."""
    one = ONE_X["dvd"] if disc_format.startswith("DVD") else ONE_X["bluray"] if disc_format.startswith("Blu") else 0
    return f"{bps / one:.1f}×" if bps and one and bps >= 50_000 else ""


def drive_kind(drive_name: str) -> str:
    """'BD-RE drive', 'DVD-RW drive' ... from MakeMKV's long drive name ('BD-RE HL-DT-ST BD-RE WH16NS60')."""
    up = (drive_name or "").upper()
    for kind in ("BD-RE", "BD-R", "BD-ROM", "DVD-RW", "DVD+RW", "DVD-RAM", "DVD-ROM", "DVD-R", "DVD+R", "CD-RW",
                 "CD-ROM"):
        if kind in up:
            return f"{kind} drive"
    return "Drive"


class DriveCard(QWidget):
    """A drive in the studio's Drives list: the disc in it (turning while it is read, a dashed circle
    when the drive is empty), the drive's name, the disc's name and what's happening."""

    def __init__(self, parent=None):
        from PySide6.QtWidgets import QFrame, QVBoxLayout
        super().__init__(parent)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.frame = QFrame()
        self.frame.setObjectName("card")
        outer.addWidget(self.frame)
        row = QHBoxLayout(self.frame)
        row.setContentsMargins(10, 8, 10, 8)
        row.setSpacing(10)
        self.disc = SpinningDisc(40)
        row.addWidget(self.disc, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.name = QLabel("")
        f = self.name.font()
        f.setBold(True)
        self.name.setFont(f)
        self.sub = QLabel("")
        self.sub.setWordWrap(True)
        self.sub.setStyleSheet("color: palette(placeholder-text);")
        self.state = QLabel("")
        self.state.setWordWrap(True)
        for w in (self.name, self.sub, self.state):
            col.addWidget(w)
        row.addLayout(col, 1)

    def show_drive(self, title: str, sub: str, state: str, disc: str, colour: str = ""):
        """disc: 'spinning' | 'still' | 'empty'."""
        self.name.setText(title)
        self.sub.setText(sub)
        self.sub.setVisible(bool(sub))
        self.state.setText(state)
        self.state.setStyleSheet(f"color: {colour};" if colour else "color: palette(placeholder-text);")
        self.disc.set_state(disc)


class StatRow(QWidget):
    """Small labelled numbers under a progress bar: Speed · Time left · Re-reads · Started."""

    def __init__(self, names, parent=None):
        from PySide6.QtWidgets import QGridLayout
        super().__init__(parent)
        g = QGridLayout(self)
        g.setContentsMargins(0, 4, 0, 0)
        g.setHorizontalSpacing(18)
        g.setVerticalSpacing(0)
        self.values = {}
        for i, name in enumerate(names):
            t = QLabel(name)
            t.setStyleSheet("color: palette(placeholder-text);")
            v = QLabel("–")
            f = v.font()
            f.setFamily("Consolas")
            f.setStyleHint(f.StyleHint.Monospace)
            v.setFont(f)
            g.addWidget(t, 0, i)
            g.addWidget(v, 1, i)
            g.setColumnStretch(i, 1)
            self.values[name] = v

    def show_values(self, values: dict):
        for name, v in self.values.items():
            if name in values:
                v.setText(values[name] or "–")

    def clear(self):
        for v in self.values.values():
            v.setText("–")


def fmt_speed(bps: float | None) -> str:
    """'12 MB/s' ('' when unknown); 'stalled' when nothing came in."""
    if bps is None:
        return ""
    if bps < 50_000:
        return "stalled"
    return f"{bps / 1e6:.0f} MB/s" if bps >= 10e6 else f"{bps / 1e6:.1f} MB/s"


# --------------------------------------------------------------------------- widgets

class PopMark(QWidget):
    """A question mark that pops in, stays a moment and pops out again, over and over, so it isn't overlooked.
    It keeps its place when it is out, so nothing beside it moves."""

    clicked = Signal()
    IN, STAY, OUT, GONE = 0.35, 1.4, 0.25, 0.6       # seconds

    def __init__(self, size: int = 32, parent=None):
        from PySide6.QtCore import QTimer
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("Something is in your notes")
        self.scale, self._start = 1.0, 0.0
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, event):
        self._start = time.monotonic()
        self._tick()
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def at(self, seconds: float) -> tuple[float, float]:
        """(how big it is, 0 to a little over 1; seconds until it must be drawn again)."""
        t = seconds % (self.IN + self.STAY + self.OUT + self.GONE)
        if t < self.IN:
            x = t / self.IN - 1
            return max(1 + 2.7 * x ** 3 + 1.7 * x ** 2, 0.0), 0.03       # a little too big, then back
        t -= self.IN
        if t < self.STAY:
            return 1.0, self.STAY - t
        t -= self.STAY
        if t < self.OUT:
            return 1 - t / self.OUT, 0.03
        return 0.0, self.GONE - (t - self.OUT)

    def _tick(self) -> None:
        self.scale, wait = self.at(time.monotonic() - self._start)
        self._timer.start(max(int(wait * 1000), 10))
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

    def paintEvent(self, _event):
        if self.scale <= 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(self.width() / 2, self.height() / 2)
        p.scale(self.scale, self.scale)
        r = self.width() / 2 * 0.86                       # room for the moment it is a little too big
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(MARK_C))
        p.drawEllipse(QRectF(-r, -r, 2 * r, 2 * r))
        f = p.font()
        f.setPixelSize(int(r * 1.5))
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("#1b1b1b"))
        p.drawText(QRectF(-r, -r, 2 * r, 2 * r), Qt.AlignCenter, "?")
        p.end()


class SpinningDisc(QWidget):
    """A live disc beside the Disc box: it turns while the drive reads the disc (scan and rip), stands
    still when a disc is in but not being read, and is a faint outline when the drive is empty."""

    FPS = 30
    TURN = 9.0                          # degrees per frame: about one turn every 1.3 s

    def __init__(self, size: int = 76, parent=None):
        from PySide6.QtCore import QTimer
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.state = "empty"            # empty | still | spinning
        self.angle = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(1000 // self.FPS)
        self._timer.timeout.connect(self._tick)
        self.setToolTip("No disc in the drive")

    def set_state(self, state: str) -> None:
        if state == self.state:
            return
        self.state = state
        self.setToolTip({"empty": "No disc in the drive", "still": "A disc is in the drive",
                         "spinning": "The drive is reading the disc"}[state])
        if state == "spinning":
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def _tick(self) -> None:
        self.angle = (self.angle + self.TURN) % 360
        self.update()

    def paintEvent(self, _event):
        from PySide6.QtCore import QPointF
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        side = min(self.width(), self.height()) - 4
        self._draw_disc(p, QPointF(self.width() / 2, self.height() / 2), side / 2)
        p.end()

    def _draw_disc(self, p, c, r) -> None:
        """The disc, centre c, radius r: silver with a rainbow sheen and a printed stripe, so you
        see it turn; a dashed outline when the drive is empty."""
        from PySide6.QtCore import QPointF, QRectF
        from PySide6.QtGui import QBrush, QConicalGradient, QPen, QRadialGradient
        p.save()
        if self.state == "empty":       # an empty drive: just the outline of where a disc goes
            pen = QPen(QColor(WAIT_C))
            pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, r, r)
            p.drawEllipse(c, r * 0.16, r * 0.16)
            p.restore()
            return
        p.translate(c)
        p.rotate(self.angle)
        disc = QRadialGradient(QPointF(0, 0), r)            # silver, a little darker at the rim
        disc.setColorAt(0.0, QColor("#f4f4f4"))
        disc.setColorAt(0.75, QColor("#d9dce1"))
        disc.setColorAt(1.0, QColor("#a9adb5"))
        p.setPen(QPen(QColor("#8a8f98"), 1))
        p.setBrush(QBrush(disc))
        p.drawEllipse(QPointF(0, 0), r, r)
        sheen = QConicalGradient(QPointF(0, 0), 0)           # the rainbow shine of the data side
        for at, col in ((0.0, "#ffffff00"), (0.08, "#7fd3ff90"), (0.16, "#c69cff80"), (0.24, "#ffffff00"),
                        (0.5, "#ffffff00"), (0.58, "#ffe08a90"), (0.66, "#8affc480"), (0.74, "#ffffff00"),
                        (1.0, "#ffffff00")):
            qc = QColor(col[:7])
            qc.setAlpha(int(col[7:], 16))
            sheen.setColorAt(at, qc)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(sheen))
        p.drawEllipse(QPointF(0, 0), r * 0.97, r * 0.97)
        mark = QColor(WORK_C if self.state == "spinning" else WAIT_C)   # a printed stripe: you see it turn
        p.setBrush(mark)
        p.drawPie(QRectF(-r * 0.92, -r * 0.92, r * 1.84, r * 1.84), 80 * 16, 20 * 16)
        p.setBrush(QColor("#e8e8e8"))                        # the clear ring and the hole
        p.setPen(QPen(QColor("#8a8f98"), 1))
        p.drawEllipse(QPointF(0, 0), r * 0.32, r * 0.32)
        p.setBrush(self.palette().window())
        p.drawEllipse(QPointF(0, 0), r * 0.14, r * 0.14)
        p.restore()


def disc_progress(rows, rip_fraction: float = 0.0, enc_fraction: float | None = None) -> float | None:
    """How much of the disc is done, 0..1, from its This disc rows: ripping is the first half of a
    title, encoding the second; in your library = all of it. None when the disc has no titles yet."""
    parts = []
    for r in rows:
        state, status = r["state"], r["status"]
        if state == "skip":
            continue
        if state in ("done", "failed"):
            parts.append(1.0)
        elif status.startswith("Encoding"):
            parts.append(0.5 + 0.5 * (enc_fraction or 0.0))
        elif status.startswith("Ripping"):
            parts.append(0.5 * min(max(rip_fraction, 0.0), 1.0))
        elif status.startswith(("Ripped", "Getting ready")):
            parts.append(0.5)
        elif state == "now":                         # encoded: being checked or moved
            parts.append(0.99)
        else:
            parts.append(0.0)
    return sum(parts) / len(parts) if parts else None


def fmt_bytes(n: float) -> str:
    """Sizes the way Explorer shows them (1 TB = 1024 GB), three figures: 2.53 TB, 19.0 TB, 512 GB."""
    import math
    for unit, size in (("TB", 1024 ** 4), ("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= size:
            v = n / size
            digits = 2 if v < 10 else 1 if v < 100 else 0
            v = math.floor(v * 10 ** digits + 1e-9) / 10 ** digits     # cut off, like Explorer
            return f"{v:.{digits}f} {unit}"
    return f"{n:.0f} bytes"


def drive_title(root: str, label: str = "", remote: str = "") -> str:
    """A drive's name the way Explorer writes it: 'Work (W:)', 'M1 (\\\\Mikkel-NAS) (Z:)'."""
    letter = root.rstrip("\\/") or root
    if remote.startswith("\\\\"):
        parts = remote.strip("\\").split("\\")
        server, share = parts[0], (parts[1] if len(parts) > 1 else "")
        return f"{share or label or server} (\\\\{server}) ({letter})"
    if len(letter) == 2 and letter[1] == ":":
        return f"{label or 'Local Disk'} ({letter})"
    return label or root                                  # Linux: the mount point


def volume_info(root: str) -> tuple[str, str]:
    """(volume label, network path) of a drive on Windows: ('M1', '\\\\Mikkel-NAS\\M1'); ('', '')
    elsewhere or when it can't be read."""
    import sys
    if sys.platform != "win32":
        return "", ""
    import ctypes
    label, remote = "", ""
    try:
        buf = ctypes.create_unicode_buffer(261)
        if ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), buf, 261, None, None, None,
                                                        None, 0):
            label = buf.value
    except (OSError, AttributeError):
        pass
    try:
        size = ctypes.c_ulong(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.mpr.WNetGetConnectionW(ctypes.c_wchar_p(root.rstrip("\\/")), buf, ctypes.byref(size)) == 0:
            remote = buf.value
    except (OSError, AttributeError):
        pass
    return label, remote


def drive_space(folders) -> list[dict]:
    """[{root, title, uses: [(name, folder)], total, free}] for the drives the folders are on, each
    drive once (Movies and TV on the same NAS share one row). total/free are None when the drive
    can't be reached. folders: [(name, path)]. Slow on a sleeping network drive: call it in a thread."""
    import shutil
    from pathlib import Path
    drives: dict[str, dict] = {}
    for name, folder in folders:
        if not folder:
            continue
        path = Path(folder)
        root = path.anchor or "/"
        d = drives.get(root)
        if d is None:
            probe = path
            while not probe.exists() and probe.parent != probe:
                probe = probe.parent
            try:
                usage = shutil.disk_usage(probe)
                total, free = usage.total, usage.free
            except OSError:
                total = free = None
            label, remote = volume_info(root)
            d = drives[root] = {"root": root, "title": drive_title(root, label, remote), "uses": [],
                                "total": total, "free": free}
        d["uses"].append((name, str(folder)))
    return list(drives.values())


class DriveRow(QWidget):
    """One drive like in Explorer: its icon, its name, a bar of how full it is, 'x free of y'."""

    def __init__(self, parent=None):
        from PySide6.QtWidgets import QGridLayout, QProgressBar
        super().__init__(parent)
        g = QGridLayout(self)
        g.setContentsMargins(0, 2, 0, 2)
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(2)
        self.icon = QLabel()
        self.title = QLabel()
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(12)
        self.free = QLabel()
        self.free.setStyleSheet("color: palette(placeholder-text);")
        g.addWidget(self.icon, 0, 0, 3, 1, Qt.AlignVCenter)
        g.addWidget(self.title, 0, 1)
        g.addWidget(self.bar, 1, 1)
        g.addWidget(self.free, 2, 1)
        g.setColumnStretch(1, 1)
        self.root = ""

    def show_drive(self, d: dict) -> None:
        from PySide6.QtCore import QFileInfo
        from PySide6.QtWidgets import QFileIconProvider
        if d["root"] != self.root:
            self.root = d["root"]
            self.icon.setPixmap(QFileIconProvider().icon(QFileInfo(d["root"])).pixmap(32, 32))
        self.title.setText(d["title"])
        self.setToolTip("\n".join(f"{name}: {folder}" for name, folder in d["uses"]))
        if d["total"]:
            used = 1 - d["free"] / d["total"]
            self.bar.setValue(int(used * 1000))
            red = used > 0.9                                   # nearly full: red, like Explorer
            self.bar.setStyleSheet("QProgressBar { border: 1px solid palette(mid); background: palette(base); }"
                                   f"QProgressBar::chunk {{ background-color: {BAD_C if red else '#26a0da'}; }}")
            self.free.setText(f"{fmt_bytes(d['free'])} free of {fmt_bytes(d['total'])}")
        else:
            self.bar.setValue(0)
            self.free.setText("can't be reached")


class TonightLanes(QWidget):
    """Two lanes, Rip and Encode, on one clock: done (blue) up to now, still to come (grey) after it,
    with the times underneath. set_times(start, now, rip_end, enc_start, end) in seconds since the epoch;
    rip_end / enc_start may be None (not known yet)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.times = None
        self.setMinimumHeight(64)

    def set_times(self, start, now, rip_end, enc_start, end) -> None:
        self.times = (start, now, rip_end, enc_start, end)
        self.update()

    def paintEvent(self, _event):
        import time as _time
        from PySide6.QtCore import QRectF
        if not self.times:
            return
        start, now, rip_end, enc_start, end = self.times
        end = max(end, now + 60, start + 60)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        muted = self.palette().placeholderText().color()
        fm = p.fontMetrics()
        left = max(fm.horizontalAdvance(t) for t in ("Rip", "Encode")) + 10   # room for the lane names
        width = self.width() - left - 4
        x = lambda t: left + width * (min(max(t, start), end) - start) / (end - start)  # noqa: E731
        track = QColor(self.palette().mid().color())
        blue = QColor(WORK_C)
        for row, name, a, b in ((0, "Rip", start, rip_end), (1, "Encode", enc_start, end)):
            y = 6 + row * 22
            p.setPen(muted)
            p.drawText(QRectF(0, y - 3, left, 18), Qt.AlignVCenter | Qt.AlignLeft, name)
            p.setPen(Qt.NoPen)
            p.setBrush(track)
            p.drawRoundedRect(QRectF(left, y, width, 12), 4, 4)
            if a is None:
                continue
            b = b if b is not None else now
            p.setBrush(QColor(track.lighter(140)))
            p.drawRoundedRect(QRectF(x(a), y, max(4, x(b) - x(a)), 12), 4, 4)   # all of it, planned
            done = QColor(blue)
            if row == 1:
                done.setAlpha(190)
            p.setBrush(done)
            p.drawRoundedRect(QRectF(x(a), y, max(4, x(min(b, now)) - x(a)), 12), 4, 4)   # done so far
        p.setPen(muted)
        f = p.font()
        f.setPointSizeF(f.pointSizeF() * 0.9)
        p.setFont(f)
        marks = [(start, _time.strftime("%H:%M", _time.localtime(start))), (now, "now"),
                 (end, _time.strftime("%H:%M", _time.localtime(end)))]
        last = -100
        for t, text in marks:
            w = p.fontMetrics().horizontalAdvance(text) + 4
            cx = min(max(x(t), left + w / 2), self.width() - w / 2)   # kept inside the widget
            if cx - last < w + 6:                              # don't print labels over each other
                continue
            p.drawText(QRectF(cx - w / 2, 50, w, 14), Qt.AlignCenter, text)
            last = cx
        p.end()


class CpuMeter:
    """How busy the processor is, in % since the last sample (Windows: GetSystemTimes; Linux:
    /proc/stat). sample() is None the first time and where it can't be read."""

    def __init__(self):
        self._last = self._times()

    @staticmethod
    def _times() -> tuple[int, int] | None:
        """(busy, total) processor time so far."""
        import sys
        try:
            if sys.platform == "win32":
                import ctypes
                from ctypes import wintypes
                idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
                if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel),
                                                             ctypes.byref(user)):
                    return None
                val = lambda ft: (ft.dwHighDateTime << 32) | ft.dwLowDateTime  # noqa: E731
                total = val(kernel) + val(user)          # kernel time includes the idle time
                return total - val(idle), total
            with open("/proc/stat", encoding="ascii") as f:
                nums = [int(x) for x in f.readline().split()[1:]]
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            return sum(nums) - idle, sum(nums)
        except (OSError, ValueError, AttributeError, IndexError):
            return None

    def sample(self) -> float | None:
        now, last = self._times(), self._last
        self._last = now
        if now is None or last is None or now[1] <= last[1]:
            return None
        return min(100.0, max(0.0, 100.0 * (now[0] - last[0]) / (now[1] - last[1])))


class RingDisc(SpinningDisc):
    """The studio window's disc beside the show's name: the same live disc, with a ring around it
    that fills blue as the disc gets done, and a glowing spark at the head of the blue arc."""

    def __init__(self, size: int = 132, parent=None):
        super().__init__(size, parent)
        self.progress: float | None = None        # 0..1, None = no ring (no disc yet)
        self._pulse = 0.0

    def set_progress(self, progress: float | None) -> None:
        progress = None if progress is None else min(max(float(progress), 0.0), 1.0)
        if progress == self.progress:
            return
        self.progress = progress
        self.setToolTip(self._tip())
        self.update()

    def _tip(self) -> str:
        base = {"empty": "No disc in the drive", "still": "A disc is in the drive",
                "spinning": "The drive is reading the disc"}[self.state]
        return base if self.progress is None else f"{base} · {self.progress * 100:.0f}% of the disc done"

    def set_state(self, state: str) -> None:
        super().set_state(state)
        self.setToolTip(self._tip())

    def _tick(self) -> None:
        self._pulse = (self._pulse + 0.12) % 6.2832
        super()._tick()

    def paintEvent(self, event):
        import math
        from PySide6.QtCore import QPointF, QRectF
        from PySide6.QtGui import QPen, QRadialGradient
        ring = max(6, self.width() // 18)            # the ring's thickness
        pad = ring / 2 + ring + 2                    # room for the spark's glow outside the ring
        inset = pad + ring / 2 + 6                   # the disc sits inside the ring
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        box = QRectF(pad, pad, self.width() - 2 * pad, self.height() - 2 * pad)
        track = QColor(self.palette().mid().color())
        track.setAlpha(110)
        p.setPen(QPen(track, ring, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(box)
        if self.progress:
            blue = QColor(WORK_C if self.progress < 1.0 else DONE_C)   # green only once all is done
            glow = QColor(blue)
            glow.setAlpha(70)
            span = -int(self.progress * 360 * 16)                       # clockwise from the top
            p.setPen(QPen(glow, ring + 6, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(box, 90 * 16, span)
            p.setPen(QPen(blue, ring, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(box, 90 * 16, span)
            if self.progress < 1.0:                                     # the spark at the head
                a = math.radians(90 - self.progress * 360)
                c = box.center()
                rr = box.width() / 2
                tip = QPointF(c.x() + rr * math.cos(a), c.y() - rr * math.sin(a))
                size = ring * (1.1 + 0.35 * (0.5 + 0.5 * math.sin(self._pulse)))
                size = min(size, ring * 1.45)
                halo = QRadialGradient(tip, size * 2.2)
                h = QColor(blue)
                h.setAlpha(200)
                halo.setColorAt(0.0, h)
                h.setAlpha(0)
                halo.setColorAt(1.0, h)
                p.setPen(Qt.NoPen)
                p.setBrush(halo)
                p.drawEllipse(tip, size * 2.2, size * 2.2)
                p.setBrush(QColor("#ffffff"))
                p.drawEllipse(tip, size * 0.55, size * 0.55)
        # the disc itself, inside the ring
        self._draw_disc(p, QPointF(self.width() / 2, self.height() / 2), self.width() / 2 - inset)
        p.end()


class StepStrip(QWidget):
    """Scan › Identify › Review › Rip › Encode › Done as small coloured chips."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(4)
        self._chips: list[QLabel] = []
        self.steps: list[tuple[str, str]] = []

    def set_steps(self, steps: list[tuple[str, str]]) -> None:
        if steps == self.steps:
            return
        self.steps = list(steps)
        while len(self._chips) < len(steps):
            chip = QLabel()
            self._lay.insertWidget(len(self._chips), chip)
            self._chips.append(chip)
        for chip, (text, state) in zip(self._chips, steps):
            chip.setText(("✓ " if state == "done" else "") + text)
            chip.setStyleSheet(chip_style(state))
            chip.show()
        for chip in self._chips[len(steps):]:
            chip.hide()

    def text(self) -> str:
        return " › ".join(t for t, _ in self.steps)


class BoxSquares(QWidget):
    """One small square per episode of the season: green = in your library, blue = being worked on,
    outline = not ripped yet, red = failed."""
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.squares: list[tuple[int, str]] = []
        self.columns = 0                    # 0 = one row; more: at most that many in a row, fewer when there's no room
        self.cell = 16                      # the size of one square with its gap
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.setFixedHeight(16)

    def set_squares(self, squares) -> None:
        self.squares = list(squares)
        self.setMinimumWidth((1 if self.columns else len(self.squares)) * self.cell)
        self._fit_rows()
        self.setToolTip("  ".join(f"E{n:02d}: {'in library' if s == 'done' else 'working on it' if s == 'now' else 'failed' if s == 'failed' else 'not ripped yet'}"
                                  for n, s in self.squares[:40]))
        self.update()

    def _per_row(self) -> int:
        """How many squares go in one row: never more than there is room for."""
        if not self.columns:
            return max(1, len(self.squares))
        return max(1, min(self.columns, (self.width() + 2) // self.cell))     # the last one needs no gap

    def _fit_rows(self):
        self.setFixedHeight(max(1, -(-len(self.squares) // self._per_row())) * self.cell)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_rows()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        per_row = self._per_row()
        for i, (_, state) in enumerate(self.squares):
            c = self.cell
            x, y = (i % per_row) * c, (i // per_row) * c
            color = QColor(STATE_COLORS.get(state, WAIT_C))
            if state == "todo":
                pen = QPen(color)
                if c > 20:                                     # big squares: a dashed outline
                    pen.setStyle(Qt.DashLine)
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
            else:
                p.setPen(Qt.NoPen)
                p.setBrush(color)
            r = 3 if c <= 20 else 6
            p.drawRoundedRect(x + 1, y + 1, c - 3, c - 3, r, r)
        p.end()


# --------------------------------------------------------------------------- Library tab

class LibraryTab(QWidget):
    """Every film and show in your Movies and TV folders, with what is missing; actions for the file
    you pick. `actions`: {"translate": f(path), "danish": f(path), "subtitles": f(path),
    "play": f(path)}."""

    FILTERS = ("All", "Shows", "Films", "Something missing", "Films you have twice", "Odd ones out")

    def __init__(self, cfg, actions: dict, parent=None):
        super().__init__(parent)
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QLineEdit, QListWidget, QPushButton,
                                       QVBoxLayout)
        self.cfg, self.actions = cfg, actions
        self.items: list = []
        self._scanned = False
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search: Firefly")
        self.search.textChanged.connect(self._fill)
        self.filter = QComboBox()
        self.filter.addItems(self.FILTERS)
        self.filter.currentIndexChanged.connect(self._fill)
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.clicked.connect(self.scan)
        self.status = QLabel("")
        self.status.setStyleSheet("color: palette(placeholder-text);")
        for w in (self.search, self.filter, self.refresh_btn, self.status):
            top.addWidget(w)
        top.addStretch()
        lay.addLayout(top)
        self.grid = QListWidget()
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setIconSize(QSize(92, 132))
        self.grid.setGridSize(QSize(150, 210))
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setMovement(QListWidget.Static)
        self.grid.setWordWrap(True)
        self.grid.setSelectionMode(QAbstractItemView.SingleSelection)
        self.grid.currentRowChanged.connect(self._picked)
        lay.addWidget(self.grid, 3)
        self.detail = QLabel("Pick a film or show.")
        self.detail.setTextFormat(Qt.RichText)
        self.detail.setWordWrap(True)
        lay.addWidget(self.detail)
        bottom = QHBoxLayout()
        self.files = QListWidget()
        self.files.setMaximumHeight(110)
        self.files.setContextMenuPolicy(Qt.CustomContextMenu)
        self.files.customContextMenuRequested.connect(self._file_menu)
        self.files.itemDoubleClicked.connect(lambda _it: self._do("play"))
        bottom.addWidget(self.files, 1)
        btns = QVBoxLayout()
        self.buttons = {}
        for key, text in (("translate", "Translate subtitles…"), ("danish", "Find Danish subtitles"),
                          ("subtitles", "Check subtitles…"),
                          ("play", "Play"), ("folder", "Open folder")):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, k=key: self._do(k))
            b.setEnabled(False)
            btns.addWidget(b)
            self.buttons[key] = b
        btns.addStretch()
        bottom.addLayout(btns)
        lay.addLayout(bottom, 1)

    # -- scanning (in the background: the TV folder may be on a network drive)
    def showEvent(self, event):
        super().showEvent(event)
        if not self._scanned:
            self.scan()

    def scan(self):
        import threading
        from PySide6.QtCore import QTimer
        from discrip import library
        self._scanned = True
        self.status.setText("Looking through your folders…")
        self.refresh_btn.setEnabled(False)
        roots = (self.cfg.paths.output_dir, self.cfg.paths.series_dir)
        result = {}
        t = threading.Thread(target=lambda: result.update(items=library.scan(*roots)), name="library", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(200, poll)
                return
            self.set_items(result.get("items") or [])
        QTimer.singleShot(200, poll)

    def set_items(self, items) -> None:
        self.items = list(items)
        years = self._show_years()
        for i in self.items:
            if i.kind == "tv" and not i.year and years.get(i.name.lower()):
                i.year = years[i.name.lower()]
        self.refresh_btn.setEnabled(True)
        shows = sum(i.kind == "tv" for i in self.items)
        self.status.setText(f"{len(self.items) - shows} films, {shows} shows")
        self._fill()
        self._fetch_posters()

    def shown(self) -> list:
        text = self.search.text().strip().lower()
        which = self.filter.currentText()
        out = []
        for i in self.items:
            if text and text not in i.title.lower():
                continue
            if (which == "Shows" and i.kind != "tv") or (which == "Films" and i.kind != "movie"):
                continue
            if which == "Something missing" and not i.missing():
                continue
            if (which == "Films you have twice" and not i.twins) or (which == "Odd ones out" and not i.small):
                continue
            out.append(i)
        return out

    def _poster_file(self, item):
        from discrip.naming import safe_name
        from discrip.series import poster_fresh
        folder = self.cfg.cache_dir / "posters"
        year = item.year or ""
        exact = folder / f"{safe_name(f'{item.kind} {item.name} {year}')}.jpg"
        if poster_fresh(exact) or not folder.is_dir():
            return exact
        return next(iter(sorted(p for p in folder.glob(f"{safe_name(f'{item.kind} {item.name}')} *.jpg")
                                if poster_fresh(p))), exact)

    def _show_years(self) -> dict:
        """{show name (lower case): year} from your season sessions: a TV folder without a year
        ("Z:\\TV\\Firefly") gets that show's poster, not a namesake's."""
        from discrip import series
        try:
            return {s.show.lower(): s.year for s in series.SessionStore(self.cfg.state_dir).all() if s.year}
        except Exception:  # noqa: BLE001
            return {}

    def _fill(self, *_):
        from PySide6.QtGui import QIcon, QPixmap
        from PySide6.QtWidgets import QListWidgetItem
        self.grid.clear()
        for item in self.shown():
            gaps = "\n".join(x for x in (item.gaps_text(), item.look_text()) if x)
            it = QListWidgetItem(f"{item.title}\n{item.summary()}" + (f"\n{gaps}" if gaps else ""))
            poster = self._poster_file(item)
            pix = QPixmap(str(poster)) if poster.exists() and _fresh(poster) else QPixmap()
            if pix.isNull():
                pix = QPixmap(92, 132)
                pix.fill(QColor(128, 128, 128, 50))
            it.setIcon(QIcon(pix))
            it.setData(Qt.UserRole, item)
            it.setToolTip(f"{item.title}\n{item.folder}" + (f"\n{gaps}" if gaps else ""))
            self.grid.addItem(it)

    def _fetch_posters(self):
        """Posters missing from the cache, from TMDB, in the background (at most 40 at a time)."""
        import threading
        from PySide6.QtCore import QTimer
        key = self.cfg.tmdb.api_key
        from discrip.series import poster_fresh
        todo = [i for i in self.items if not poster_fresh(self._poster_file(i))][:40]
        if not key or not todo:
            return
        from discrip import series

        def work():
            for i in todo:
                data = series.tmdb_poster(key, i.kind, i.name, i.year)
                if data:
                    path = self._poster_file(i)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
        t = threading.Thread(target=work, name="library-posters", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(500, poll)
            else:
                self._fill()
        QTimer.singleShot(500, poll)

    # -- the picked film or show
    def current(self):
        it = self.grid.currentItem()
        return it.data(Qt.UserRole) if it is not None else None

    def _picked(self, *_):
        from PySide6.QtWidgets import QListWidgetItem
        item = self.current()
        self.files.clear()
        for b in self.buttons.values():
            b.setEnabled(item is not None)
        if item is None:
            self.detail.setText("Pick a film or show.")
            return
        gaps = " · ".join(x for x in (item.gaps_text(), item.look_text()) if x)
        self.detail.setText(f"<b>{item.title}</b> · {item.summary()}"
                            + (f" · <span style='color:{BAD_C}'>{gaps}</span>" if gaps else "")
                            + f"<br><span style='color:gray'>{item.folder}</span>"
                            + "".join(f"<br><span style='color:gray'>also in {t.folder}</span>" for t in item.twins))
        for f in item.files:
            row = QListWidgetItem(f.name)
            row.setData(Qt.UserRole, f)
            if f in item.small:
                row.setForeground(QColor(BAD_C))
                row.setToolTip("Much smaller than the season's other episodes: is it cut off?")
            self.files.addItem(row)
        if self.files.count():
            self.files.setCurrentRow(0)

    def _file_menu(self, pos):
        """Right-click a file: which disc it came from."""
        from PySide6.QtWidgets import QMenu
        it = self.files.itemAt(pos)
        if it is None or "disc" not in self.actions:
            return
        self.files.setCurrentItem(it)
        menu = QMenu(self)
        ask = menu.addAction("Which disc was this?")
        if menu.exec(self.files.viewport().mapToGlobal(pos)) is ask:
            self.detail.setText(self.disc_text(it.data(Qt.UserRole)))

    def disc_text(self, path) -> str:
        from html import escape
        item = self.current()
        found = self.actions["disc"](path, item.name if item is not None else "")
        name = f"<b>{escape(path.name)}</b><br>"
        if not found:
            return name + "DiscRip doesn't know which disc this came from (it wasn't ripped here, or long ago)."
        return name + f"From the disc <b>{escape(found[0])}</b>" + (f", ripped {found[1]}" if found[1] else "")

    def picked_file(self):
        it = self.files.currentItem()
        return it.data(Qt.UserRole) if it is not None else None

    def _do(self, key: str):
        item, path = self.current(), self.picked_file()
        if item is None:
            return
        if key == "folder":
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(item.folder)))
            return
        if path is not None and key in self.actions:
            self.actions[key](path)


# --------------------------------------------------------------------------- the poster's colour

def poster_colour(image) -> QColor | None:
    """The poster's main colour (a QImage or QPixmap): its colourful pixels averaged, weighted by how
    colourful they are; None for a grey poster or none."""
    from PySide6.QtGui import QImage, QPixmap
    if isinstance(image, QPixmap):
        image = image.toImage()
    if image is None or image.isNull():
        return None
    small = image.scaled(24, 36).convertToFormat(QImage.Format_RGB32)
    r = g = b = weight = 0.0
    for y in range(small.height()):
        for x in range(small.width()):
            c = QColor(small.pixel(x, y))
            s, v = c.saturationF(), c.valueF()
            w = s * s * (0.2 + v)                       # bright, colourful pixels count most
            r, g, b, weight = r + c.redF() * w, g + c.greenF() * w, b + c.blueF() * w, weight + w
    if weight < 0.5:
        return None
    return QColor.fromRgbF(min(r / weight, 1), min(g / weight, 1), min(b / weight, 1))


def mix(a: QColor, b: QColor, t: float) -> QColor:
    """`t` of b mixed into a (0 = a, 1 = b)."""
    return QColor.fromRgbF(a.redF() + (b.redF() - a.redF()) * t, a.greenF() + (b.greenF() - a.greenF()) * t,
                           a.blueF() + (b.blueF() - a.blueF()) * t)


def tinted(palette, colour: QColor | None, amount: float = 0.12):
    """A copy of `palette` whose background has `amount` of the poster's colour in it (the
    palette itself when there's no colour). Text and the state colours are left alone."""
    from PySide6.QtGui import QPalette
    p = QPalette(palette)
    if colour is None:
        return p
    for role, t in ((QPalette.Window, amount), (QPalette.Button, amount * 0.8), (QPalette.AlternateBase, amount),
                    (QPalette.Base, amount * 0.35)):
        p.setColor(role, mix(palette.color(role), colour, t))
    return p


# --------------------------------------------------------------------------- Wrong show

class WrongShowDialog(QDialog):
    """Which show is it really? Up to five others with that name, each with poster and year; or
    search for another name. `find(name) -> [{"id", "name", "year", "original", "poster_path",
    "overview"}]` and `image(poster_path) -> bytes` run in the background (they ask TMDB)."""

    def __init__(self, guessed: str, find, image, parent=None, kind: str = "tv"):
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import QDialogButtonBox, QLineEdit, QListWidget, QPushButton, QVBoxLayout
        super().__init__(parent)
        self.noun = "film" if kind == "movie" else "show"
        self.setWindowTitle(f"Wrong {self.noun}")
        self.find, self.image = find, image
        self.found: list[dict] = []
        self.case = 0                              # the minutes on the case, in the search shown now
        self.posters: dict = {}
        lay = QVBoxLayout(self)
        intro = QLabel(f"DiscRip guessed <b>{guessed}</b>. Pick the show this disc really is: its name, "
                       "episode titles and files are changed to it, and the rip goes on." if self.noun == "show" else
                       f"DiscRip guessed <b>{guessed}</b>. Search for the film this disc really is and pick it "
                       "(or the name just as you typed it, at the bottom): the file and folder get its name.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        row = QHBoxLayout()
        self.search = QLineEdit(guessed.split(" (")[0])
        self.search.setPlaceholderText("A name, a TMDB or IMDb link, or the barcode on the case")
        self.search.setToolTip(f"Type another name, or paste a link to the {self.noun} from themoviedb.org or "
                               "imdb.com (or its IMDb number, tt0303461)")
        self.search.returnPressed.connect(self.look)
        go = QPushButton("Search")
        go.setAutoDefault(False)
        go.clicked.connect(self.look)
        row.addWidget(self.search, 1)
        self.minutes = QLineEdit()                 # films: the length printed on the back of the case
        self.minutes.setPlaceholderText("Minutes on the case")
        self.minutes.setValidator(QIntValidator(0, 999, self.minutes))
        self.minutes.setFixedWidth(self.minutes.fontMetrics().horizontalAdvance("Minutes on the case") + 24)
        self.minutes.setToolTip("How long the film is, as printed on the back of the case (117). Only the films "
                                "called that and that long are shown; the few minutes a European DVD is shorter "
                                "are allowed for.")
        self.minutes.returnPressed.connect(self.look)
        self.minutes.setVisible(self.noun == "film")
        row.addWidget(self.minutes)
        row.addWidget(go)
        lay.addLayout(row)
        self.list = QListWidget()
        self.list.setIconSize(QSize(46, 66))
        self.list.setWordWrap(True)
        self.list.setMinimumSize(460, 380)
        self.list.itemDoubleClicked.connect(lambda _it: self.accept())
        lay.addWidget(self.list, 1)
        self.status = QLabel("Looking…")
        self.status.setStyleSheet("color: palette(placeholder-text);")
        lay.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText(f"Use this {self.noun}")
        for b in self.buttons.buttons():            # Enter only searches; picking takes a click
            b.setAutoDefault(False)
            b.setDefault(False)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        self.list.currentRowChanged.connect(self._can_pick)
        self._can_pick()
        self._run(lambda: self.find(guessed.split(" (")[0]), self.show_found)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):       # never picks a show by itself
            if self.search.hasFocus() or self.minutes.hasFocus():
                self.look()
            return
        super().keyPressEvent(event)

    def _can_pick(self, *_):
        from PySide6.QtWidgets import QDialogButtonBox
        row = self.list.currentRow()
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(
            row >= 0 and not (row < len(getattr(self, "found", [])) and self.found[row].get("mark") in ("tv", "film")))

    def _run(self, work, done):
        """work() in the background, then done(result) here."""
        import threading
        from PySide6.QtCore import QTimer
        box = {}
        t = threading.Thread(target=lambda: box.update(r=work()), name="wrong-show", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(150, poll)
            elif self.isVisible() or not self.result():
                done(box.get("r"))
        QTimer.singleShot(150, poll)

    def look(self):
        text = self.search.text().strip()
        if text:
            self.status.setText("Looking…")
            digits = self.minutes.text().strip()
            self.case = int(digits) if self.noun == "film" and digits.isdigit() else 0
            minutes = self.case
            self._run(lambda: self.find(text, minutes) if minutes else self.find(text), self.show_found)

    def show_found(self, found):
        from PySide6.QtWidgets import QListWidgetItem
        self.found = list(found or [])
        self.list.clear()
        marks = {"now": "  ← DiscRip's guess now", "newer": "  · newer than your disc", "typed": "  · as you typed it",
                 "tv": "  · a TV series, not a film", "film": "  · a film, not a series"}
        for c in self.found:
            original = f"\n{c['original']}" if c.get("original") and c["original"] != c["name"] else ""
            about = (c.get("overview") or "").split(". ")[0][:110]
            long = f"  · {c['minutes']} min" if c.get("minutes") and "min" not in about else ""
            it = QListWidgetItem(f"{c['name']} ({c['year'] or '?'}){long}{marks.get(c.get('mark'), '')}{original}"
                                 + (f"\n{about}" if about else ""))
            if c.get("mark") == "newer":
                it.setForeground(QColor(WAIT_C))
            self.list.addItem(it)
        others = sum(1 for c in self.found if not c.get("mark"))
        newer = sum(1 for c in self.found if c.get("mark") == "newer")
        tv = [c for c in self.found if c.get("mark") == "tv"]
        film = [c for c in self.found if c.get("mark") == "film"]
        if self.noun == "film" and tv:
            self.status.setText(f"That is the TV series {tv[0]['name']}, not a film: rip the disc "
                                f"again and answer that it is a series")
        elif self.noun == "film" and self.case and others:
            fit = sum(1 for c in self.found if c.get("fits"))
            self.status.setText(f"{fit} film(s) of about {self.case} minutes found. Click the right one, then Use "
                                "this film." if fit else f"No film found is known to run {self.case} minutes, so "
                                "these are all with that name.")
        elif self.noun == "film":
            self.status.setText(f"{others} film(s) found. Click the right one (or the typed name), then Use this film."
                                if others else "Nothing found: use the name as you typed it, or search another"
                                if self.found else "Nothing found for that: search the film's name instead")
        elif found is None:
            self.status.setText("TMDB didn't answer: try again")
        elif not self.found:
            self.status.setText("TMDB found nothing for that: try another name or the IMDb number")
        elif film:
            self.status.setText(f"That is the film {film[0]['name']}, not a series: rip the disc again and pick Movie")
        elif not others:
            self.status.setText("No other show of that name is as old as your disc"
                                + (f" ({newer} newer one(s), greyed)" if newer else "")
                                + ". Search another name, or paste its TMDB or IMDb link.")
        else:
            self.status.setText(f"{others} other show(s) of that name. Click the right one, then Use this show.")
        self.list.setCurrentRow(-1)
        self._can_pick()
        self._load_posters()

    def _load_posters(self):
        """Each poster shows as soon as it is here (all at once in the background, not one after
        another); a show without one gets a plain card. Posters of an earlier search are dropped."""
        import threading
        from PySide6.QtCore import QTimer
        self._search_no = getattr(self, "_search_no", 0) + 1
        no, rows = self._search_no, list(enumerate(self.found))
        for i, c in rows:
            if not c.get("poster_path") and i < self.list.count():
                self.list.item(i).setIcon(_no_poster_icon())
        box: dict = {}
        lock = threading.Lock()

        def one(i, path):
            data = self.image(path)
            with lock:
                box[i] = data

        threads = [threading.Thread(target=one, args=(i, c["poster_path"]), name="wrong-show-poster", daemon=True)
                   for i, c in rows if c.get("poster_path")]
        for t in threads:
            t.start()

        def poll():
            if no != self._search_no:
                return
            with lock:
                ready = dict(box)
                box.clear()
            self._show_posters(ready)
            if any(t.is_alive() for t in threads) or box:
                QTimer.singleShot(150, poll)
        QTimer.singleShot(150, poll)

    def _show_posters(self, images):
        """images: {row: bytes}."""
        from PySide6.QtGui import QIcon, QPixmap
        for i, data in (images or {}).items():
            pix = QPixmap()
            if i < self.list.count():
                self.list.item(i).setIcon(QIcon(pix) if data and pix.loadFromData(data) else _no_poster_icon())

    def choice(self) -> dict | None:
        row = self.list.currentRow()
        return self.found[row] if 0 <= row < len(self.found) else None
