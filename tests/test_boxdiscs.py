"""TheDiscDB's chapters and releases, and the wrong disc from a box."""

import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace as NS

from discrip.pipeline import wrong_box_disc
from discrip.series import Session
from discrip.thediscdb import DbDisc, DbTitle, TheDiscDB, parse_repo_disc
from discrip.titlepick import match_db_titles

HASH = "AB" * 16


def repo_disc(*langs):
    return {"ContentHash": HASH, "Titles": [
        {"Index": 0, "SourceFile": "00800.mpls", "Duration": "1:40:00", "Size": 5,
         "Item": {"Title": "Film", "Type": "MainMovie", "Chapters": [{"Index": 1, "Title": "A"}, {"Index": 2, "Title": "B"}]},
         "Tracks": [{"Type": "Video"}] + [{"Type": "Audio", "LanguageCode": c} for c in langs]}]}


class ReleaseTests(unittest.TestCase):
    def lookup(self, audio, files, locales=("en-us", "de-de")):
        def fetch(url, data, headers, timeout):
            if data:
                disc = [{"index": 1, "contentHash": HASH, "name": "Disc", "format": "Blu-ray"}]
                rels = [{"slug": s, "title": s.upper(), "locale": loc, "discs": disc}
                        for s, loc in zip(("us", "de"), locales)]
                return json.dumps({"data": {"mediaItems": {"nodes": [
                    {"title": "Film", "year": 2000, "type": "Movie", "releases": rels}]}}}).encode()
            slug = urllib.parse.unquote(url).split("/")[-2]
            if slug not in files:
                raise OSError("404")
            return json.dumps(files[slug]).encode()
        with tempfile.TemporaryDirectory() as tmp:
            return TheDiscDB(Path(tmp), fetch=fetch).lookup(HASH, "", audio)

    def test_release_with_the_discs_languages(self):
        files = {"us": repo_disc("eng", "spa"), "de": repo_disc("eng", "ger")}
        self.assertEqual(self.lookup({"eng", "deu"}, files).release_slug, "de")
        self.assertEqual(self.lookup({"eng", "spa"}, files).release_slug, "us")
        self.assertEqual(self.lookup((), files).release_slug, "us")             # not known: the first

    def test_country_decides_when_the_sound_is_the_same(self):
        same = {"us": repo_disc("eng", "ger"), "de": repo_disc("eng", "ger")}
        self.assertEqual(self.lookup({"eng", "ger"}, same).release_slug, "de")
        self.assertEqual(self.lookup({"eng"}, same).release_slug, "us")

    def test_chapters_are_counted(self):
        self.assertEqual(parse_repo_disc(repo_disc("eng"))[0].chapters, 2)


class ChapterMatchTests(unittest.TestCase):
    def match(self, *titles, chapters=24):
        db = DbDisc(HASH, "Film", 2000, titles=[DbTitle(0, "00800.mpls", 6000, 0, "Film", "MainMovie", chapters=chapters)])
        info = NS(titles=[NS(id=i, source_file=s, duration=d, chapters=c) for i, (s, d, c) in enumerate(titles)])
        return set(match_db_titles(info, db))

    def test_chapters_find_the_title(self):
        self.assertEqual(self.match(("00100.mpls", 6000, 3), ("00101.mpls", 6000, 24)), {1})
        self.assertEqual(self.match(("00100.mpls", 6000, 24), ("00101.mpls", 6000, 24)), set())    # can't tell
        self.assertEqual(self.match(("00800.mpls", 6000, 3), ("00101.mpls", 6000, 24)), {0})       # the name wins
        self.assertEqual(self.match(("00101.mpls", 6000, 24), chapters=0), set())


class WrongDiscTests(unittest.TestCase):
    def session(self, *labels, **kw):
        s = Session("Matador", 1)
        for i, label in enumerate(labels):
            s.record_disc(f"k{i}", label, [], kw.get("first", 0) and kw["first"] + i)
        return s

    def test_skipped_and_repeated_discs(self):
        two = self.session("MATADOR_D1", "MATADOR_D2")
        disc = lambda n: NS(label=f"MATADOR_D{n}", db=None)  # noqa: E731
        self.assertEqual(wrong_box_disc(disc(3), two), "")
        self.assertIn("disc 3 hasn't", wrong_box_disc(disc(4), two))
        self.assertIn("discs 3 to 4 haven't", wrong_box_disc(disc(5), two))
        self.assertIn("another disc 2", wrong_box_disc(disc(2), two))
        self.assertEqual(wrong_box_disc(disc(1), self.session("MATADOR_D2")), "")   # one left out before
        self.assertEqual(wrong_box_disc(disc(4), self.session()), "")               # the first one you rip
        self.assertEqual(wrong_box_disc(NS(label="MATADOR", db=None), two), "")

    def test_thediscdbs_numbers_come_first(self):
        s = self.session("X", "Y", first=4)                                         # discs 4 and 5 of the box
        db = lambda n: NS(label="SEASON_D1", db=NS(disc_index=n, disc_count=8))  # noqa: E731
        self.assertEqual(wrong_box_disc(db(6), s), "")
        self.assertIn("disc 6 hasn't", wrong_box_disc(db(7), s))


if __name__ == "__main__":
    unittest.main()
