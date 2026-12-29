"""A bonus feature longer than the film, in a language you don't keep (Ernest & Celestine, the American Blu-ray)."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from discrip import filmlength, imdb, lookup, pipeline, shorts
from discrip.config import LanguagesConfig
from discrip.pipeline import missing_audio_languages
from discrip.robot import AP_AUDIO_CHANNELS, parse_info
from discrip.series import Session
from discrip.titlepick import other_films, pick_titles, score_titles
from tests.helpers import make_config, make_disc, make_title
from tests.test_green_ideas5 import Tmdb, use

LANGS = LanguagesConfig(audio=["dan", "eng"], subtitles=["dan", "eng"])
FIXTURE = Path(__file__).parent / "fixtures" / "makemkv-ernest-celestine.txt"


def never_asked(cands, why):
    raise AssertionError(f"asked: {why}")


def sound(title, channels):
    for s in title.streams:
        if s.type == "audio":
            s.attrs[AP_AUDIO_CHANNELS] = str(channels)
    return title


class ErnestAndCelestine(unittest.TestCase):
    def setUp(self):
        self.info = parse_info(FIXTURE.read_text(encoding="utf-8").splitlines())
        self.cfg = make_config(Path(tempfile.mkdtemp()), languages={"audio": ["dan", "eng"], "subtitles": ["dan", "eng"]})

    def test_the_film_is_picked_and_nothing_is_asked(self):
        pick = pick_titles(self.info, langs=LANGS, min_length=3600, ask=never_asked)
        self.assertEqual([t.id for t in pick.titles], [5])       # 1:19:21, English 5.1; not the 1:24:24 French extra
        self.assertEqual(pick.source, "score")
        self.assertEqual(other_films(pick.titles[0], pick.candidates), [])

    def test_no_question_about_missing_audio(self):
        self.assertEqual(missing_audio_languages(self.cfg, SimpleNamespace(info=self.info)), [])

    def test_the_making_of_is_not_a_studio_short(self):
        film, making_of = self.info.titles[5], self.info.titles[0]
        loose = shorts.Short(1, "The Fall of the House Of Usher", 2012, 15, 0, one_studio=True)
        self.assertEqual(shorts._by_length([making_of], [loose], set(), film), [])
        exact = shorts.Short(1, "The Fall of the House Of Usher", 2012, 15, 0)
        self.assertEqual(len(shorts._by_length([making_of], [exact], set(), film)), 1)


class AndInTheName(unittest.TestCase):
    """The disc says ERNEST_AND_CELESTINE, the film is called Ernest & Celestine."""

    def test_other_and(self):
        self.assertEqual(imdb.other_and("Ernest and Celestine"), ["Ernest & Celestine"])
        self.assertEqual(imdb.other_and("Ernest & Celestine"), ["Ernest and Celestine"])
        self.assertEqual(imdb.other_and("Sandy Land"), [])

    def test_the_film_is_found(self):
        film = {"id": 1, "title": "Ernest & Celestine", "original_title": "Ernest et Célestine",
                "release_date": "2012-12-12", "runtime": 80, "popularity": 9}

        def fetch(url, data, headers, timeout):
            if "/search/" in url:
                return json.dumps({"results": [film]}).encode()
            return json.dumps(film).encode()
        cfg = make_config(Path(tempfile.mkdtemp()), tmdb={"api_key": "a" * 32})
        found = lookup.find_movie(cfg, "Ernest and Celestine", 79 * 60 + 21, fetch)
        self.assertEqual((found.name, found.year), ("Ernest & Celestine", 2012))


class DuringASeries(unittest.TestCase):
    """The film put in while Lost is being ripped: its extras and its two angles were counted as episodes."""

    def setUp(self):
        self.cfg = make_config(Path(tempfile.mkdtemp()), tmdb={"api_key": "a" * 32})
        info = parse_info(FIXTURE.read_text(encoding="utf-8").splitlines())
        self.sc = SimpleNamespace(info=info, db=None, label="ERNEST_AND_CELESTINE", lost=False)
        self.lost = Session("Lost", 2, discs={"A": {"label": "LOST_SEASON2_DISC1"}}, episode_runtimes=[43] * 24)

    def kind(self, session, sc=None):
        guess, _, _ = pipeline._what_kind(self.cfg, sc or self.sc, session, "auto")
        return guess.mode, guess.confirm

    def test_the_film_is_known_and_nothing_is_asked(self):
        use(self, Tmdb(films=[{"id": 1, "title": "Ernest & Celestine", "year": 2012, "min": 80}]))
        self.assertEqual(self.kind(self.lost), ("movie", False))
        self.assertEqual(pipeline._something_else(self.cfg, self.sc, self.lost), "the film 'ERNEST_AND_CELESTINE'")

    def test_unknown_or_another_length_is_still_asked(self):
        use(self, Tmdb(films=[{"id": 1, "title": "Ernest & Celestine", "year": 2012, "min": 130}]))
        self.assertEqual(self.kind(self.lost), ("series", True))

    def test_the_series_own_disc_stays_the_series(self):
        use(self, Tmdb(films=[{"id": 1, "title": "Lost", "year": 2012, "min": 80}]))
        for label in ("LOST", "LOST_SEASON2_DISC2"):
            self.sc.label = self.sc.info.attrs[32] = label
            self.assertEqual(self.kind(self.lost)[0], "series")


class LongExtraRules(unittest.TestCase):
    def picked(self, *titles):
        cands = score_titles(make_disc(list(titles)), LANGS, 3600)
        return [c.title.id for c in cands if not c.skip]

    def film(self, **kw):
        return sound(make_title(1, 4800, segments=[1, 2, 3], **{"size": 20_000_000_000, **kw}), 6)

    def test_a_foreign_film_with_an_english_documentary_stays_the_film(self):
        foreign = sound(make_title(2, 6000, segments=[8], audio=("fra",), size=25_000_000_000), 6)
        doc = sound(make_title(1, 4900, segments=[1], audio=("eng",), size=6_000_000_000), 2)
        self.assertEqual(self.picked(foreign, doc), [2])

    def test_a_longer_title_with_your_language_stays_the_film(self):
        longer = sound(make_title(2, 5100, segments=[8], audio=("eng",), size=8_000_000_000), 2)
        self.assertEqual(self.picked(longer, self.film()), [2])

    def test_a_cut_of_the_same_film_is_not_an_extra(self):
        longer = sound(make_title(2, 5100, segments=[1, 2, 9], audio=("fra",), size=8_000_000_000), 2)
        self.assertEqual(self.picked(longer, self.film()), [2])

    def test_a_much_shorter_title_does_not_replace_the_film(self):
        longer = sound(make_title(2, 9000, segments=[8], audio=("fra",), size=8_000_000_000), 2)
        self.assertEqual(self.picked(longer, self.film()), [2])

    def test_the_films_length_can_still_bring_the_long_title_back(self):
        longer = sound(make_title(2, 5900, segments=[8], audio=("fra",), size=8_000_000_000), 2)
        info = make_disc([longer, self.film()])
        pick = pick_titles(info, langs=LANGS, min_length=3600, ask=never_asked)
        self.assertEqual([t.id for t in pick.titles], [1])
        real, filmlength.runtime = filmlength.runtime, lambda *a: (98 * 60, "TMDB")
        self.addCleanup(setattr, filmlength, "runtime", real)
        got = filmlength.check(None, SimpleNamespace(label="X", db=None), pick, "X", 2000)
        self.assertEqual((got.verdict, [t.id for t in pick.titles]), ("switched", [2]))


if __name__ == "__main__":
    unittest.main()
