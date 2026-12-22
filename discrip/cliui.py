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


def ask_tracks(title, groups) -> dict[int, list[int]] | None:
    """Which of several same-language tracks to keep. None when nobody can answer."""
    if not sys.stdin or not sys.stdin.isatty():
        return None
    print(f"\nTitle {title.id} has more than one track in the same language. Which ones should be kept?")
    out = {}
    for gi, g in enumerate(groups):
        print(f"\n  {g.label}:")
        for n, s in zip(g.numbers, g.streams):
            print(f"    {n}  {s.describe()}")
        while True:
            try:
                answer = input(f"  Keep which {g.kind} track(s)? Number(s), 'all', Enter = {g.numbers[0]}: ").strip()
            except EOFError:
                return None
            if not answer:
                out[gi] = g.numbers[:1]
                break
            if answer.lower() == "all":
                out[gi] = list(g.numbers)
                break
            try:
                nums = [int(x) for x in answer.replace(" ", "").split(",") if x]
            except ValueError:
                nums = []
            if nums and all(n in g.numbers for n in nums):
                out[gi] = nums
                break
            print(f"  Choose from: {', '.join(map(str, g.numbers))}")
    return out


def ask_languages(question: str, offered, suggested: list[str]) -> list[str] | None:
    """Which of the disc's other languages to keep: "jpn" (audio and subtitles), "jpn/a" (audio),
    "jpn/s" (subtitles). Enter = the suggestion; "none" = nothing. None when nobody can answer."""
    from discrip.tracks import lang_name
    if not sys.stdin or not sys.stdin.isatty():
        return None
    print("\n" + question.replace("\\n", "\n"))
    for code, audio, subs in offered:
        has = " and ".join(k for k, ok in (("audio", audio), ("subtitles", subs)) if ok)
        print(f"  {code}  {lang_name(code)} ({has})")
    hint = ", ".join(suggested) or "none"
    codes = {c for c, _, _ in offered}
    while True:
        try:
            answer = input(f"Keep (e.g. jpn = audio + subtitles, jpn/a = audio, jpn/s = subtitles; "
                           f"Enter = {hint}): ").strip().lower()
        except EOFError:
            return None
        if not answer:
            return list(suggested)
        if answer in ("none", "no", "n"):
            return []
        picked = [x.strip() for x in answer.replace(";", ",").split(",") if x.strip()]
        if all(p.partition("/")[0] in codes and p.partition("/")[2] in ("", "a", "s") for p in picked):
            return picked
        print(f"  Choose from: {', '.join(sorted(codes))} (with /a or /s for audio or subtitles only)")


def ask_subtitle_language(lang: str, path, candidates) -> int | None:
    """Which track holds the `lang` subtitles (its track id), NONE_OF_THEM, or None (nobody / Enter)."""
    from discrip.playlist import NONE_OF_THEM
    from discrip.tracks import lang_name
    if not sys.stdin or not sys.stdin.isatty():
        return None
    name = lang_name(lang)
    print(f"\nThe {name} subtitle track of {path} is empty. One of these may hold the {name} subtitles:")
    for s in candidates:
        at = f", e.g. at {fmt_duration(s.sample)}" if s.sample is not None else ""
        print(f"  {s.number or s.id}  tagged {lang_name(s.lang)}, {s.lines} lines{at}")
    numbers = {s.number or s.id: s.id for s in candidates}
    while True:
        try:
            answer = input(f"Which is the {name} one? Number, 'none', Enter = keep the tags as they are: ")
        except EOFError:
            return None
        answer = answer.strip().lower()
        if not answer:
            return None
        if answer == "none":
            return NONE_OF_THEM
        if answer.isdigit() and int(answer) in numbers:
            return numbers[int(answer)]
        print(f"Choose from: {', '.join(map(str, numbers))}, or 'none'")


# --------------------------------------------------------------------------- series

REVIEW_HELP = """Commands:
  Enter / y        accept and rip
  x N              tick/untick title N
  e N M            title N is episode M (M-K: it holds two; only title N changes)
  t N <text>       set the episode title of title N
  m N P            move title N to position P (episodes are renumbered in list order)
  s M              renumber all ticked episodes starting at M
  q                cancel"""


def episode_table(plans, show: str, naming: str) -> str:
    from discrip.series import episode_name
    rows = [("#", "Pos", "Rip", "Code", "Length", "Playlist", "Name / note")]
    for pos, p in enumerate(plans, 1):
        if p.kind == "episode" and p.episode is not None:
            name = episode_name(naming, show, p.season, p.episode, p.episode_title)
        else:
            name = p.episode_title or ""
        note = f"  ({p.note})" if p.note else ""
        rows.append((str(p.title.id), str(pos), "[x]" if p.include else "[ ]", p.code,
                     fmt_duration(p.title.duration), p.title.source_file, name + note))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    out = ["  ".join(v.ljust(w) for v, w in zip(r, widths)).rstrip() for r in rows]
    out.insert(1, "  ".join("-" * w for w in widths))
    return "\n".join(out)


def review_episodes(plans, show: str, naming: str, first_episode: int, session=None) -> bool | None:
    """Edit `plans` in place. True = accepted, False = cancelled, None = not interactive."""
    from discrip import series
    if not sys.stdin or not sys.stdin.isatty():
        return None
    start = series.first_number(plans, first_episode)
    while True:
        series.apply_known_titles(plans, session)
        print("\n" + episode_table(plans, show, naming))
        problems = series.validate_plan(plans)
        for pr in problems:
            print(f"  ! {pr}")
        try:
            cmd = input("\nReview (? for help, Enter to accept): ").strip()
        except EOFError:
            return False
        parts = cmd.split(maxsplit=2)
        try:
            if cmd in ("", "y", "yes"):
                if problems:
                    print("Fix the problems above first.")
                    continue
                return True
            if cmd in ("q", "quit"):
                return False
            if parts[0] == "x":
                series.toggle(plans, int(parts[1]), start)
            elif parts[0] == "e":
                nums = series.parse_episode(parts[2])
                if nums is None:
                    raise ValueError(parts[2])
                series.set_episode(plans, int(parts[1]), *nums)
            elif parts[0] == "t":
                series.set_title(plans, int(parts[1]), parts[2] if len(parts) > 2 else "")
            elif parts[0] == "m":
                series.move(plans, int(parts[1]), int(parts[2]), start)
            elif parts[0] == "s":
                start = int(parts[1])
                series.renumber(plans, start)
            else:
                print(REVIEW_HELP)
        except (IndexError, ValueError, StopIteration):
            print(REVIEW_HELP)


def ask_text(prompt: str, default: str = "") -> str | None:
    if not sys.stdin or not sys.stdin.isatty():
        return None
    try:
        answer = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        return None
    return answer or default


def confirm(prompt: str, default: bool = True) -> bool | None:
    answer = ask_text(f"{prompt} ({'Y/n' if default else 'y/N'})")
    if answer is None:
        return None
    return default if not answer else answer.lower().startswith(("y", "j"))


def ask_film(label: str, duration: int | None, why: str, guesses) -> dict | None:
    """Terminal: which film is this disc? One of the guesses, a name you type, or Enter to leave it."""
    from discrip.progress import fmt_duration
    if not sys.stdin or not sys.stdin.isatty():
        return None
    found = guesses()
    if not found:
        return None
    print(f"\nWhich film is '{label}'" + (f" ({fmt_duration(duration)})" if duration else "") + f"? {why}")
    for n, c in enumerate(found, 1):
        print(f"  {n}  {c['name']} ({c.get('year') or '?'})" + (f", {c['minutes']} min" if c.get("minutes") else ""))
    answer = (ask_text("Number, or type the film's name (Enter = leave it as it is)", "") or "").strip()
    if not answer:
        return None
    if answer.isdigit() and 1 <= int(answer) <= len(found):
        return found[int(answer) - 1]
    from discrip.naming import movie_name
    _, name, year = movie_name("{title} ({year})", override=answer)
    return {"name": name, "year": year}


def ask_editions(display: str, titles, suggested: dict[int, str]) -> dict[int, tuple[str, int]] | None:
    """Terminal: what each version of a film is, and its place in Jellyfin's list of versions."""
    from discrip.pipeline import EDITION_CHOICES
    from discrip.progress import fmt_duration
    if not sys.stdin or not sys.stdin.isatty():
        return None
    print(f"\n{display} is ripped as {len(titles)} versions. Which is which?")
    for n, c in enumerate(EDITION_CHOICES, 1):
        print(f"  {n}  {c}")
    print(f"  {len(EDITION_CHOICES) + 1}  Another name (you type it)")
    out = {}
    for place, t in enumerate(titles, 1):
        start = suggested.get(t.id, "")
        while True:
            answer = ask_text(f"Title {t.id} ({fmt_duration(t.duration)}): number or name", start)
            if answer is None:
                return None
            if answer.isdigit() and 1 <= int(answer) <= len(EDITION_CHOICES):
                name = EDITION_CHOICES[int(answer) - 1]
            elif answer.isdigit() and int(answer) == len(EDITION_CHOICES) + 1:
                name = ask_text("  Its name")
                if name is None:
                    return None
            else:
                name = answer
            if name.strip():
                break
        where = ask_text(f"  Its place in Jellyfin's list (1 = first, the one that plays)", str(place))
        if where is None:
            return None
        out[t.id] = (name.strip(), int(where) if where.isdigit() else place)
    return out
