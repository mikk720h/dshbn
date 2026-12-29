"""What is in Jellyfin twice is told in DiscRip's notes."""

import tempfile
import unittest
from pathlib import Path

from discrip import duplicates, jellyfin, notes


def film(*files):
    """The film Jellyfin's items make: (path, seconds)."""
    return jellyfin._films([{"Name": "Alien", "ProductionYear": 1979, "ProviderIds": {"Tmdb": "348"},
                             "MediaSources": [{"Path": p, "RunTimeTicks": s * 10 ** 7}]} for p, s in files])


def show(*paths):
    return jellyfin._shows([{"Id": "1", "Name": "Lost", "ProductionYear": 2004, "ProviderIds": {"Tmdb": "4607"}},
                            {"Id": "2", "Name": "Lost", "ProductionYear": 2004, "ProviderIds": {"Tmdb": "4607"}}],
                           [{"SeriesId": "2" if "/old/" in p else "1", "Path": p} for p in paths])


class FindTests(unittest.TestCase):
    def test_edition(self):
        for name, want in (("Alien (1979) [imdbid-tt0078748] [tmdbid-348]", ""), ("Alien (1979) - DVD", ""), ("Alien", ""),
                           ("alien 1080p BluRay x264", ""), ("Alien (1979) [tmdbid-348] - 1. Standard Cut", ""),
                           ("Alien (1979) [tmdbid-348] - 2. Director's Cut", "director s cut"), ("Alien Final Cut", "final cut"),
                           ("Alien (1979) - part2", "part2")):
            self.assertEqual(duplicates.edition(f"/m/x/{name}.mkv", ["Alien"]), want, name)

    def test_dvd_and_bluray(self):
        # the DVD runs at PAL speed: 4% shorter
        f = film(("/m/Alien (1979)/Alien (1979).mkv", 7000), ("/m/Alien/Alien (1979) - DVD.mp4", 6720))
        self.assertEqual(f[0]["twice"], {"drop": ["/m/Alien/Alien (1979) - DVD.mp4"], "same": []})
        text = duplicates.note_texts({"films": f})
        self.assertEqual(text, ["You have Alien (1979) in Jellyfin both from Blu-ray and from DVD. The DVD version can be "
                                "deleted (this MP4):\n/m/Alien/Alien (1979) - DVD.mp4"])
        self.assertEqual(duplicates.note_texts({"films": f}, [["Alien", 1979, 348]]), [])       # there is a note already

    def test_not_twice(self):
        for files in ((("/m/a/Alien (1979).mkv", 7000),),
                      (("/m/a/Alien (1979).mkv", 7000), ("/m/a/Alien (1979).mkv", 7000)),       # one file in two libraries
                      (("/m/a/Alien (1979) - 1. Standard Cut.mkv", 7000), ("/m/a/Alien (1979) - 2. Director's Cut.mkv", 7100)),
                      (("/m/a/Alien (1979) - part1.mkv", 5000), ("/m/a/Alien (1979) - part2.mkv", 5000)),
                      (("/m/a/Alien (1979).mkv", 7000), ("/m/a/Alien (1979).mp4", 8000))):      # another length: another cut
            self.assertNotIn("twice", film(*files)[0], files)

    def test_same_quality(self):
        f = film(("/m/a/Alien (1979).mkv", 7000), ("/m/b/Alien (1979).mkv", 7000))
        self.assertEqual(f[0]["twice"]["same"], [["/m/a/Alien (1979).mkv", "/m/b/Alien (1979).mkv"]])
        self.assertIn("One of these is enough:\n/m/a/", duplicates.note_texts({"films": f})[0])

    def test_episodes(self):
        s = show("/tv/Lost/S1.E1 ∙ Pilot.mkv", "/old/Lost/S1.E1 ∙ Pilot.mp4", "/tv/Lost/S1.E2 ∙ B.mkv",
                 "/old/Lost/S1.E2 ∙ B.mp4", "/old/Lost/Lost S01E03-E04.mp4", "/tv/Lost/S1.E3 ∙ C.mkv")
        text = duplicates.note_texts({"shows": s})
        self.assertEqual(len(text), 1)
        self.assertIn("Lost (2004) S01 E01-E02 in Jellyfin both", text[0])
        self.assertNotIn("E03", text[0])                     # its file holds E04 too, which is nowhere else

    def test_episodes_in_the_same_quality(self):
        s = show("/tv/Lost/S1.E1 ∙ Pilot.mp4", "/old/Lost/S1.E1 ∙ Pilot.mp4", "/tv/Lost/S1.E2 - part1.mkv",
                 "/tv/Lost/S1.E2 - part2.mkv")
        self.assertEqual(s[0]["twice"]["same"], [["/old/Lost/S1.E1 ∙ Pilot.mp4", "/tv/Lost/S1.E1 ∙ Pilot.mp4"]])


class NoNumberTests(unittest.TestCase):
    def test_shorts_jellyfin_gives_the_same_number(self):
        def rows(*paths):
            return jellyfin._shows([{"Id": "1", "Name": "RWBY", "ProductionYear": 2012}],
                                   [{"SeriesId": "1", "Path": p, "ParentIndexNumber": 5, "IndexNumber": 5} for p in paths])
        self.assertNotIn("twice", rows("/tv/RWBY/Blake V5 Character Short.mp4", "/tv/RWBY/Weiss V5 Character Short.mp4",
                                       "/tv/RWBY/Yang V5 Character Short.mkv")[0])
        self.assertEqual(rows("/tv/RWBY/Yang V5.mp4", "/tv/RWBY/a/Yang V5.mkv")[0]["twice"]["drop"], ["/tv/RWBY/Yang V5.mp4"])
        self.assertEqual(len(rows("/tv/RWBY/Yang V5.mp4", "/tv/RWBY/a/Yang V5.mp4")[0]["twice"]["same"]), 1)


class NotesTests(unittest.TestCase):
    def test_come_and_go(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            twice = {"films": film(("/m/a/Alien (1979).mkv", 7000), ("/m/a/Alien (1979).mp4", 7000))}
            once = {"films": film(("/m/a/Alien (1979).mkv", 7000))}
            notes.add(home, "Something else")
            for _ in range(2):
                duplicates.update_notes(home, twice)
            self.assertEqual(len(notes.load(home)), 2)
            duplicates.update_notes(home, once)              # you deleted it
            self.assertEqual([n["text"] for n in notes.load(home)], ["Something else"])
            duplicates.update_notes(home, twice)             # and there it is again
            notes.remove(home, notes.load(home)[1]["text"])  # ticked
            duplicates.update_notes(home, twice)
            self.assertEqual(len(notes.load(home)), 1)


if __name__ == "__main__":
    unittest.main()
