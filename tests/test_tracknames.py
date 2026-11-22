import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip import tracknames
from tests.helpers import stub_tool

MKVMERGE = stub_tool("mkvmerge", "fake_mkvmerge.py")


def made_file(d, suffix=".mkv", audio=None):
    f = Path(d) / f"Show - S01E08{suffix}"
    f.write_bytes(b"\x1a\x45\xdf\xa3")
    audio = audio if audio is not None else [
        {"type": "audio", "lang": "eng", "codec": "AAC", "channels": 2, "name": "Surround 5.1"},
        {"type": "audio", "lang": "jpn", "codec": "AAC", "channels": 2, "name": "Surround 5.1"}]
    Path(str(f) + ".tracks.json").write_text(json.dumps({"duration": 1400, "tracks": [
        {"type": "video", "lang": "und"}, *audio, {"type": "subtitles", "lang": "eng", "codec": "PGS"}]}))
    return f


def names_in(f):
    return [t.get("name") for t in json.loads(Path(str(f) + ".tracks.json").read_text())["tracks"]
            if t["type"] == "audio"]


class NameTests(unittest.TestCase):
    def test_names(self):
        self.assertEqual(tracknames.audio_name("eng", "AAC", 2), "English AAC 2.0")
        self.assertEqual(tracknames.audio_name("jpn", "TrueHD Atmos", 8), "Japanese TrueHD 7.1")
        self.assertEqual(tracknames.audio_name("dan", "E-AC-3", 6), "Danish Dolby Digital Plus 5.1")
        self.assertEqual(tracknames.audio_name("eng", "AC-3", 6), "English Dolby Digital 5.1")
        self.assertEqual(tracknames.audio_name("und", "DTS-HD Master Audio", 6), "DTS-HD MA 5.1")
        self.assertEqual(tracknames.audio_name("", "", None), "Audio")

    def test_tool_next_to_mkvmerge(self):
        from discrip.tools import Tool
        t = tracknames.mkvtoolnix_tool(Tool("mkvmerge", ("C:/Program Files/MKVToolNix/mkvmerge.exe",)), "mkvpropedit")
        self.assertTrue(t.argv[-1].replace("\\", "/").endswith("MKVToolNix/mkvpropedit.exe"))

    def test_sets_the_real_names(self):
        with tempfile.TemporaryDirectory() as d:
            f = made_file(d)
            self.assertEqual(tracknames.name_audio_tracks(MKVMERGE, f), ["English AAC 2.0", "Japanese AAC 2.0"])
            self.assertEqual(names_in(f), ["English AAC 2.0", "Japanese AAC 2.0"])

    def test_original_and_dub_and_disc_names(self):
        with tempfile.TemporaryDirectory() as d:
            f = made_file(d, audio=[
                {"type": "audio", "lang": "eng", "codec": "AAC", "channels": 6, "name": "Surround 5.1"},
                {"type": "audio", "lang": "jpn", "codec": "AAC", "channels": 6, "name": "Japanese"},
                {"type": "audio", "lang": "eng", "codec": "AAC", "channels": 2, "name": "Commentary with the director"}])
            tracknames.name_audio_tracks(MKVMERGE, f, "jpn")
            self.assertEqual(names_in(f), ["English AAC 5.1 (dub)", "Japanese AAC 5.1 (original)",
                                           "English AAC 2.0 (dub) — Commentary with the director"])
            tracknames.name_audio_tracks(MKVMERGE, f, "jpn")             # again: nothing doubled
            self.assertEqual(names_in(f)[2], "English AAC 2.0 (dub) — Commentary with the director")
            one = made_file(d, audio=[{"type": "audio", "lang": "eng", "codec": "AAC", "channels": 6}])
            tracknames.name_audio_tracks(MKVMERGE, one, "jpn")
            self.assertEqual(names_in(one), ["English AAC 5.1"])          # one language: no original/dub

    def test_nothing_to_do(self):
        with tempfile.TemporaryDirectory() as d:
            f = made_file(d, audio=[{"type": "audio", "lang": "eng", "codec": "AAC", "channels": 2,
                                     "name": "English AAC 2.0"}])
            with mock.patch.object(tracknames.proc, "capture", wraps=tracknames.proc.capture) as cap:
                self.assertEqual(tracknames.name_audio_tracks(MKVMERGE, f), ["English AAC 2.0"])
            self.assertEqual(cap.call_count, 1)                        # read only, no mkvpropedit
            self.assertIsNone(tracknames.name_audio_tracks(MKVMERGE, made_file(d, ".mp4")))   # MKV only
            self.assertIsNone(tracknames.name_audio_tracks(None, f))                         # no MKVToolNix
            self.assertEqual(tracknames.name_audio_tracks(MKVMERGE, made_file(d, audio=[])), [])
