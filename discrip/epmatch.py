"""Which file holds which episode, for all the files of a season at once.

Three things are held together: the words of the subtitles (Danish and English, each against TMDB's
summaries), the length of each file against the length of each episode (TheDiscDB's to the second, else
TMDB's whole minutes; a PAL disc plays 4% fast), and that no two files hold the same episode. One of them
alone often can't tell; together they do (tests/fixtures/epcheck_tudors.json: the numbers of a real show)."""

from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import dataclass, field

PAL = 25 / 23.976
SURE_TOTAL, SURE_TEXT, SURE_NEXT = 4.0, 1.0, 2.0    # how much better a change must fit to be made by itself
LEAN = 2.0                                          # ... and to be worth a question
STRAY_TOTAL, STRAY_TEXT = 8.0, 4.0                  # "this looks like an episode no file is named as"
BORDER = 2.0                                        # what an episode of the disc next to it costs
NO = -1e6

ENDINGS = ("ationen", "ations", "ation", "ingen", "ings", "ing", "ancy", "ant", "erne", "ende", "ene", "ers", "ede",
           "ed", "er", "en", "es", "et", "te", "s")


def stem(word: str) -> str:
    """'jousting' -> 'joust', 'pregnancy' -> 'pregn', 'såret' -> 'såret': a word without its ending."""
    for end in ENDINGS:
        if word.endswith(end) and len(word) - len(end) >= 5:
            return word[:-len(end)]
    return word[:-1] if len(word) >= 7 and word.endswith("e") else word


def said(spoken, word: str) -> int:
    """How often a word is said, in any of its forms."""
    s = stem(word)
    if len(s) < 5:
        return spoken.counts.get(word, 0)
    i, n = bisect_left(spoken.keys, s), 0
    while i < len(spoken.keys) and spoken.keys[i].startswith(s):
        n += spoken.counts[spoken.keys[i]]
        i += 1
    return n


def text_scores(counts: dict[str, list[int]], total: list[int], keywords: dict[int, set[str]]
                ) -> tuple[list[dict[int, float]], list[dict[int, list[tuple[float, str]]]]]:
    """How well each file's words fit each episode's summary, and the words that say so. `counts`: how often
    each telling word is said in each file; `total`: the words read in each file (0: couldn't be read)."""
    n, files = max(2, len(keywords)), range(len(total))
    df: dict[str, int] = {}
    for ks in keywords.values():
        for k in ks:
            df[k] = df.get(k, 0) + 1
    out = [dict.fromkeys(keywords, 0.0) for _ in files]
    why: list[dict] = [{e: [] for e in keywords} for _ in files]
    norm = dict.fromkeys(keywords, 0.0)
    read = [f for f in files if total[f]]
    if len(read) < 2:                                # nothing to compare with
        return out, why
    for k, c in counts.items():
        if k not in df or df[k] >= max(2, 0.6 * n):  # in most summaries: the main characters
            continue
        rate = {f: 1500 * c[f] / total[f] for f in read}
        if max(rate.values()) < 1:
            continue
        w, whole = math.log(n / df[k]) / math.log(n), sum(rate.values())
        eps = [e for e in keywords if k in keywords[e]]
        for e in eps:
            norm[e] += w * w
        for f in read:
            others = (whole - rate[f]) / (len(read) - 1)
            gain = max(-0.8, min(2.5, math.log2((rate[f] + 0.7) / (others + 0.7))))
            for e in eps:
                out[f][e] += w * gain
                if gain > 0.5 and c[f] >= 2:
                    why[f][e].append((w * gain, k))
    for f in files:
        for e in keywords:
            out[f][e] /= math.sqrt(max(1.0, norm[e]))
            why[f][e].sort(reverse=True)
    return out, why


def _fit(lengths: list[float], runs: dict[int, list[float]], scale: float, off: float, sigma: float,
         cap: float) -> list[dict[int, float]]:
    return [{e: -min(cap, min((have - r * scale - off) ** 2 for r in rs) / (2 * sigma * sigma)) if have and rs else 0.0
             for e, rs in runs.items()} for have in lengths]


def length_scores(lengths: list[int], named: list[int], minutes: dict[int, int],
                  exact: dict[int, list[int]] | None = None) -> tuple[list[dict[int, float]], bool]:
    """How well each file's length (seconds, 0 = not known) fits each episode's: 0 is a perfect fit, -6 none at
    all. Which speed the disc plays at, and how much longer or shorter every episode is there (a trailer, a
    logo), is what lets the files share out the episodes they are `named` as the best. (scores, whether the lengths were exact ones)."""
    known = [x for x in lengths if x]
    if len(known) < 2:
        return [{} for _ in lengths], False

    def best(have, runs, scales, offs, sigma, per):
        tries = []
        for sc in scales:
            for off in offs(sc):
                m = _fit(have, runs, sc, off, sigma, 6.0)
                tries.append((sum(max(row.get(e, 0.0) for e in named) for row in m) - abs(off) / per, abs(off), m))
        tries.sort(key=lambda t: (-t[0], t[1]))
        top = None
        for q, off, m in tries[:40]:                 # the promising ones: with no episode given out twice
            g = [[row.get(e, 0.0) for e in named] for row in m]
            q = sum(g[f][c] for f, c in enumerate(assign(g))) - off / per
            if top is None or q > top[0] + 1e-9:
                top = (q, m)
        return top
    scales = (1.0, 1 / PAL, PAL)
    if exact and len(known) >= 3 and sum(e in exact for e in named) >= 0.8 * len(named):
        runs = {e: [float(x) for x in exact.get(e, [])] for e in set(minutes) | set(exact)}
        full = [x for e in set(named) for x in runs.get(e, [])]
        got = best([float(x) for x in lengths], runs, scales,
                   lambda sc: {0.0} | {h - x * sc for h in known for x in full if abs(h - x * sc) <= 150}, 8.0, 60.0)
        fits = sum(max(row.values()) > -2 for h, row in zip(lengths, got[1]) if h)
        if fits >= 3 and fits >= 0.75 * len(known):
            return got[1], True
    runs = {e: [float(m)] if m else [] for e, m in minutes.items()}
    if not any(runs.values()):
        return [{} for _ in lengths], False
    got = best([x / 60 for x in lengths], runs, scales, lambda sc: [i / 10 for i in range(-10, 11)], 0.6, 0.5)
    return got[1], False


def assign(cost: list[list[float]]) -> list[int]:
    """The column for each row that makes the sum the largest, no column twice (the Hungarian method).
    There must be at least as many columns as rows."""
    n, m = len(cost), len(cost[0]) if cost else 0
    u, v, p, way = [0.0] * (n + 1), [0.0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        least, used = [math.inf] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], math.inf, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = -cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < least[j]:
                        least[j], way[j] = cur, j0
                    if least[j] < delta:
                        delta, j1 = least[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    least[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            p[j0], j0 = p[j1], j1
    out = [0] * n
    for j in range(1, m + 1):
        if p[j]:
            out[p[j] - 1] = j - 1
    return out


@dataclass
class Change:
    """Files (by their place in the list) that hold each other's episodes: each holds the next one's, the last
    the first one's. sure: the evidence is solid; else it only leans that way."""
    ring: list[int]
    total: float
    text: float
    sure: bool


@dataclass
class Match:
    changes: list[Change] = field(default_factory=list)
    margin: list[float] = field(default_factory=list)       # how much worse every other name fits, per file
    stray: dict[int, int] = field(default_factory=dict)     # file -> the episode it holds, that no file is named as


def match(named: list[int], text: list[dict[int, float]], length: list[dict[int, float]], readable: list[bool],
          discs: list[list[int]] = (), exact: bool = False) -> Match:
    """Hold the names the files have (`named`: their episodes, no two alike) up against the best way to hand
    the same names out."""
    n = len(named)

    def cell(f: int, e: int) -> float:
        got = text[f].get(e, 0.0) + length[f].get(e, 0.0)
        disc = next((d for d in discs if named[f] in d), None)
        if disc and e not in disc:                   # discs follow each other: a mix-up happens at their border
            if not min(disc) - 1 <= e <= max(disc) + 1:
                return NO
            got -= BORDER
        return got
    grid = [[cell(f, e) for e in named] for f in range(n)]
    total = lambda cols: sum(grid[f][c] for f, c in enumerate(cols))     # noqa: E731
    out = Match(margin=[0.0] * n)
    if n < 2:
        return out
    best, top = assign(grid), 0.0
    top = total(best)

    def without(f: int, c: int, g=grid) -> float:
        kept, g[f][c] = g[f][c], NO
        try:
            return total(assign(g))
        finally:
            g[f][c] = kept
    seen: set[int] = set()
    for f in range(n):
        if best[f] == f:
            out.margin[f] = top - without(f, f)
        if best[f] == f or f in seen:
            continue
        ring, g = [f], best[f]
        while g != f:
            ring.append(g)
            g = best[g]
        seen |= set(ring)
        gain = sum(grid[a][best[a]] - grid[a][a] for a in ring)
        words = sum(text[a].get(named[best[a]], 0.0) - text[a].get(named[a], 0.0) for a in ring)
        nxt = min(top - without(a, best[a]) for a in ring)
        sure = (gain >= SURE_TOTAL and nxt >= SURE_NEXT and all(readable[a] for a in ring)
                and (words >= SURE_TEXT or (exact and gain >= 2 * SURE_TOTAL and words >= 0)))
        if sure or (gain >= LEAN and words > 0):
            out.changes.append(Change(ring, gain, words, sure))
    changed = {a for c in out.changes for a in c.ring}
    for f in range(n):                               # an episode nobody is named as
        if f in changed or not readable[f]:
            continue
        free = [e for e in text[f] if e not in named and cell(f, e) > NO / 2]
        if not free:
            continue
        e = max(free, key=lambda x: cell(f, x))
        rest = [cell(f, x) for x in text[f] if x != e]
        if cell(f, e) - grid[f][f] >= STRAY_TOTAL and text[f][e] - text[f].get(named[f], 0.0) >= STRAY_TEXT \
                and cell(f, e) - max(rest) >= SURE_TOTAL:
            out.stray[f] = e
    return out
