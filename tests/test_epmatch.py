"""The files of a season matched to its episodes, on the real numbers of The Tudors seasons 1 and 2 (20 files
whose names are right: how often each telling word is said in their Danish and English subtitles, and how long
they are)."""

import itertools
import json
import unittest
from pathlib import Path

from discrip import epmatch

DATA = json.loads((Path(__file__).parent / "fixtures" / "epcheck_tudors.json").read_text(encoding="utf-8"))
DISCS = {"1": [[1, 2, 3, 4], [5, 6, 7], [8, 9, 10]], "2": [[1, 2, 3, 4], [5, 6, 7], [8, 9, 10]]}


def run(season, held, named, exact=True, langs=("counts", "eng_counts"), lengths=True):
    """held: the episodes the files really hold; named: the names they have."""
    d = DATA[season]
    kws = {int(e): set(v.split()) - {"afsnit"} for e, v in d["keywords"].items()}
    text = [dict.fromkeys(kws, 0.0) for _ in held]
    for c, w in (("counts", "words_read"), ("eng_counts", "eng_words_read")):
        if c in langs:
            got, _ = epmatch.text_scores({k: [v[e - 1] for e in held] for k, v in d[c].items()},
                                         [d[w][e - 1] for e in held], kws)
            text = [{e: a[e] + b[e] for e in kws} for a, b in zip(text, got)]
    secs = [d["len_s"][e - 1] if lengths else 0 for e in held]
    ex = {i + 1: v for i, v in enumerate(d.get("exact") or [])} if exact else {}
    length, was_exact = epmatch.length_scores(secs, named, dict(enumerate(d["runtimes_min"], 1)), ex)
    return epmatch.match(named, text, length, [True] * len(held), DISCS[season], was_exact)


class RealShowTests(unittest.TestCase):
    def cases(self):
        for season, discs in DISCS.items():
            for i, disc in enumerate(discs):
                for exact in (True, False):
                    yield season, [e for d in discs[:i] for e in d], disc, exact

    def test_right_names_are_left_alone(self):
        for season, before, disc, exact in self.cases():
            with self.subTest(season=season, disc=disc, exact=exact):
                got = run(season, before + disc, before + disc, exact)
                self.assertEqual((got.changes, got.stray), ([], {}))

    def test_every_mix_up_on_a_disc_is_found_and_none_is_made_worse(self):
        fixed = asked = 0
        for season, before, disc, exact in self.cases():
            for held in itertools.permutations(disc):
                if list(held) == disc:
                    continue
                with self.subTest(season=season, disc=disc, held=held, exact=exact):
                    got = run(season, before + list(held), before + disc, exact)
                    names, holds = before + disc, before + list(held)
                    for c in got.changes:
                        right = all(holds[a] == names[b] for a, b in zip(c.ring, c.ring[1:] + c.ring[:1]))
                        self.assertTrue(right or not c.sure, c)        # never a wrong change by itself
                    self.assertTrue(got.changes)
                    ok = {a for c in got.changes if c.sure for a in c.ring}
                    wrong = {i for i, (a, b) in enumerate(zip(names, holds)) if a != b}
                    fixed += ok == wrong
                    asked += ok != wrong
        self.assertGreaterEqual(fixed, 0.9 * (fixed + asked))

    def test_words_or_minutes_alone_never_change_a_right_name(self):
        for season, before, disc, _ in self.cases():
            for kw in ({"langs": ("counts",)}, {"langs": ("eng_counts",)}, {"lengths": False}, {"langs": ()},
                       {"langs": ("counts",), "lengths": False}):
                with self.subTest(season=season, disc=disc, **kw):
                    got = run(season, before + disc, before + disc, **kw)
                    self.assertEqual([c for c in got.changes if c.sure], [])


if __name__ == "__main__":
    unittest.main()
