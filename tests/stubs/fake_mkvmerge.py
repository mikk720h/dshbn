#!/usr/bin/env python3
"""Fake mkvmerge for tests.

  mkvmerge -J <file>                                   reports the tracks recorded in <file>.tracks.json
  mkvmerge -o <out.mkv> --split parts:A-B,C-D <src>    writes <out>-001.mkv, <out>-002.mkv ... (one per range)
  mkvmerge -o <out.mkv> <a.mkv> + <b.mkv>              appends b to a (durations add up)
"""

import json
import os
import sys


def seconds(ts):
    h, m, s = ts.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def identify(path):
    root, ext = os.path.splitext(path)
    candidates = [path + ".tracks.json", f"{root}.incomplete{ext}.tracks.json"]  # after the encoder's rename
    try:
        sidecar = next(c for c in candidates if os.path.exists(c))
        with open(sidecar) as fh:
            tracks = json.load(fh)
    except (OSError, StopIteration):
        print(json.dumps({"errors": ["not an mkv"], "tracks": []}))
        return 2
    print(json.dumps({"container": {"recognized": True,
                                    "properties": {"duration": int(tracks["duration"] * 1e9)}},
                      "tracks": [
        {"id": i, "type": t["type"], "codec": t.get("codec", ""),
         "properties": {"language": t["lang"],
                        **({"track_name": t["name"]} if t.get("name") else {}),
                        **({"audio_channels": t["channels"]} if t.get("channels") else {})}}
        for i, t in enumerate(tracks["tracks"])
    ]}))
    return 0


def split(out, spec, src, opts=()):
    """opts: --subtitle-tracks 2,4 / --no-subtitles / --language 4:eng, applied to every piece."""
    if os.environ.get("FAKE_MKVMERGE_FAIL"):
        print("Error: fake split failure")
        return 2
    with open(src + ".tracks.json") as fh:
        info = json.load(fh)
    opts, keep, langs, drop = list(opts), None, {}, set()
    while opts:
        o = opts.pop(0)
        if o == "--no-subtitles":
            keep = set()
        elif o == "--subtitle-tracks":
            keep = {int(x) for x in opts.pop(0).split(",")}
        elif o == "--language":
            tid, lang = opts.pop(0).split(":")
            langs[int(tid)] = lang
        elif o in ("-D", "-A"):
            drop.add({"-D": "video", "-A": "audio"}[o])
    tracks = []
    for i, t in enumerate(info["tracks"]):
        if t["type"] == "subtitles" and keep is not None and i not in keep:
            continue
        if t["type"] in drop:
            continue
        tracks.append({**t, "lang": langs.get(i, t["lang"])})
    info = {**info, "tracks": tracks}
    if not spec.startswith("parts:"):
        print(f"Error: unsupported split mode {spec}")
        return 2
    root, ext = os.path.splitext(out)
    for n, rng in enumerate(spec[len("parts:"):].split(","), 1):
        a, b = rng.split("-")
        start, end = seconds(a), (seconds(b) if b else info["duration"])
        piece = f"{root}-{n:03d}{ext}"
        with open(piece, "wb") as fh:
            fh.write(b"\x1a\x45\xdf\xa3" + b"\0" * 512)
        with open(piece + ".tracks.json", "w") as fh:
            json.dump({**info, "duration": end - start, "cut": [start, end]}, fh)
    print("Multiplexing took 0 seconds.")
    return 0


def remux(out, option, ids, src):
    """`-o out --subtitle-tracks 2,4 src` / `-o out --no-subtitles src`: keep only those subtitle ids."""
    with open(src + ".tracks.json") as fh:
        info = json.load(fh)
    if ids != "all":
        keep = {int(x) for x in ids.split(",")} if ids else set()
        info["tracks"] = [t for i, t in enumerate(info["tracks"]) if t["type"] != "subtitles" or i in keep]
    with open(out, "wb") as fh:
        fh.write(bytes((0x1A, 0x45, 0xDF, 0xA3)) + bytes(256))
    with open(out + ".tracks.json", "w") as fh:
        json.dump(info, fh)
    return 0


def append(out, files):
    infos = []
    for f in files:
        with open(f + ".tracks.json") as fh:
            infos.append(json.load(fh))
    with open(out, "wb") as fh:
        fh.write(bytes((0x1A, 0x45, 0xDF, 0xA3)) + bytes(256))
    with open(out + ".tracks.json", "w") as fh:
        json.dump({**infos[0], "duration": sum(i["duration"] for i in infos)}, fh)
    return 0


def main(argv):
    if len(argv) >= 5 and argv[0] == "-o" and "+" in argv:
        return append(argv[1], [a for a in argv[2:] if a != "+"])
    if len(argv) == 2 and argv[0] == "-J":
        return identify(argv[1])
    if len(argv) == 3 and argv[0] == "-o":                      # plain rewrite: every track kept
        return remux(argv[1], "", "all", argv[2])
    if len(argv) == 5 and argv[0] == "-o" and argv[2] == "--subtitle-tracks":
        return remux(argv[1], argv[2], argv[3], argv[4])
    if len(argv) == 4 and argv[0] == "-o" and argv[2] == "--no-subtitles":
        return remux(argv[1], argv[2], "", argv[3])
    if len(argv) >= 5 and argv[0] == "-o" and "--split" in argv:
        at = argv.index("--split")
        return split(argv[1], argv[at + 1], argv[-1], argv[2:at] + argv[at + 2:-1])
    print("usage: fake_mkvmerge -J file | -o out --split parts:... src")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
