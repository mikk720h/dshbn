#!/usr/bin/env python3
"""Fake `mkvmerge -J <file>`: reports the tracks recorded in <file>.tracks.json."""

import json
import sys


def main(argv):
    if len(argv) != 2 or argv[0] != "-J":
        print("usage: fake_mkvmerge -J file")
        return 2
    try:
        with open(argv[1] + ".tracks.json") as fh:
            tracks = json.load(fh)
    except OSError:
        print(json.dumps({"errors": ["not an mkv"], "tracks": []}))
        return 2
    print(json.dumps({"container": {"recognized": True,
                                    "properties": {"duration": int(tracks["duration"] * 1e9)}},
                      "tracks": [
        {"id": i, "type": t["type"], "codec": t.get("codec", ""), "properties": {"language": t["lang"]}}
        for i, t in enumerate(tracks["tracks"])
    ]}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
