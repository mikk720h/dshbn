#!/usr/bin/env python3
"""Fake HandBrakeCLI: imports a preset, applies its track-selection rules (or the CLI
language override), prints '\\r'-separated progress and writes a smaller output file with a
<file>.tracks.json sidecar (see fake_makemkvcon.py).

Environment:
  FAKE_HB_FAIL   exit 1 with an error
  FAKE_HB_EMPTY  "succeed" but leave an empty output file
  FAKE_HB_SLOW   seconds to sleep between progress lines
  FAKE_HB_LOG    append argv (JSON) to this file
"""

import json
import os
import sys
import time


def arg(argv, *names, default=None):
    for i, a in enumerate(argv):
        if a in names and i + 1 < len(argv):
            return argv[i + 1]
    return default


def find_preset(path, name):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)

    def walk(items):
        for p in items:
            if p.get("Folder"):
                yield from walk(p.get("ChildrenArray", []))
            else:
                yield p
    return next((p for p in walk(data.get("PresetList", [])) if p.get("PresetName") == name), None)


def select(tracks, kind, lang_list, behavior):
    ts = [t for t in tracks if t["type"] == kind]
    langs = [x.lower() for x in (lang_list or [])]
    if langs and "any" not in langs:
        ts = [t for t in ts if t["lang"] in langs]
    if behavior == "none":
        return []
    if behavior == "first":
        return ts[:1]
    return ts


def main(argv):
    if os.environ.get("FAKE_HB_LOG"):
        with open(os.environ["FAKE_HB_LOG"], "a") as fh:
            fh.write(json.dumps(argv) + "\n")
    src, dst = arg(argv, "-i", "--input"), arg(argv, "-o", "--output")
    preset_file, preset_name = arg(argv, "--preset-import-file"), arg(argv, "-Z", "--preset")
    if not (src and dst and preset_file and preset_name):
        print("Missing -i/-o/--preset-import-file/-Z", file=sys.stderr)
        return 1
    preset = find_preset(preset_file, preset_name)
    if preset is None:
        print(f"Invalid preset {preset_name}", file=sys.stderr)
        return 1
    print("[00:00:00] hb_init: starting libhb thread", file=sys.stderr)
    try:
        with open(src + ".tracks.json") as fh:
            info = json.load(fh)
    except OSError:
        print("No title found.", file=sys.stderr)
        return 3
    if os.environ.get("FAKE_HB_FAIL"):
        print("ERROR: encoder failed", file=sys.stderr)
        return 1

    tracks = info["tracks"]

    def by_number(kind, spec):
        ts = [t for t in tracks if t["type"] == kind]
        if spec == "none":
            return []
        nums = [int(n) for n in spec.split(",")]
        if any(n < 1 or n > len(ts) for n in nums):
            print(f"ERROR: invalid {kind} track {spec}", file=sys.stderr)
            sys.exit(1)
        return [ts[n - 1] for n in nums]

    if arg(argv, "-a", "--audio"):
        audio = by_number("audio", arg(argv, "-a", "--audio"))
    elif "--all-audio" in argv:
        audio = select(tracks, "audio", arg(argv, "--audio-lang-list", default="").split(","), "all")
    else:
        audio = select(tracks, "audio", preset.get("AudioLanguageList"), preset.get("AudioTrackSelectionBehavior", "first"))
    if arg(argv, "-s", "--subtitle"):
        subs = by_number("subtitles", arg(argv, "-s", "--subtitle"))
    elif "--all-subtitles" in argv:
        subs = select(tracks, "subtitles", arg(argv, "--subtitle-lang-list", default="").split(","), "all")
    else:
        subs = select(tracks, "subtitles", preset.get("SubtitleLanguageList"),
                      preset.get("SubtitleTrackSelectionBehavior", "none"))
    video = [t for t in tracks if t["type"] == "video"][:1]
    # Like HandBrake: "burn in Blu-ray/DVD subtitles" burns the first picture subtitle even with
    # SubtitleBurnBehavior "none"; a burned subtitle is no longer a track.
    if subs and (preset.get("SubtitleBurnBehavior", "none") != "none"
                 or (preset.get("SubtitleBurnBDSub") and subs[0].get("codec") == "PGS")
                 or (preset.get("SubtitleBurnDVDSub") and subs[0].get("codec") == "VobSub")):
        print("[00:00:01]  * subtitle track 1 -> Render/Burn-in", file=sys.stderr)
        subs = subs[1:]

    slow = float(os.environ.get("FAKE_HB_SLOW", "0"))
    for pct in (0.0, 12.5, 45.2, 78.9, 100.0):
        if pct == 0:
            sys.stdout.write("Encoding: task 1 of 1, 0.00 %\r")
        else:
            sys.stdout.write(f"Encoding: task 1 of 1, {pct:.2f} % (87.34 fps, avg 90.12 fps, ETA 00h0{int(9 - pct / 12)}m10s)\r")
        sys.stdout.flush()
        time.sleep(slow or 0.01)
    sys.stdout.write("\n")
    print("Muxing: this may take awhile...")

    with open(dst, "wb") as fh:
        if not os.environ.get("FAKE_HB_EMPTY"):
            fh.write(b"\x1a\x45\xdf\xa3" + b"\1" * 1024)
    with open(dst + ".tracks.json", "w") as fh:
        json.dump({"duration": info["duration"], "tracks": video + audio + subs}, fh)
    print("Encode done!", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
