"""Titles skipped for now are listed when the next disc of that show goes in."""

import tempfile
import unittest
from pathlib import Path

from discrip import series
from discrip.series import Session, skipped_before, skipped_text
from tests.helpers import make_config
from tests.test_window_fit import HAVE_QT, WindowFitTests as _Base


def entry(season, episode, title="", last=None, kind="episode"):
    return {"source_file": "1.mpls", "duration": 2500, "season": season, "episode": episode, "episode_last": last,
            "episode_title": title, "kind": kind}


class SkippedBeforeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_config(Path(tempfile.mkdtemp()))
        self.one, self.two = Session("Firefly", 1), Session("Firefly", 2)
        self.one.record_disc("a", "FIREFLY_D1", [1, 3])
        self.one.discs["a"]["skipped"] = [entry(1, 2, "The Train Job")]
        self.two.record_disc("b", "FIREFLY_S2_D1", [1])
        self.two.discs["b"]["skipped"] = [entry(2, 5, last=6), entry(2, None, "Gag reel", kind="extra")]
        self.other = Session("Heroes", 1)
        self.other.discs["c"] = {"label": "HEROES_D1", "episodes": [], "skipped": [entry(1, 1)]}

    def test_the_whole_show_and_only_that_show(self):
        got = skipped_before(self.cfg, [self.two, self.other, self.one], self.two, "new disc")
        self.assertEqual(got, [("S01E02 The Train Job", "FIREFLY_D1"), ("S02E05-E06", "FIREFLY_S2_D1"),
                               ("Gag reel", "FIREFLY_S2_D1")])
        self.assertEqual(skipped_text(got[:1]), "S01E02 The Train Job (on FIREFLY_D1)")

    def test_not_what_you_have_by_now(self):
        self.assertEqual(skipped_before(self.cfg, [self.one], self.one, "", {2}), [])          # waiting to be encoded
        have = lambda s: {2} if s.season == 1 else set()                                       # noqa: E731
        got = skipped_before(self.cfg, [self.one, self.two], self.two, "b", in_library=have)
        self.assertEqual(got, [])                                             # in the library; the rest is this disc

    def test_another_show_of_the_same_name(self):
        self.one.tmdb_id, self.two.tmdb_id = 1, 2
        self.assertEqual(skipped_before(self.cfg, [self.one, self.two], self.two, "b"), [])


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowTests(_Base):
    def test_shown_on_the_disc_card_and_the_series_tab(self):
        win = self.open()
        store = series.SessionStore(win.cfg.state_dir)
        s = store.start("Firefly", 1)
        s.record_disc("a", "FIREFLY_D1", [1])
        s.discs["a"]["skipped"] = [entry(1, 2)]
        store.save(s)
        win.refresh_session()
        self.assertIn("S01E02 (on FIREFLY_D1)", win.session_label.text())
        self.assertTrue(win.review_btn.isHidden())                            # nothing waits for names
        win._on_details({"format": "DVD"})
        win._on_identified("Firefly", 2002, "tv")
        self.assertTrue(win.disc_skipped.isHidden())
        win._on_details({"skipped": "S01E02 (on FIREFLY_D1)"})
        self.assertFalse(win.disc_skipped.isHidden())
        self.assertIn("S01E02", win.disc_skipped.text())
        win._on_details({"format": "DVD"})                                    # another disc
        win._on_identified("Alien", 1979, "movie")
        self.assertTrue(win.disc_skipped.isHidden())
        self.close(win)


if __name__ == "__main__":
    unittest.main()
