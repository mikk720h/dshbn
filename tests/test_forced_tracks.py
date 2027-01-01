"""Forced subtitles that MakeMKV writes as tracks of their own (Lost season 6), and the track rules for files you
added yourself. The numbers are the real ones."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import addfiles, tracknames, tracks, verify
from discrip.addfiles import FileEntry
from discrip.config import LanguagesConfig
from discrip.robot import AP_STREAM_FLAGS, FLAG_FORCED_SUBTITLES
from tests.helpers import make_config, make_title


def langs(audio="best", subs="best", forced=False, commentary=False):
    return LanguagesConfig(duplicate_audio=audio, duplicate_subtitles=subs, keep_forced_subtitles=forced,
                           keep_commentary=commentary)


def title(codes="eng eng dan", audio=("eng",)):
    """A scan with a forced stream after every full one, as Lost's discs have."""
    t = make_title(1, 2580, audio=audio, subs=[c for code in codes.split() for c in (code, code)])
    for s in [s for s in t.streams if s.type == "subtitle"][1::2]:
        s.attrs[AP_STREAM_FLAGS] = str(FLAG_FORCED_SUBTITLES)
    return t


def ripped(subs, audio=("eng",), ids=True):
    """mkvmerge -J of a rip. subs: "eng eng dan dan*", * = the forced part of the one before."""
    out = [{"type": "video", "codec": "AVC"}] + [{"type": "audio", "properties": {"language": a}} for a in audio]
    source = 0x1200
    for code in subs.split():
        source += 0 if code.endswith("*") else 2
        p = {"language": code.strip("*"), "forced_track": False}
        if ids:
            p["tag_source_id"] = f"{source:06X}"
        out.append({"type": "subtitles", "codec": "HDMV PGS", "properties": p})
    return verify.parse_mkvmerge({"tracks": out})


def chosen(t, file, rules):
    choice = tracks.TrackChooser(rules, None).choose(t)
    return tracks.check_against_file(tracks.fit_forced(choice, t, rules, file), file)


class ForcedTracksOfTheirOwn(unittest.TestCase):
    def test_lost_season_6(self):
        for scan, file in (("eng eng dan", "eng eng dan dan*"),
                           ("eng eng dan eng dan", "eng eng dan dan* eng dan dan*"),
                           ("eng eng dan eng dan", "eng eng dan dan* eng eng* dan dan*")):
            for ids in (True, False):
                with self.subTest(file=file, ids=ids):
                    self.assertEqual(chosen(title(scan), ripped(file, ids=ids), langs()).subtitles, [1, 3])

    def test_season_5_without_them_is_as_before(self):
        c = chosen(title(), ripped("eng eng dan"), langs())
        self.assertEqual((c.subtitles, c.forced_extra), ([1, 3], {}))

    def test_nothing_to_choose_but_a_forced_one_to_drop(self):
        c = chosen(title("eng dan"), ripped("eng dan dan*"), langs())        # The New Man in Charge
        self.assertEqual((c.audio, c.subtitles), (None, [1, 2]))

    def test_the_numbers_after_it_move_up(self):
        t = title("eng eng dan")
        file = ripped("eng eng* eng dan")
        self.assertEqual(chosen(t, file, langs()).subtitles, [1, 4])

    def test_kept_with_its_full_track_when_forced_ones_are_kept(self):
        self.assertEqual(chosen(title(), ripped("eng eng dan dan*"), langs(forced=True)).subtitles, [1, 3, 4])
        self.assertEqual(chosen(title(), ripped("eng eng eng* dan"), langs(forced=True)).subtitles, [1, 4])
        self.assertIsNone(chosen(title("eng dan"), ripped("eng dan dan*"), langs(forced=True)))

    def test_when_it_cannot_be_told_all_are_kept(self):
        c = chosen(title(), ripped("eng eng* eng dan", ids=False), langs())
        self.assertIsNone(c and c.subtitles)

    def test_counted_lines_and_the_shows_memory(self):
        rules = langs(subs="most", forced=True)
        t, file = title(), ripped("eng eng* eng dan")
        c = tracks.apply_line_counts(chosen(t, file, rules), {1: 400, 2: 20, 3: 500, 4: 450})
        self.assertEqual(c.subtitles, [3, 4])
        self.assertEqual(tracks.remembered(c)["subtitles"], [2, 3])           # the scan's numbers
        again = tracks.TrackChooser(rules, None, {c.signature: tracks.remembered(c)}).choose(t)
        self.assertEqual(again.subtitles, [2, 3])
        self.assertNotEqual(tracks.file_layout(c, t, rules), tracks.file_layout(again, t, rules))


def info(*rows):
    return {"tracks": [{"type": typ, "codec": codec, "properties": {"language": lang, "track_name": name, **more}}
                       for typ, codec, lang, name, more in rows]}


PGS, SRT = "HDMV PGS", "SubRip/SRT"
E15 = info(("video", "AVC", "und", "", {}),
           ("audio", "DTS-HD Master Audio", "eng", "DTS-HD Master Audio / 5.1", {"audio_channels": 6}),
           ("audio", "AC-3", "eng", "Commentary by Damon Lindelof and Carlton Cuse", {"audio_channels": 2}),
           ("subtitles", SRT, "eng", "English", {}), ("subtitles", SRT, "eng", "English SDH", {}),
           ("subtitles", PGS, "eng", "", {}), ("subtitles", PGS, "eng", "SDH", {}),
           ("subtitles", PGS, "eng", "Commentary", {}), ("subtitles", PGS, "fin", "", {}),
           ("subtitles", PGS, "dan", "", {}), ("subtitles", PGS, "dan", "Commentary", {}))


class AddedFiles(unittest.TestCase):
    def test_lost_s06e15(self):
        c = tracks.choose_in_file(E15, langs())
        self.assertEqual((c.audio, c.subtitles), ([1], [3, 7]))
        self.assertEqual(tracks.choose_in_file(E15, langs(), text_subtitles=True).subtitles, [1, 7])      # MP4

    def test_all_keeps_all_but_what_the_settings_drop(self):
        self.assertIsNone(tracks.choose_in_file(E15, langs("all", "all", True, True)))
        c = tracks.choose_in_file(E15, langs("all", "all"))
        self.assertEqual((c.audio, c.subtitles), ([1], [1, 2, 3, 4, 7]))

    def test_the_only_one_of_a_language_stays(self):
        only = info(("audio", "AC-3", "eng", "Commentary", {}), ("subtitles", PGS, "dan", "", {"forced_track": True}),
                    ("subtitles", PGS, "eng", "SDH", {}))
        self.assertIsNone(tracks.choose_in_file(only, langs()))

    def test_best_audio(self):
        rows = info(("audio", "AC-3", "eng", "", {"audio_channels": 6}), ("audio", "E-AC-3", "eng", "", {"audio_channels": 6}),
                    ("audio", "AC-3", "dan", "", {"audio_channels": 2}))
        self.assertEqual(tracks.choose_in_file(rows, langs()).audio, [2, 3])
        self.assertEqual(tracks.choose_in_file(rows, langs("first")).audio, [1, 3])

    def test_the_job_gets_them(self):
        tool = SimpleNamespace(cmd=lambda *a: list(a))
        with tempfile.TemporaryDirectory() as d, \
                mock.patch("discrip.addfiles.proc.capture", return_value=SimpleNamespace(stdout=json.dumps(E15))):
            cfg = make_config(Path(d), languages={"duplicate_audio": "best", "duplicate_subtitles": "best",
                                                  "keep_commentary": False})
            entry = FileEntry(Path("x.mkv"), "episode", "Lost - S06E15 - Across the Sea")
            job = addfiles.make_job(cfg, entry, ids=lambda *a: (), mkvmerge=tool)
            self.assertEqual((job.audio_tracks, job.subtitle_tracks), ([1], [3, 7]))
            self.assertIsNone(addfiles.make_job(cfg, entry, ids=lambda *a: ()).audio_tracks)

    def test_technical_names_are_not_kept(self):
        new = "English DTS-HD MA 5.1"
        self.assertFalse(tracknames.disc_name_worth_keeping("DTS-HD Master Audio / 5.1 / 48 kHz / 3567 kbps / 24-bit", new))
        self.assertTrue(tracknames.disc_name_worth_keeping("Commentary by Damon Lindelof / 48 kHz", new))


if __name__ == "__main__":
    unittest.main()
