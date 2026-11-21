import json
import os
import unittest
from pathlib import Path

from discrip import handbrake, pipeline, tracks
from discrip.config import ConfigError, LanguagesConfig, parse_config
from discrip.robot import AP_NAME, AP_STREAM_FLAGS, FLAG_DIRECTORS_COMMENTS, FLAG_FORCED_SUBTITLES
from discrip.verify import Track
from tests.helpers import FIXTURES, make_config, make_title
from tests.test_pipeline import PRESET, Base, ScriptedUI


def title_with_dupes(tid=1):
    # audio: eng, dan, eng commentary; subs: eng, eng, dan, dan forced
    t = make_title(tid, 7000, audio=("eng", "dan", "eng"), subs=("eng", "eng", "dan", "dan"))
    t.streams[3].attrs[AP_STREAM_FLAGS] = str(FLAG_DIRECTORS_COMMENTS)
    t.streams[3].attrs[AP_NAME] = "Director's commentary"
    t.streams[7].attrs[AP_STREAM_FLAGS] = str(FLAG_FORCED_SUBTITLES)
    return t


def langs(audio="all", subs="all"):
    return LanguagesConfig(duplicate_audio=audio, duplicate_subtitles=subs)


class ChooserTests(unittest.TestCase):
    def test_groups(self):
        groups = tracks.duplicate_groups(title_with_dupes(), langs())
        self.assertEqual([(g.kind, g.lang, g.forced, g.numbers) for g in groups],
                         [("audio", "eng", False, [1, 3]), ("subtitle", "eng", False, [1, 2])])
        self.assertEqual(groups[0].label, "English audio")
        self.assertIn("commentary", groups[0].streams[1].describe())

    def test_all_is_the_default_and_keeps_everything(self):
        self.assertIsNone(tracks.TrackChooser(langs(), None).choose(title_with_dupes()))

    def test_first(self):
        c = tracks.TrackChooser(langs("first", "first"), None).choose(title_with_dupes())
        self.assertEqual(c.audio, [1, 2])
        self.assertEqual(c.subtitles, [1, 3, 4])           # forced Danish is its own group: kept

    def test_first_for_audio_only(self):
        c = tracks.TrackChooser(langs("first", "all"), None).choose(title_with_dupes())
        self.assertEqual((c.audio, c.subtitles), ([1, 2], None))

    def test_ask_uses_answer_and_asks_once_per_layout(self):
        asked = []

        def ask(title, groups):
            asked.append([g.label for g in groups])
            return {0: [3], 1: [1, 2]}
        ch = tracks.TrackChooser(langs("ask", "ask"), ask)
        c1, c2 = ch.choose(title_with_dupes(1)), ch.choose(title_with_dupes(2))
        self.assertEqual(asked, [["English audio", "English subtitles"]])
        for c in (c1, c2):
            self.assertEqual(c.audio, [2, 3])
            self.assertIsNone(c.subtitles)                  # both English subs kept -> nothing dropped

    def test_ask_with_nobody_to_ask_keeps_first(self):
        c = tracks.TrackChooser(langs("ask", "first"), lambda t, g: None).choose(title_with_dupes())
        self.assertEqual((c.audio, c.subtitles), ([1, 2], [1, 3, 4]))

    def test_mixed_ask_and_first_only_asks_the_ask_kind(self):
        seen = []

        def ask(title, groups):
            seen.extend(g.kind for g in groups)
            return {0: [3]}
        c = tracks.TrackChooser(langs("ask", "first"), ask).choose(title_with_dupes())
        self.assertEqual(seen, ["audio"])
        self.assertEqual((c.audio, c.subtitles), ([2, 3], [1, 3, 4]))

    def test_no_duplicates_no_choice(self):
        t = make_title(1, 7000, audio=("eng", "dan"), subs=("eng", "dan"))
        self.assertIsNone(tracks.TrackChooser(langs("first", "ask"), None).choose(t))

    def test_check_against_file(self):
        c = tracks.TrackChooser(langs("first", "first"), None).choose(title_with_dupes())
        good = [Track("video", ""), Track("audio", "eng"), Track("audio", "dan"), Track("audio", "eng"),
                Track("subtitle", "eng"), Track("subtitle", "eng"), Track("subtitle", "dan"), Track("subtitle", "dan")]
        self.assertIs(tracks.check_against_file(c, good), c)
        bad = [t for t in good if not (t.type == "audio" and t.lang == "dan")]
        c2 = tracks.check_against_file(c, bad)
        self.assertEqual((c2.audio, c2.subtitles), (None, [1, 3, 4]))
        self.assertIs(tracks.check_against_file(c, None), c)          # no mkvmerge: trust the scan

    def test_config(self):
        cfg = make_config(Path("/tmp"), languages={"duplicate_audio": "ask"})
        self.assertEqual((cfg.languages.duplicate_audio, cfg.languages.duplicate_subtitles), ("ask", "all"))
        with self.assertRaises(ConfigError) as cm:
            parse_config({"languages": {"duplicate_subtitles": "second"}}, Path("/tmp"))
        self.assertIn("duplicate_subtitles", str(cm.exception))


class TrackArgsTests(unittest.TestCase):
    def test_numbers_replace_language_selection(self):
        extra = handbrake.language_args(LanguagesConfig())
        self.assertEqual(handbrake.track_args(extra, [1, 2], None),
                         ["--subtitle-lang-list", "dan,eng,und", "--all-subtitles", "--audio", "1,2"])
        self.assertEqual(handbrake.track_args([], None, [1, 3]), ["--subtitle", "1,3"])
        self.assertEqual(handbrake.track_args(extra, None, None), extra)

    def test_preset_audio_settings_are_passed_per_track(self):
        aac = {"AudioEncoder": "av_aac", "AudioBitrate": 160, "AudioMixdown": "stereo", "AudioSamplerate": "auto",
               "AudioTrackDRCSlider": 0.0, "AudioTrackGainSlider": 0.0}
        ac3 = {"AudioEncoder": "copy:ac3", "AudioMixdown": "none", "AudioTrackQualityEnable": False}
        preset = {"AudioList": [aac, ac3]}             # AudioSecondaryEncoderMode defaults to true
        args = handbrake.audio_track_args(preset, [1, 3])
        cols = dict(zip(args[::2], args[1::2]))
        self.assertEqual(cols["-a"], "1,1,3")          # first track gets both encoders, the second only AAC
        self.assertEqual(cols["-E"], "av_aac,copy:ac3,av_aac")
        self.assertEqual(cols["-B"], "160,,160")
        self.assertNotIn("-Q", cols)
        both = dict(zip(*[iter(handbrake.audio_track_args({**preset, "AudioSecondaryEncoderMode": False}, [1, 3]))] * 2))
        self.assertEqual(both["-a"], "1,1,3,3")
        q = handbrake.audio_track_args({"AudioList": [{"AudioEncoder": "vorbis", "AudioTrackQualityEnable": True,
                                                       "AudioTrackQuality": 5.0}]}, [2])
        self.assertEqual(dict(zip(q[::2], q[1::2]))["-Q"], "5")
        self.assertEqual(handbrake.audio_track_args(preset, []), ["--audio", "none"])
        self.assertEqual(handbrake.audio_track_args({}, [2]), ["--audio", "2"])

    def test_users_preset(self):
        preset = handbrake.load_preset(FIXTURES / "handbrake" / "my-preset.json", "My Preset")
        args = handbrake.track_args([], [1, 2], None, preset)
        self.assertEqual(args[:2], ["-a", "1,2"])
        self.assertIn("-E", args)


class PipelineTrackTests(Base):
    """The fake Matrix disc keeps audio eng(DTS-HD), dan, und, eng commentary; subs eng, dan, dan forced, und."""

    def rip(self, ui, **languages):
        self.cfg = make_config(self.dir, handbrake={"preset_file": str(PRESET), "preset_name": "My Preset"},
                               languages=languages)
        log = self.dir / "hb.log"
        os.environ["FAKE_HB_LOG"] = str(log)
        self.addCleanup(os.environ.pop, "FAKE_HB_LOG", None)
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(year=1999), ui)
        self.run_worker()
        job = self.queue.get(res.jobs[0].id)
        self.assertEqual(job.status, "done", job.error)
        dst = Path(job.dst)
        out = json.loads(dst.with_name(f"{dst.stem}.incomplete{dst.suffix}.tracks.json").read_text())
        argv = json.loads(log.read_text().splitlines()[-1])
        return job, out, argv

    def test_first_drops_the_commentary(self):
        job, out, argv = self.rip(ScriptedUI(), duplicate_audio="first", duplicate_subtitles="first")
        self.assertEqual((job.audio_tracks, job.subtitle_tracks), ([1, 2, 3], None))
        self.assertEqual(argv[argv.index("-a") + 1], "1,2,3")
        self.assertIn("-E", argv)                      # the preset's audio settings go along
        self.assertEqual([t["lang"] for t in out["tracks"] if t["type"] == "audio"], ["eng", "dan", "und"])

    def test_ask_keeps_what_was_chosen(self):
        class UI(ScriptedUI):
            def ask_tracks(self, title, groups):
                self.asked.append(("tracks", [g.label for g in groups]))
                return {0: [4]}                       # keep only the commentary
        ui = UI()
        job, out, argv = self.rip(ui, duplicate_audio="ask")
        self.assertIn(("tracks", ["English audio"]), ui.asked)
        self.assertEqual(job.audio_tracks, [2, 3, 4])
        codecs = [t["codec"] for t in out["tracks"] if t["type"] == "audio"]
        self.assertEqual(codecs, ["DD", "DD", "DD"])   # the DTS-HD main track is gone

    def test_default_keeps_all(self):
        job, out, argv = self.rip(ScriptedUI())
        self.assertIsNone(job.audio_tracks)
        self.assertNotIn("-a", argv)
        # both English tracks survive (the test preset has no "und", so HandBrake drops the untagged one)
        self.assertEqual([t["lang"] for t in out["tracks"] if t["type"] == "audio"], ["eng", "dan", "eng"])


if __name__ == "__main__":
    unittest.main()
