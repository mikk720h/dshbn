"""Double check, in the episode review: are the ticked titles really the episodes, and is a title that was left out
really none of them? From what the disc itself says: every length against the season's list (a PAL disc plays 4%
faster than the list says), whether a left-out title would fit better in an episode's place, and the sound and
subtitle tracks an extra seldom has. Nothing is changed; it only tells."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from discrip.progress import fmt_duration
from discrip.series import PAL_SPEEDUP, cut_short, full_length

CLOSE = 120            # seconds from the expected length: fits (the lists round to minutes, some count the adverts)
FAR = 300              # ... further off than this can hardly be that episode
CLEARLY = 60           # one choice is better than another when its lengths are this much closer, together
EPISODE_LIKE = 0.6     # a left-out title from this much of an episode's length on is looked at

OK, LOOK, UNKNOWN = "ok", "look", "unknown"


@dataclass
class Row:
    plan: object
    expected: int = 0                     # seconds, 0 = not known
    why: str = ""                         # what is odd about it; "" = nothing


@dataclass
class Result:
    verdict: str                          # OK, LOOK or UNKNOWN
    headline: str
    rows: list[Row] = field(default_factory=list)            # the ticked episodes, in order
    others: list[tuple] = field(default_factory=list)        # (plan, what about it): long titles left out
    pal: bool = False


def _rate(title) -> str:
    video = next((s for s in title.streams if s.type == "video"), None)
    return str(video.attrs.get(21, "")) if video else ""


def _listed(plan, runtimes) -> int:
    """The length of the episode(s) this title is numbered as, in the season's list (seconds); 0 = not known."""
    each = [int(runtimes[n - 1] or 0) if 0 < n <= len(runtimes) else 0 for n in plan.numbers]
    return sum(each) * 60 if each and all(each) else 0


def _tracks(title) -> tuple[int, int]:
    kinds = Counter(s.type for s in title.streams)
    return kinds["audio"], kinds["subtitle"]


def _says(tracks: tuple[int, int]) -> str:
    one = lambda n, what: f"{n or 'no'} {what}{'' if n == 1 else 's'}"                                    # noqa: E731
    return f"{one(tracks[0], 'sound track')} and {one(tracks[1], 'subtitle track')}"


def _apart(lengths, expected) -> int:
    return sum(abs(a - b) for a, b in zip(lengths, expected))


def check(plans, runtimes=(), season: int | None = None) -> Result:
    """`runtimes`: the minutes of the season's episodes 1, 2, 3, ... (0 = not known)."""
    eps = [p for p in plans if p.include and p.kind == "episode"]
    if not eps:
        return Result(UNKNOWN, "No title is ticked as an episode, so there is nothing to check.")
    rows = [Row(p) for p in eps]
    runtimes = list(runtimes or [])
    listed = [_listed(p, runtimes) if season is None or p.season == season else 0 for p in eps]
    lengths = [full_length(p.title) for p in eps]
    known = [i for i, x in enumerate(listed) if x and getattr(eps[i], "split_from", None) is None]
    pal = False
    if known:
        have, want = [lengths[i] for i in known], [listed[i] for i in known]
        fast = [round(x / PAL_SPEEDUP) for x in want]
        may = all(_rate(eps[i].title)[:2] in ("25", "50", "") for i in known)
        pal = may and _apart(have, fast) < _apart(have, want)
        for i, x in zip(known, fast if pal else want):
            rows[i].expected = x
            off = lengths[i] - x
            if abs(off) > (FAR if len(eps[i].numbers) == 1 else FAR * 2):
                rows[i].why = f"{round(abs(off) / 60)} min {'longer' if off > 0 else 'shorter'} than it should be"

    usual = Counter(_tracks(p.title) for p in eps).most_common(1)[0]
    for r in rows:
        mine = _tracks(r.plan.title)
        if len(eps) >= 3 and usual[1] >= len(eps) - 1 and mine != usual[0] and (mine[1] == 0 or mine[0] < usual[0][0]):
            r.why = "; ".join(x for x in (r.why, f"it has {_says(mine)}, the others {_says(usual[0])}") if x)

    shortest = min(lengths)
    others, better, tied = [], [], []
    for p in plans:
        if p.include or p.kind == "film" or full_length(p.title) < EPISODE_LIKE * shortest:
            continue
        if "play all" in p.note.lower() or "play-all" in p.note.lower() or "duplicate" in p.note.lower() \
                or full_length(p.title) > 1.6 * max(lengths):
            continue
        said, mine = [], _tracks(p.title)
        if usual[1] >= 2 and mine != usual[0] and (mine[1] == 0 or mine[0] < usual[0][0]):
            said.append(f"it has {_says(mine)}, the episodes {_says(usual[0])}: an extra is often like that")
        elif usual[1] >= 2 and mine == usual[0]:
            said.append("it has the same tracks as the episodes")
        if known and len(known) == len(eps):
            gain, r = _in_place_of(p, rows, plans)
            if gain > CLEARLY:
                better.append((gain, p, r))
                said.insert(0, f"the lengths fit better with it instead of title {r.plan.title.id} ({r.plan.code})")
            elif gain < -CLEARLY:
                said.insert(0, "it fits none of the episodes as well as the ticked ones")
            else:
                tied.append(p)
                said.insert(0, f"by its length it could just as well be {r.plan.code}")
        others.append((p, "; ".join(said) or "nothing on the disc says what it is"))

    if better:
        gain, p, r = max(better, key=lambda x: x[0])
        r.why = "; ".join(x for x in (r.why, f"title {p.title.id} ({fmt_duration(full_length(p.title))}) fits better") if x)
    odd = [r for r in rows if r.why]
    cut = [r for r in rows if cut_short(r.plan.title)]
    if better or odd:
        what = ", ".join(r.plan.code for r in odd)
        return Result(LOOK, f"Look at {what} before you rip.", rows, others, pal)
    if not known or len(known) < len(eps):
        return Result(UNKNOWN, "DiscRip can't tell: the season's list doesn't give the length of every episode here. "
                               "Nothing looks wrong.", rows, others, pal)
    if tied:
        return Result(UNKNOWN, "The ticked titles fit, but their lengths can't rule out "
                      + ", ".join(f"title {p.title.id}" for p in tied) + ".", rows, others, pal)
    loose = [r for r in rows if abs(full_length(r.plan.title) - r.expected) > CLOSE * len(r.plan.numbers)]
    if loose:
        return Result(UNKNOWN, "Nothing fits better, but " + ", ".join(r.plan.code for r in loose)
                      + " is a few minutes off.", rows, others, pal)
    return Result(OK, "Everything fits: by their lengths, the right titles are ticked." if not cut else
                  "Everything fits, going by the lengths in the disc's own index.", rows, others, pal)


def _in_place_of(p, rows: list[Row], plans) -> tuple[int, Row]:
    """How much closer (seconds) the lengths get when `p` is an episode instead of one of the ticked titles: put
    where that one was, or where `p` is in the list or on the disc, the others moving up. And instead of which."""
    want = [r.expected for r in rows]
    now = _apart([full_length(r.plan.title) for r in rows], want)
    place = {id(x): i for i, x in enumerate(plans)}
    best = None
    for r in rows:
        rest = [x.plan for x in rows if x is not r]
        orders = [[p if x is r else x.plan for x in rows]]
        for key in (lambda x: place[id(x)], lambda x: x.title.id):
            if [key(x) for x in rest] == sorted(key(x) for x in rest):
                orders.append(sorted([*rest, p], key=key))
        for order in orders:
            gain = now - _apart([full_length(x.title) for x in order], want)
            if best is None or gain > best[0]:
                best = (gain, r)
    return best


def html(r: Result) -> str:
    """The answer for the window."""
    from html import escape
    red = "color:#d23f3f"
    out = [f"<p style='font-size:large'><b{f' style={chr(34)}{red}{chr(34)}' if r.verdict == LOOK else ''}>"
           f"{escape(r.headline)}</b></p>"]
    if r.rows:
        out.append("<table cellpadding=4><tr><th align=left>Episode</th><th align=left>On the disc</th>"
                   "<th align=left>Should be about</th><th></th></tr>")
        for x in r.rows:
            name = f"{x.plan.code} {x.plan.episode_title}".strip()
            note = f"<span style='{red}'>{escape(x.why)}</span>" if x.why else "fits" if x.expected else ""
            out.append(f"<tr><td>{escape(name)}</td><td>{fmt_duration(full_length(x.plan.title))}</td>"
                       f"<td>{fmt_duration(x.expected) if x.expected else 'not known'}</td><td>{note}</td></tr>")
        out.append("</table>")
    if r.pal:
        out.append("<p>This is a European (PAL) disc: it plays 4% faster than the list says, and that is counted in.</p>")
    if r.others:
        out.append("<p><b>Left out, but as long as an episode:</b></p><ul>" + "".join(
            f"<li>Title {p.title.id} ({fmt_duration(full_length(p.title))}): {escape(why)}.</li>" for p, why in r.others)
            + "</ul>")
    out.append("<p>This goes by lengths and tracks. What is said in the episodes can only be checked once they are "
               "ripped.</p>")
    return "".join(out)
