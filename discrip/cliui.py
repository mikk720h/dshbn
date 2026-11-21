"""Terminal-only interaction (the GUI provides its own versions of these)."""

from __future__ import annotations

import sys

from discrip.progress import fmt_duration
from discrip.titlepick import Candidate


def candidate_table(cands: list[Candidate]) -> str:
    rows = [("ID", "Length", "Ch", "Size", "Playlist", "In order", "Audio", "Subs", "TheDiscDB", "Note")]
    for c in cands:
        t = c.title
        rows.append((str(t.id), fmt_duration(t.duration), str(t.chapters), t.size_human or f"{t.size_bytes / 1e9:.1f} GB",
                     t.source_file, {True: "yes", False: "NO", None: "-"}[c.in_order],
                     ",".join(c.audio_langs) or "-", ",".join(c.sub_langs) or "-", c.db_name[:30] or "-", c.skip))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    lines = ["  ".join(v.ljust(w) for v, w in zip(r, widths)).rstrip() for r in rows]
    lines.insert(1, "  ".join("-" * w for w in widths))
    return "\n".join(lines)


def ask_titles(cands: list[Candidate], why: str) -> list[int] | None:
    """Terminal title picker. Returns None when stdin isn't interactive (watch mode / services)."""
    if not sys.stdin or not sys.stdin.isatty():
        return None
    print(f"\nWhich title is the movie? ({why})\n")
    print(candidate_table(cands))
    valid = {c.title.id for c in cands}
    while True:
        try:
            answer = input("\nTitle ID(s) to rip, comma separated: ").strip()
        except EOFError:
            return None
        try:
            ids = [int(x) for x in answer.replace(" ", "").split(",") if x]
        except ValueError:
            print("Please type numbers, e.g. 1 or 1,2")
            continue
        if ids and all(i in valid for i in ids):
            return ids
        print(f"Choose from: {', '.join(map(str, sorted(valid)))}")
