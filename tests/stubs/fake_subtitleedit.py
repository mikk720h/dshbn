#!/usr/bin/env python3
"""Fake `SubtitleEdit /convert <file> srt /ocrengine:tesseract /outputfolder:<dir> /overwrite`:
writes <dir>/<name>.srt with some lines in the language fake_mkvextract left in <file>.text."""

import os
import sys

TEXT = {
    "eng": "I don't know what you want. It's not my fault, and he told me that. Where is she now?",
    "dan": "Jeg ved ikke hvad du vil. Det er ikke min skyld, og han har sagt noget af det til mig.",
    "ger": "Ich weiss nicht, was du willst. Das ist nicht meine Schuld und er hat es mir gesagt.",
    "jpn": "Iii1 l'7 BEJ 1ft ffil ZEE xi JB ff] Lk 7f",       # what English OCR makes of Japanese
}


def main(argv):
    if len(argv) < 3 or argv[0] != "/convert":
        print("usage: fake_subtitleedit /convert file srt ...")
        return 2
    src = argv[1]
    out = next((a.split(":", 1)[1] for a in argv if a.startswith("/outputfolder:")), os.path.dirname(src))
    try:
        with open(src + ".text") as fh:
            lang = fh.read().strip()
    except OSError:
        lang = ""
    line = TEXT.get(lang, "")
    name = os.path.splitext(os.path.basename(src))[0] + ".srt"
    with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
        for n in range(1, 13):
            fh.write(f"{n}\n00:00:{n:02d},000 --> 00:00:{n:02d},900\n{line}\n\n")
    print("1 file(s) converted")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
