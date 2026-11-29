import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip import handbrake
from discrip.config import LanguagesConfig
from discrip.handbrake import EncodeProgress, HandBrakeError, check_preset, language_args, load_preset
from discrip.verify import verify_file
from tests.helpers import FIXTURES, stub_tool

PRESET = FIXTURES / "handbrake" / "my-preset.json"
LANGS = LanguagesConfig()

RAW_TRACKS = {"duration": 8177, "tracks": [
    {"type": "video", "lang": "und", "codec": "AVC"},
    {"type": "audio", "lang": "eng", "codec": "DTS-HD MA"},
    {"type": "audio", "lang": "dan", "codec": "DD"},
    {"type": "audio", "lang": "und", "codec": "DD"},
    {"type": "subtitles", "lang": "eng", "codec": "PGS"},
    {"type": "subtitles", "lang": "dan", "codec": "PGS"},
]}


class PresetTests(unittest.TestCase):
    def test_load_from_folder(self):
        p = load_preset(PRESET, "My Preset")
        self.assertEqual(p["VideoEncoder"], "x265_10bit")

    def test_presets_json_from_handbrake_gui(self):
        """HandBrake's own presets.json: ordinary presets carry "ChildrenArray": [] and "Folder": false."""
        data = {"PresetList": [
            {"Folder": True, "PresetName": "General", "Type": 0, "ChildrenArray": [
                {"PresetName": "Fast 1080p30", "Type": 0, "Folder": False, "ChildrenArray": [], "VideoEncoder": "x264"}]},
            {"Folder": True, "PresetName": "Custom", "Type": 1, "ChildrenArray": [
                {"PresetName": "Movie Compression", "Type": 1, "Folder": False, "ChildrenArray": [],
                 "AudioTrackSelectionBehavior": "all", "AudioLanguageList": ["eng", "dan", "jpn"],
                 "SubtitleTrackSelectionBehavior": "all", "SubtitleLanguageList": ["eng", "dan"],
                 "SubtitleBurnBehavior": "none", "FileFormat": "av_mkv", "VideoEncoder": "x265"}]}],
            "VersionMajor": 66}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "presets.json"
            path.write_text(json.dumps(data))
            p = load_preset(path, "Movie Compression")
            self.assertEqual(p["VideoEncoder"], "x265")
            self.assertFalse(check_preset(p, LANGS).needs_override)  # jpn extra is fine

    def test_missing_preset_lists_names(self):
        with self.assertRaises(HandBrakeError) as cm:
            load_preset(PRESET, "Nope")
        self.assertIn("'My Preset'", str(cm.exception))
        with self.assertRaises(HandBrakeError):
            load_preset(Path("/no/such/preset.json"), "x")

    def test_good_preset_needs_no_override(self):
        c = check_preset(load_preset(PRESET, "My Preset"), LANGS)
        self.assertFalse(c.needs_override, c.problems)
        self.assertEqual(len(c.notes), 1)
        self.assertIn("no 'und'", c.notes[0])     # untagged audio would be dropped by this preset
        self.assertEqual(check_preset(load_preset(PRESET, "My Preset"), LanguagesConfig(keep_untagged=False)).notes, [])

    def test_bad_preset(self):
        c = check_preset(load_preset(PRESET, "Bad Preset"), LANGS)
        self.assertTrue(c.needs_override)
        text = " ".join(c.problems)
        self.assertIn("AudioTrackSelectionBehavior", text)
        self.assertIn("lacks dan", text)
        self.assertTrue(any("burn a subtitle" in n for n in c.notes))

    def test_any_language_is_fine(self):
        preset = {"AudioLanguageList": ["any"], "AudioTrackSelectionBehavior": "all",
                  "SubtitleLanguageList": [], "SubtitleTrackSelectionBehavior": "all"}
        self.assertFalse(check_preset(preset, LANGS).needs_override)

    def test_language_args(self):
        self.assertEqual(language_args(LanguagesConfig(keep_untagged=False)),
                         ["--audio-lang-list", "dan,eng", "--all-audio", "--subtitle-lang-list", "dan,eng", "--all-subtitles"])
        self.assertIn("dan,eng,und", language_args(LANGS))

    def test_auto_output_ext(self):
        data = {"PresetList": [{"PresetName": "DVD", "FileFormat": "av_mp4"}, {"PresetName": "Odd"}]}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "presets.json"
            path.write_text(json.dumps(data))
            self.assertEqual(handbrake.output_ext_for("auto", path, "DVD"), "mp4")
            self.assertEqual(handbrake.output_ext_for("auto", path, "Odd"), "mkv")       # no container set
            self.assertEqual(handbrake.output_ext_for("auto", path, "Gone"), "mkv")      # broken preset
            self.assertEqual(handbrake.output_ext_for("mkv", path, "DVD"), "mkv")        # fixed type wins
            notes = " ".join(check_preset({"PresetName": "DVD", "FileFormat": "av_mp4"}, LANGS, "auto").notes)
            self.assertNotIn("output_ext is", notes)                                    # no mismatch with auto
        self.assertEqual(handbrake.output_ext_for("auto", PRESET, "My Preset"), "mkv")

    def test_prepare(self):
        self.assertEqual(handbrake.prepare(PRESET, "My Preset", LANGS, "mkv", False), [])
        self.assertEqual(handbrake.prepare(PRESET, "My Preset", LANGS, "mkv", True), language_args(LANGS))
        self.assertEqual(handbrake.prepare(PRESET, "Bad Preset", LANGS, "mkv", False), language_args(LANGS))


class ProgressTests(unittest.TestCase):
    def test_lines(self):
        p = EncodeProgress()
        self.assertTrue(p.feed("Encoding: task 1 of 1, 0.51 %"))
        self.assertAlmostEqual(p.fraction, 0.0051)
        self.assertIsNone(p.eta)
        self.assertTrue(p.feed("Encoding: task 1 of 1, 45.20 % (87.34 fps, avg 90.12 fps, ETA 00h12m34s)"))
        self.assertAlmostEqual(p.fraction, 0.452)
        self.assertEqual(p.eta, 754)
        self.assertFalse(p.feed("Muxing: this may take awhile..."))

    def test_two_pass(self):
        p = EncodeProgress()
        p.feed("Encoding: task 2 of 2, 50.00 % (50.0 fps, avg 50.0 fps, ETA 00h10m00s)")
        self.assertAlmostEqual(p.fraction, 0.75)
        self.assertEqual(p.status, "pass 2/2, 50 fps")


class EncodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.src = self.dir / "raw" / "The_Matrix_t00.mkv"
        self.src.parent.mkdir()
        self.src.write_bytes(b"\x1a\x45\xdf\xa3" + b"\0" * 8192)
        Path(str(self.src) + ".tracks.json").write_text(json.dumps(RAW_TRACKS))
        self.hb = stub_tool("handbrake", "fake_handbrake.py")
        self.mkvmerge = stub_tool("mkvmerge", "fake_mkvmerge.py")
        self.dst = self.dir / "out" / "The Matrix (1999)" / "The Matrix (1999).mkv"

    def tearDown(self):
        self.tmp.cleanup()

    def audio_langs(self, path):
        from discrip.verify import probe_tracks
        return sorted(t.lang for t in probe_tracks(path, self.mkvmerge, None) if t.type == "audio")

    def test_encode_with_good_preset(self):
        progress = []
        out = handbrake.encode(self.hb, PRESET, "My Preset", self.src, self.dst,
                               on_progress=lambda f, s, eta: progress.append((f, eta)))
        self.assertEqual(out, self.dst)
        self.assertTrue(out.is_file() and out.stat().st_size > 0)
        self.assertFalse(list(out.parent.glob("*.incomplete.*.mkv")) + list(out.parent.glob("*.incomplete.mkv")))
        self.assertEqual(progress[-1][0], 1.0)
        self.assertEqual(self.audio_langs(out), ["dan", "eng"])  # preset keeps dan+eng (and drops und)
        self.assertEqual(verify_file(out, LANGS, self.mkvmerge, None, "encode", 8177), [])

    def test_bad_preset_loses_tracks_without_override(self):
        out = handbrake.encode(self.hb, PRESET, "Bad Preset", self.src, self.dst, on_progress=lambda *a: None)
        self.assertEqual(self.audio_langs(out), ["eng"])  # "first" track only: Danish lost

    def test_bad_preset_with_override_keeps_tracks(self):
        extra = handbrake.prepare(PRESET, "Bad Preset", LANGS, "mkv", False)
        out = handbrake.encode(self.hb, PRESET, "Bad Preset", self.src, self.dst, extra, on_progress=lambda *a: None)
        self.assertEqual(self.audio_langs(out), ["", "dan", "eng"])  # "" = untagged, kept (keep_untagged)

    def test_failure_leaves_nothing_behind(self):
        for env in ({"FAKE_HB_FAIL": "1"}, {"FAKE_HB_EMPTY": "1"}):
            with mock.patch.dict(os.environ, env), self.assertRaises(HandBrakeError):
                handbrake.encode(self.hb, PRESET, "My Preset", self.src, self.dst, on_progress=lambda *a: None)
            self.assertFalse(self.dst.exists())
            self.assertFalse(any(p.suffix == ".mkv" for p in self.dst.parent.glob("*")))

    def test_subtitles_are_never_burned_in(self):
        import json
        data = json.loads(PRESET.read_text())
        preset = handbrake._walk(data["PresetList"])[0]
        preset.update(SubtitleBurnBDSub=True, SubtitleBurnDVDSub=True)     # like HandBrake's own default presets
        data["PresetList"] = [preset]
        burning = self.dir / "burning.json"
        burning.write_text(json.dumps(data))
        self.assertEqual(handbrake.burn_settings(preset), ["SubtitleBurnBDSub = true", "SubtitleBurnDVDSub = true"])
        self.assertTrue(any("burn" in n for n in handbrake.check_preset(preset, LANGS).notes))

        def subs(path):
            from discrip.verify import probe_tracks
            return [t.lang for t in probe_tracks(path, self.mkvmerge, None) if t.type == "subtitle"]
        out = handbrake.encode(self.hb, burning, "My Preset", self.src, self.dst, on_progress=lambda *a: None)
        self.assertEqual(sorted(subs(out)), ["dan", "eng"])                 # nothing burned away
        self.assertFalse(list(out.parent.glob(".*discrip-preset.json")))   # temporary copy cleaned up
        self.assertIn("SubtitleBurnBDSub", burning.read_text())            # the user's file is untouched

    def test_wrong_preset_name_fails(self):
        with self.assertRaises(HandBrakeError):
            handbrake.encode(self.hb, PRESET, "Nope", self.src, self.dst, on_progress=lambda *a: None)


if __name__ == "__main__":
    unittest.main()


class DescribePresetTests(unittest.TestCase):
    def test_describe(self):
        from discrip.handbrake import describe_preset
        rows = dict(describe_preset({"VideoEncoder": "nvenc_h265_10bit", "VideoQualitySlider": 22.0,
                                     "PictureWidth": 1920, "PictureHeight": 1080,
                                     "PictureDeinterlaceFilter": "decomb", "FileFormat": "av_mp4",
                                     "AudioList": [{"AudioEncoder": "copy:ac3"}, {"AudioEncoder": "av_aac",
                                                                                   "AudioBitrate": 160}]}))
        self.assertEqual(rows["Video"], "H.265 (NVIDIA) · quality 22 · 10-bit")
        self.assertEqual(rows["Size"], "up to 1920 × 1080 · deinterlaced")
        self.assertEqual(rows["Audio"], "passthrough, AAC 160 kb/s")
        self.assertEqual(rows["Container"], "MP4")
        rows = dict(describe_preset({"VideoEncoder": "x264", "VideoQualityType": 1, "VideoBitrate": 6000}))
        self.assertEqual(rows["Video"], "H.264 · 6000 kb/s")
