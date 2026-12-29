"""HandBrakeCLI with the user's own exported preset. No encoder settings are hardcoded here."""

from __future__ import annotations

import json
import re
import time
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


_ENCODERS = {"x264": "H.264", "x264_10bit": "H.264", "x265": "H.265", "x265_10bit": "H.265",
             "x265_12bit": "H.265", "svt_av1": "AV1", "svt_av1_10bit": "AV1", "vp9": "VP9", "vp9_10bit": "VP9",
             "vp8": "VP8", "mpeg4": "MPEG-4", "mpeg2": "MPEG-2", "theora": "Theora"}
_HW = {"nvenc": "NVIDIA", "qsv": "Intel", "vce": "AMD", "mf": "Windows", "vt": "Apple"}
_AUDIO = {"av_aac": "AAC", "fdk_aac": "AAC", "fdk_haac": "HE-AAC", "ca_aac": "AAC", "ac3": "AC3", "eac3": "E-AC3",
          "opus": "Opus", "mp3": "MP3", "flac16": "FLAC", "flac24": "FLAC", "vorbis": "Vorbis", "mp2": "MP2",
          "truehd": "TrueHD"}
_CONTAINERS = {"av_mkv": "MKV", "av_mp4": "MP4", "av_webm": "WebM"}


def describe_preset(preset: dict) -> list[tuple[str, str]]:
    """[(what, how)] for a window: Video "H.265 · quality 20 · 10-bit", Size "1920 × 1080 ·
    deinterlaced", Audio "passthrough", Container "MKV"."""
    enc = str(preset.get("VideoEncoder") or "")
    base = enc
    hw = ""
    for key, who in _HW.items():                         # nvenc_h265, qsv_h264, vce_av1 …
        if enc.startswith(key + "_"):
            base, hw = enc[len(key) + 1:], who
    codec = _ENCODERS.get(base) or {"h264": "H.264", "h265": "H.265", "av1": "AV1"}.get(base.split("_")[0], enc or "?")
    video = [codec + (f" ({hw})" if hw else "")]
    if preset.get("VideoQualityType") == 1 and preset.get("VideoBitrate"):
        video.append(f"{preset['VideoBitrate']} kb/s")
    elif preset.get("VideoQualitySlider") is not None:
        q = float(preset["VideoQualitySlider"])
        video.append(f"quality {q:g}")
    if "10bit" in enc or "10bit" in str(preset.get("VideoProfile", "")):
        video.append("10-bit")
    elif "12bit" in enc:
        video.append("12-bit")
    size = []
    w, h = preset.get("PictureWidth"), preset.get("PictureHeight")
    if w and h:
        size.append(f"up to {w} × {h}")
    if str(preset.get("PictureDeinterlaceFilter") or "off").lower() != "off":
        size.append("deinterlaced")
    audio = []
    for a in preset.get("AudioList") or []:
        name = str(a.get("AudioEncoder") or "")
        if name.startswith("copy"):
            text = "passthrough"
        else:
            text = _AUDIO.get(name, name or "?")
            if a.get("AudioBitrate"):
                text += f" {a['AudioBitrate']} kb/s"
        if text not in audio:
            audio.append(text)
    return [("Video", " · ".join(video)), ("Size", " · ".join(size) or "as on the disc"),
            ("Audio", ", ".join(audio) or "as the preset says"),
            ("Container", _CONTAINERS.get(str(preset.get("FileFormat") or ""), str(preset.get("FileFormat") or "?")))]


# the quality number each encoder needs for a very good / good picture (a lower number is better; the graphics
# cards' numbers aren't the processor's)
_GOOD = {"x264": (19, 23), "x265": (20, 25), "svt": (25, 34), "nvenc": (23, 29), "qsv": (23, 29), "vce": (23, 29)}


def plain_words(preset: dict, rate: float | None = None, gb_an_hour: float | None = None) -> str:
    """What a preset does, for someone who doesn't know HandBrake: "Very good picture, about 4 GB for a film of
    2 hours, which takes about 35 min on your graphics card". `rate`: seconds of encoding per second of video
    and `gb_an_hour`: both from your own encodes with it (left out when there are none)."""
    enc = str(preset.get("VideoEncoder") or "")
    card = enc.split("_")[0] in _HW
    out = []
    limits = _GOOD.get(enc.split("_")[0])
    if preset.get("VideoQualityType") != 1 and preset.get("VideoQualitySlider") is not None and limits:
        q = float(preset["VideoQualitySlider"])
        out.append("very good picture" if q <= limits[0] else "good picture" if q <= limits[1]
                   else "small files, a simpler picture")
    height = preset.get("PictureHeight")
    if height and height < 1080:
        out.append(f"made for DVD size (up to {height} lines)")
    if gb_an_hour:
        out.append(f"about {gb_an_hour * 2:.1f} GB for a film of 2 hours")
    where = "on your graphics card" if card else "on the processor"
    if rate:
        minutes = round(rate * 120)
        took = f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{max(1, minutes)} min"
        out.append(f"which takes about {took} {where}" if gb_an_hour else f"a film of 2 hours takes about {took} {where}")
    else:
        out.append(f"runs {where}" + (", so it's quick" if card else ", so it takes longer"))
    text = ", ".join(out)
    return text[:1].upper() + text[1:] + "."


def gb_an_hour(jobs, preset_name: str) -> float | None:
    """The usual size of an hour of video with this preset, from your finished encodes still on disk."""
    from statistics import median
    sizes = []
    for j in [j for j in jobs if j.preset_name == preset_name and j.status == "done" and j.expected_duration][-12:]:
        try:
            sizes.append(Path(j.dst).stat().st_size / 1024 ** 3 / (j.expected_duration / 3600))
        except OSError:
            pass
    return median(sizes) if sizes else None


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


def output_ext_for(output_ext: str, preset_file: Path | None, preset_name: str) -> str:
    """The file type to write: output_ext, or with "auto" the preset's own container (MP4 preset -> .mp4)."""
    if output_ext != "auto":
        return output_ext
    try:
        preset = load_preset(preset_file, preset_name) if preset_file else {}
    except HandBrakeError:
        return "mkv"          # the encode itself reports the broken preset
    return _FORMAT_EXT.get(preset.get("FileFormat"), "mkv")


def check_preset(preset: dict, langs: LanguagesConfig, output_ext: str = "mkv") -> PresetCheck:
    c = PresetCheck()
    if output_ext == "auto":
        output_ext = _FORMAT_EXT.get(preset.get("FileFormat"), "mkv")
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
    burning = burn_settings(preset)
    if burning:
        c.notes.append(f"the preset would burn a subtitle into the picture ({', '.join(burning)}); DiscRip turns "
                       f"that off so every subtitle stays a track you can switch on and off")
    fmt = preset.get("FileFormat")
    if fmt in _FORMAT_EXT and _FORMAT_EXT[fmt] != output_ext:
        c.notes.append(f"preset container is {fmt} but output_ext is {output_ext!r}")
    if output_ext in ("mp4", "m4v") and langs.subtitles:
        c.notes.append("MP4 can't hold Blu-ray (PGS) subtitles (DVD subtitles are fine); use MKV for Blu-rays")
    return c


# Settings that make HandBrake burn a subtitle into the picture. SubtitleBurnBDSub/DVDSub
# ("burn in Blu-ray/DVD subtitles") burn the first picture subtitle even when
# SubtitleBurnBehavior is "none", and then that subtitle is no longer a track.
NO_BURN = {"SubtitleBurnBehavior": "none", "SubtitleBurnBDSub": False, "SubtitleBurnDVDSub": False}


def burn_settings(preset: dict) -> list[str]:
    """The preset's settings that would burn subtitles in, e.g. ['SubtitleBurnBDSub = true']."""
    out = []
    for key, off in NO_BURN.items():
        val = preset.get(key, off)
        if val not in (off, None, ""):
            out.append(f"{key} = {json.dumps(val)}")
    return out


def no_burn_preset_file(preset_file: Path, preset_name: str, folder: Path, stem: str) -> Path | None:
    """If the preset would burn subtitles in, write a copy with burn-in off and return its path.
    The copy goes next to the output (HandBrake can always read there, also as a Flatpak)."""
    preset = load_preset(preset_file, preset_name)
    if not burn_settings(preset):
        return None
    try:
        data = json.loads(Path(preset_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    copy = {k: v for k, v in (data.items() if isinstance(data, dict) else []) if k.startswith("Version")}
    copy["PresetList"] = [{**preset, **NO_BURN}]
    path = Path(folder) / f".{stem}.discrip-preset.json"
    path.write_text(json.dumps(copy, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def language_args(langs: LanguagesConfig) -> list[str]:
    """--audio-lang-list dan,eng --all-audio --subtitle-lang-list dan,eng --all-subtitles"""
    extra = ["und"] if langs.keep_untagged else []
    args = ["--audio-lang-list", ",".join(langs.audio + extra), "--all-audio"]
    if langs.subtitles:
        args += ["--subtitle-lang-list", ",".join(langs.subtitles + extra), "--all-subtitles"]
    return args


def _num(v) -> str:
    return str(int(v)) if isinstance(v, (int, float)) and float(v).is_integer() else str(v)


def audio_track_args(preset: dict, numbers: list[int]) -> list[str]:
    """--audio 1,3 plus the preset's own audio settings for each track.

    With --audio, HandBrakeCLI stops applying the preset's AudioList and falls back to its own
    defaults (e.g. MP3), so every setting is passed per output track, read from the preset: each
    selected track gets every AudioList entry, or only the first one for secondary tracks when
    the preset says so (AudioSecondaryEncoderMode, HandBrake's default).
    """
    entries = [e for e in (preset.get("AudioList") or []) if isinstance(e, dict)]
    if not numbers:
        return ["--audio", "none"]
    if not entries:
        return ["--audio", ",".join(map(str, numbers))]
    first_only = preset.get("AudioSecondaryEncoderMode", True)
    cols = {k: [] for k in ("-a", "-E", "-B", "-Q", "-6", "-R", "-D", "--gain", "--normalize-mix")}
    quality_any = False
    for i, n in enumerate(numbers):
        for e in (entries if i == 0 or not first_only else entries[:1]):
            quality = bool(e.get("AudioTrackQualityEnable"))
            quality_any |= quality
            cols["-a"].append(str(n))
            cols["-E"].append(str(e.get("AudioEncoder", "av_aac")))
            cols["-B"].append("" if quality else _num(e.get("AudioBitrate", "")))
            cols["-Q"].append(_num(e.get("AudioTrackQuality", "")) if quality else "")
            cols["-6"].append(str(e.get("AudioMixdown", "")))
            cols["-R"].append(str(e.get("AudioSamplerate", "auto")) or "auto")
            cols["-D"].append(_num(e.get("AudioTrackDRCSlider", 0.0)))
            cols["--gain"].append(_num(e.get("AudioTrackGainSlider", 0.0)))
            cols["--normalize-mix"].append("1" if e.get("AudioNormalizeMixLevel") else "0")
    if not quality_any:
        del cols["-Q"]
    out = []
    for flag, vals in cols.items():
        if any(vals):
            out += [flag, ",".join(vals)]
    return out


def track_args(extra: list[str], audio: list[int] | None, subtitles: list[int] | None,
               preset: dict | None = None) -> list[str]:
    """Exact track numbers (--audio 1,3 / --subtitle 1,2) replace the language selection for that kind."""
    out, skip = [], {}
    if audio is not None:
        skip.update({"--audio-lang-list": 1, "--all-audio": 0})
    if subtitles is not None:
        skip.update({"--subtitle-lang-list": 1, "--all-subtitles": 0})
    it = iter(extra)
    for a in it:
        if a in skip:
            for _ in range(skip[a]):
                next(it, None)
            continue
        out.append(a)
    if audio is not None:
        out += audio_track_args(preset or {}, audio)
    if subtitles is not None:
        out += ["--subtitle", ",".join(map(str, subtitles)) if subtitles else "none"]
    return out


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

STUCK = 600.0                # seconds without any progress before an encode is taken for stuck


class StuckError(HandBrakeError):
    pass


class StuckWatch:
    """Raises StuckError when an encode hasn't moved for `limit` seconds. Time it is paused (by you or for a rip)
    or the PC sleeps doesn't count. Putting the file together at the end says nothing, so it gets longer."""

    def __init__(self, file: Path, limit: float | None = None, clock=time.monotonic):
        self.file, self.limit, self.clock = file, limit or STUCK, clock
        self.moved = self.last = clock()
        self.seen, self.size = None, -1

    def line(self, seen) -> None:
        """A line of output: `seen` is how far the encode is, or the line itself when it says something else."""
        if seen != self.seen:
            self.seen, self.moved = seen, self.clock()

    def tick(self, paused: bool, finishing: bool = False) -> None:
        now = self.clock()
        if paused or now - self.last > 60:
            self.moved += now - self.last                    # stood still, or the PC slept
        self.last = now
        limit = self.limit * (4 if finishing else 1)
        if now - self.moved < limit:
            return
        try:
            size = self.file.stat().st_size
        except OSError:
            size = -1
        if size != self.size:                                # it still writes
            self.size, self.moved = size, now
            return
        raise StuckError(f"the encode didn't move for {round(limit / 60)} minutes, so it was stopped")


_PROCESSOR = {"h264": "x264", "h264_10bit": "x264_10bit", "h265": "x265", "h265_10bit": "x265_10bit",
              "h265_12bit": "x265_12bit", "av1": "svt_av1", "av1_10bit": "svt_av1_10bit"}


def processor_args(preset: dict) -> list[str]:
    """What makes this preset encode with the processor instead of the graphics card ([] when it does already)."""
    m = re.match(r"(nvenc|qsv|vce|mf|vt)_(.+)$", str(preset.get("VideoEncoder") or "").lower())
    if not m or m[2] not in _PROCESSOR:
        return []
    out = ["-e", _PROCESSOR[m[2]], "--encoder-preset", "6" if "av1" in m[2] else "slow",
           "--encoder-profile", "auto", "--encoder-level", "auto"]
    if preset.get("VideoOptionExtra"):                       # words only the graphics card knows
        out += ["-x", ""]
    return out + (["--disable-hw-decoding"] if preset.get("VideoHWDecode") else [])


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

    watch = StuckWatch(tmp)

    def on_line(line: str) -> None:
        if state.feed(line):
            watch.line(state.fraction)
            if on_progress:
                on_progress(state.fraction, state.status, state.eta)
            else:
                bar.update(state.fraction, state.status, state.eta)
            return
        watch.line(line)
        low = line.lower()
        if "error" in low or "invalid" in low or "failed" in low or "no title found" in low:
            errors.append(line.strip())
        log.debug("HandBrake: %s", line)

    no_burn = no_burn_preset_file(preset_file, preset_name, dst.parent, dst.stem)
    if no_burn:
        log.info("Subtitle burn-in is switched off for this encode (the preset has it on); all subtitles "
                 "stay separate tracks.")
    cmd = build_command(tool, no_burn or preset_file, preset_name, src, tmp, extra)
    log.info("Encoding %s -> %s", src.name, dst)
    try:
        rc = proc.stream(cmd, on_line, split_cr=True, check=False, keep_tail=200,
                         on_tick=lambda p: watch.tick(proc.is_paused(p), state.fraction >= 0.9995))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        if bar:
            bar.done()
        if no_burn:
            no_burn.unlink(missing_ok=True)
    if rc != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        detail = "\n    ".join(errors[-6:])
        raise HandBrakeError(f"HandBrakeCLI failed on {src.name} (exit code {rc})" + (f":\n    {detail}" if detail else ""))
    tmp.replace(dst)
    log.info("Encoded %s (%.2f GB, was %.2f GB)", dst.name, dst.stat().st_size / 1e9, src.stat().st_size / 1e9)
    return dst
