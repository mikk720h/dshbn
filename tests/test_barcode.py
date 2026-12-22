"""The barcode on the case finds the release's film or show in TheDiscDB (Wrong film / Wrong show)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip import pipeline, thediscdb
from tests.helpers import make_config

ALIEN = {"data": {"mediaItems": {"nodes": [{"title": "Alien", "year": 1979, "type": "Movie", "releases": [
    {"slug": "2013-blu-ray", "title": "Blu-ray", "year": 2013, "upc": "024543711193",
     "discs": [{"index": 1, "name": "Disc 1"}]}]}]}}}
NONE = {"data": {"mediaItems": {"nodes": []}}}


class BarcodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.asked = []

    def client(self, answers):
        def fetch(url, body, headers, timeout):
            u = json.loads(body)["variables"]["u"]
            self.asked.append(u)
            return json.dumps(answers.get(u, NONE)).encode()
        return thediscdb.TheDiscDB(Path(self.tmp.name), fetch=fetch)

    def test_digits(self):
        self.assertEqual(thediscdb.barcode_digits("0 24543 71119-3"), "024543711193")
        self.assertEqual(thediscdb.barcode_digits("5708758690924"), "5708758690924")
        self.assertEqual(thediscdb.barcode_digits("Alien 1979"), "")
        self.assertEqual(thediscdb.barcode_digits("1979"), "")

    def test_ean13_finds_the_upc(self):
        c = self.client({"024543711193": ALIEN})
        hit = c.lookup_barcode("0024543711193")
        self.assertEqual((hit.title, hit.year, hit.type, hit.release, hit.discs),
                         ("Alien", 1979, "movie", "2013 Blu-ray", 1))
        self.assertEqual(self.asked, ["0024543711193", "024543711193"])

    def test_answers_are_kept(self):
        c = self.client({"024543711193": ALIEN})
        c.lookup_barcode("024543711193")
        c.lookup_barcode("024543711193")
        self.assertEqual(self.asked, ["024543711193"])
        self.assertIsNone(c.lookup_barcode("5708758690924"))
        n = len(self.asked)
        self.assertIsNone(c.lookup_barcode("5708758690924"))      # unknown is kept for a week
        self.assertEqual(len(self.asked), n)

    def test_wrong_film_list(self):
        cfg = make_config(Path(self.tmp.name))
        c = self.client({"024543711193": ALIEN})
        tmdb = [{"id": 348, "name": "Alien", "year": 1979, "original": "", "poster_path": "/a.jpg", "overview": ""},
                {"id": 9, "name": "Alien", "year": 2027, "original": "", "poster_path": "", "overview": ""}]
        with mock.patch.object(pipeline.series, "tmdb_candidates", return_value=tmdb):
            found = pipeline.barcode_candidates(cfg, "024543711193", "movie", client=c)
            shows = pipeline.barcode_candidates(cfg, "024543711193", "tv", client=c)
        self.assertEqual([(f["id"], f["year"]) for f in found], [(348, 1979)])
        self.assertIn("barcode 024543711193", found[0]["overview"])
        self.assertEqual(shows[0]["mark"], "film")                 # a film's barcode in the show list
        self.assertIsNone(shows[0]["id"])

    def test_unknown_or_offline(self):
        cfg = make_config(Path(self.tmp.name))
        self.assertEqual(pipeline.barcode_candidates(cfg, "5708758690924", "movie", client=self.client({})), [])

        def down(*_a):
            raise OSError("no network")
        offline = thediscdb.TheDiscDB(Path(self.tmp.name) / "x", fetch=down)
        self.assertEqual(pipeline.barcode_candidates(cfg, "5708758690924", "movie", client=offline), [])


if __name__ == "__main__":
    unittest.main()
