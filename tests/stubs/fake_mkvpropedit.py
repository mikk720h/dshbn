#!/usr/bin/env python3
"""Fake `mkvpropedit <file> --edit track:aN --set name=... ...`: stores the names in the file's
.tracks.json (the track list fake_mkvmerge reports), like the real one edits the file's header."""

import json
import os
import sys


def sidecar(path):
    root, ext = os.path.splitext(path)
    for c in (path + ".tracks.json", f"{root}.incomplete{ext}.tracks.json"):
        if os.path.exists(c):
            return c
    return None


def main(argv):
    if not argv:
        print("usage: fake_mkvpropedit file --edit track:aN --set name=X ...")
        return 2
    side = sidecar(argv[0])
    if side is None:
        print(f"Error: {argv[0]} is not a Matroska file")
        return 2
    with open(side) as fh:
        info = json.load(fh)
    audio = [t for t in info["tracks"] if t["type"] == "audio"]
    subs = [t for t in info["tracks"] if t["type"] == "subtitles"]
    target = None
    args = iter(argv[1:])
    for a in args:
        if a == "--edit":
            sel = next(args)
            if sel == "info":
                target = info
                continue
            if sel.startswith("track:s"):
                target = subs[int(sel[len("track:s"):]) - 1]
                continue
            if not sel.startswith("track:a"):
                print(f"Error: unsupported selector {sel}")
                return 2
            target = audio[int(sel[len("track:a"):]) - 1]
        elif a == "--set":
            key, value = next(args).split("=", 1)
            if target is info and key == "title":
                info["title"] = value
                continue
            if key == "language" and target is not None and target is not info:
                target["lang"] = value
                continue
            if key != "name" or target is None:
                print(f"Error: unsupported --set {key}")
                return 2
            target["name"] = value
    with open(side, "w") as fh:
        json.dump(info, fh)
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
