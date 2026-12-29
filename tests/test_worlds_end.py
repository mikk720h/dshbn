"""The World's End (2013), put in while Lost was being ripped: 'THE_WORLDS_END_G55' with four extras of 21-27 minutes
was taken for a series called 'The Worlds End G55', and Lost was ended."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from discrip import lookup, pipeline
from discrip.naming import clean_label, without_code
from discrip.robot import parse_info
from discrip.series import Session, SessionStore
from tests.helpers import make_config
from tests.test_green_ideas5 import Tmdb, use

FIXTURE = Path(__file__).parent / "fixtures" / "makemkv-worlds-end.txt"
FILM = {"id": 107985, "title": "The World's End", "year": 2013, "min": 109}


class Films(Tmdb):
    """TMDB finds a film also when the search leaves its apostrophe out."""

    def __call__(self, url, *a, **kw):
        return super().__call__(url.replace("worlds", "world%27s").replace("Worlds", "World%27s"), *a, **kw)


class CodeInTheName(unittest.TestCase):
    def test_universals_code_is_no_part_of_the_name(self):
        self.assertEqual(clean_label("THE_WORLDS_END_G55"), "The Worlds End")
        self.assertEqual(clean_label("THE_WORLDS_END_G51_D1"), "The Worlds End")
        self.assertEqual(clean_label("G51"), "G51")

    def test_a_last_word_that_may_be_a_code(self):
        self.assertEqual(without_code("The Worlds End X7"), "The Worlds End")
        for name in ("Apollo 13", "U571", "Blade Runner 2049", "The Matrix", ""):
            self.assertEqual(without_code(name), "", name)

    def test_an_unknown_code_only_with_the_right_length(self):
        cfg = make_config(Path(tempfile.mkdtemp()), tmdb={"api_key": "a" * 32})
        found = lookup.find_movie(cfg, "The Worlds End X7", 6547, Films(films=[FILM]))
        self.assertEqual((found.name, found.year), ("The World's End", 2013))
        for minutes in (130, None):
            self.assertIsNone(lookup.find_movie(cfg, "The Worlds End X7", 6547, Films(films=[{**FILM, "min": minutes}])))


class DuringLost(unittest.TestCase):
    def setUp(self):
        self.cfg = make_config(Path(tempfile.mkdtemp()), tmdb={"api_key": "a" * 32})
        info = parse_info(FIXTURE.read_text(encoding="utf-8").splitlines())
        self.sc = SimpleNamespace(info=info, db=None, label="THE_WORLDS_END_G55", lost=False)
        self.lost = Session("Lost", 2, next_episode=5, discs={"A": {"label": "LOST_SEASON2_DISC1"}},
                            episode_runtimes=[43] * 24)

    def kind(self, session):
        guess, _, _ = pipeline._what_kind(self.cfg, self.sc, session, "auto")
        return guess.mode, guess.confirm

    def test_it_is_the_film(self):
        use(self, Films(films=[FILM]))
        self.assertEqual(self.kind(self.lost), ("movie", False))

    def test_a_film_nobody_knows_is_asked_about(self):
        use(self, Films())
        self.assertEqual(self.kind(self.lost), ("movie", True))

    def test_the_series_own_disc_is_not_asked_about(self):
        use(self, Films())
        self.sc.label = self.sc.info.attrs[32] = "LOST_SEASON2_DISC2"
        self.assertEqual(self.kind(self.lost), ("series", False))

    def test_a_cancelled_disc_leaves_the_series_on(self):
        store = SessionStore(self.cfg.state_dir)
        store.save(self.lost)
        store.start("The Worlds End", 1)
        store.back_to(self.lost)
        self.assertEqual((store.active().show, store.active().next_episode), ("Lost", 5))
        self.assertIsNone(store.load(Session("The Worlds End", 1).file_name))
        store.back_to(self.lost)                                         # its own disc cancelled: nothing changes
        self.assertEqual(store.active().show, "Lost")

    def test_a_season_begun_before_goes_on_where_it_was(self):
        use(self, Films(shows=[{"id": 4607, "name": "Lost", "seasons": [[43] * 24] * 2}]))
        store, asked = SessionStore(self.cfg.state_dir), []
        store.save(self.lost)
        self.sc.label = "LOST_SEASON2_DISC2"
        ui = SimpleNamespace(ask_series=lambda *a: asked.append(a) or a[:3])
        session, _ = pipeline._series_session(self.cfg, ui, self.sc, store, None)
        self.assertEqual(asked[0][:3], ("Lost", 2, 5))
        self.assertEqual((session.next_episode, len(session.discs)), (5, 1))


if __name__ == "__main__":
    unittest.main()
