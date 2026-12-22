"""Two cuts of one film on a disc (seamless branching) are pointed out, and named by their lengths."""

import unittest

from discrip.config import LanguagesConfig
from discrip.pipeline import name_editions, suggest_edition
from discrip.titlepick import Candidate, cut_notes
from tests.helpers import make_title

LANGS = LanguagesConfig(audio=["eng"], subtitles=["eng"])


class CutTests(unittest.TestCase):
    def test_two_cuts_of_one_film(self):
        theatrical = make_title(1, 117 * 60, segments=[1, 2, 3, 5, 6, 8])
        directors = make_title(2, 131 * 60, segments=[1, 2, 3, 4, 5, 6, 7, 8])
        other = make_title(3, 95 * 60, segments=[20, 21, 22])
        notes = cut_notes([Candidate(theatrical), Candidate(directors), Candidate(other)])
        self.assertEqual(notes[1], "same film as title 2, 14 min shorter: probably the theatrical cut")
        self.assertEqual(notes[2], "same film as title 1, 14 min longer: a longer cut")
        self.assertNotIn(3, notes)

    def test_same_length_or_skipped_is_no_cut(self):
        a = make_title(1, 117 * 60, segments=[1, 2, 3])
        b = make_title(2, 117 * 60 + 20, segments=[1, 2, 3])
        self.assertEqual(cut_notes([Candidate(a), Candidate(b)]), {})
        c = make_title(3, 131 * 60, segments=[1, 2, 3, 4])
        self.assertEqual(cut_notes([Candidate(a), Candidate(c, skip="play all")]), {})

    def test_shortest_cut_starts_as_theatrical(self):
        self.assertEqual(suggest_edition("", False, shortest=True), "Theatrical Cut")
        self.assertEqual(suggest_edition("Extended Edition", False, shortest=True), "Extended Cut")

        class UI:
            asked = None

            def ask_editions(self, display, titles, suggested):
                UI.asked = suggested
                return None
        long_cut, short_cut = make_title(1, 131 * 60), make_title(2, 117 * 60)
        name_editions(UI(), "Alien (1979)", [long_cut, short_cut], {})
        self.assertEqual(UI.asked, {1: "Director's Cut", 2: "Theatrical Cut"})
        same = [make_title(1, 117 * 60), make_title(2, 117 * 60 + 30)]
        name_editions(UI(), "Alien (1979)", same, {})
        self.assertEqual(UI.asked, {1: "Standard Cut", 2: "Director's Cut"})


if __name__ == "__main__":
    unittest.main()
