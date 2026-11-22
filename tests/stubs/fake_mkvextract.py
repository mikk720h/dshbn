#!/usr/bin/env python3
"""Fake mkvextract for tests, reading <file>.tracks.json:

  mkvextract <file> chapters --simple <out>     chapter times ("chapters": [seconds, ...])
  mkvextract <file> tracks <id>:<out.sup> ...   a PGS stream with that track's "lines" events
  mkvextract <file> timestamps_v2 <id>:<out> ... one timestamp per "lines" event
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pgs import make_sup  # noqa: E402


def ts(sec):
    ms = int(round(sec * 1000))
    return f"{ms // 3600000:02d}:{ms % 3600000 // 60000:02d}:{ms % 60000 // 1000:02d}.{ms % 1000:03d}"


def main(argv):
    if len(argv) < 3:
        print("usage: fake_mkvextract file chapters --simple out | file tracks id:out ...")
        return 2
    with open(argv[0] + ".tracks.json") as fh:
        info = json.load(fh)
    if argv[1] == "chapters" and len(argv) == 4 and argv[2] in ("--simple", "-s"):
        with open(argv[3], "w") as fh:
            for n, c in enumerate(info.get("chapters", []), 1):
                fh.write(f"CHAPTER{n:02d}={ts(c)}\nCHAPTER{n:02d}NAME=Chapter {n}\n")
        return 0
    if argv[1] == "tracks":
        tracks = info["tracks"]                       # mkvmerge ids = position in this list
        for spec in argv[2:]:
            tid, out = spec.split(":", 1)
            t = tracks[int(tid)]
            with open(out, "wb") as fh:
                fh.write(make_sup(int(t.get("lines", 3))))
            if t.get("text"):                           # the language its pictures read as (fake_subtitleedit)
                with open(out + ".text", "w") as fh:
                    fh.write(t["text"])
        return 0
    if argv[1] == "timestamps_v2":
        tracks = info["tracks"]
        for spec in argv[2:]:
            tid, out = spec.split(":", 1)
            with open(out, "w") as fh:
                fh.write("# timestamp format v2\n")
                fh.writelines(f"{i * 1000}\n" for i in range(int(tracks[int(tid)].get("lines", 3))))
        return 0
    print(f"unsupported: {argv[1:]}")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
