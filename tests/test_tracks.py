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
    # audio: eng, dan, eng commentary; subs: eng, eng, dan, dan forced. MakeMKV writes the forced
    # Danish stream into the Danish track before it, so the file has 3 subtitle tracks: eng, eng, dan.
    t = make_title(tid, 7000, audio=("eng", "dan", "eng"), subs=("eng", "eng", "dan", "dan"))
    t.streams[3].attrs[AP_STREAM_FLAGS] = str(FLAG_DIRECTORS_COMMENTS)
    t.streams[3].attrs[AP_NAME] = "Director's commentary"
    t.streams[7].attrs[AP_STREAM_FLAGS] = str(FLAG_FORCED_SUBTITLES)
    return t


def langs(audio="all", subs="all", forced=True):
    return LanguagesConfig(duplicate_audio=audio, duplicate_subtitles=subs, keep_forced_subtitles=forced)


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
        self.assertEqual(c.subtitles, [1, 3])              # forced Danish lives inside track 3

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
        self.assertEqual((c.audio, c.subtitles), ([1, 2], [1, 3]))

    def test_mixed_ask_and_first_only_asks_the_ask_kind(self):
        seen = []

        def ask(title, groups):
            seen.extend(g.kind for g in groups)
            return {0: [3]}
        c = tracks.TrackChooser(langs("ask", "first"), ask).choose(title_with_dupes())
        self.assertEqual(seen, ["audio"])
        self.assertEqual((c.audio, c.subtitles), ([2, 3], [1, 3]))

    def test_no_duplicates_no_choice(self):
        t = make_title(1, 7000, audio=("eng", "dan"), subs=("eng", "dan"))
        self.assertIsNone(tracks.TrackChooser(langs("first", "ask"), None).choose(t))

    def test_check_against_file(self):
        c = tracks.TrackChooser(langs("first", "first"), None).choose(title_with_dupes())
        good = [Track("video", ""), Track("audio", "eng"), Track("audio", "dan"), Track("audio", "eng"),
                Track("subtitle", "eng"), Track("subtitle", "eng"), Track("subtitle", "dan")]
        self.assertIs(tracks.check_against_file(c, good), c)
        bad = [t for t in good if not (t.type == "audio" and t.lang == "dan")]
        c2 = tracks.check_against_file(c, bad)
        self.assertEqual((c2.audio, c2.subtitles), (None, [1, 3]))
        self.assertIs(tracks.check_against_file(c, None), c)          # no mkvmerge: trust the scan

    def test_best_audio_picks_quality_not_position(self):
        from discrip.robot import AP_AUDIO_CHANNELS, AP_BITRATE, AP_CHANNEL_LAYOUT, AP_CODEC_ID, AP_CODEC_SHORT
        # English: DD 2.0 (first), commentary TrueHD 7.1, DTS-HD MA 5.1, DTS-HD MA 7.1; Danish: one DD 5.1
        t = make_title(1, 7000, audio=("eng", "eng", "eng", "eng", "dan"), subs=())
        spec = [("A_AC3", "DD", "2.0", "448 Kb/s"), ("A_TRUEHD", "TrueHD", "7.1", "4 Mb/s"),
                ("A_DTS", "DTS-HD MA", "5.1", "3.5 Mb/s"), ("A_DTS", "DTS-HD MA", "7.1", "4.2 Mb/s"),
                ("A_AC3", "DD", "5.1", "640 Kb/s")]
        for st, (cid, short, layout, rate) in zip(t.streams[1:], spec):
            st.attrs.update({AP_CODEC_ID: cid, AP_CODEC_SHORT: short, AP_CHANNEL_LAYOUT: layout, AP_BITRATE: rate})
        t.streams[2].attrs[AP_STREAM_FLAGS] = str(FLAG_DIRECTORS_COMMENTS)       # the TrueHD is a commentary
        c = tracks.TrackChooser(langs("best", "all"), None).choose(t)
        self.assertEqual(c.audio, [4, 5])          # DTS-HD MA 7.1 English + the only Danish track
        # channels decide between equal formats; MakeMKV's channel count wins over the layout text
        t.streams[4].attrs[AP_AUDIO_CHANNELS] = "6"
        t.streams[3].attrs[AP_AUDIO_CHANNELS] = "8"
        self.assertEqual(tracks.TrackChooser(langs("best", "all"), None).choose(t).audio, [3, 5])
        from discrip.robot import Stream
        self.assertEqual([tracks._channels(Stream(0, {AP_CHANNEL_LAYOUT: lay}))
                          for lay in ("5.1(side)", "7.1", "stereo", "mono", "")], [6, 8, 2, 1, 0])

    def test_best_never_keeps_only_a_commentary_when_a_main_track_exists(self):
        c = tracks.TrackChooser(langs("best", "best"), None).choose(title_with_dupes())
        self.assertEqual(c.audio, [1, 2])                       # plain English over the commentary
        self.assertEqual(c.subtitles, [1, 3])                   # first English sub + the Danish one

    def test_best_subtitles_skip_a_commentary_track(self):
        t = title_with_dupes()
        t.streams[4].attrs[AP_NAME] = "Commentary subtitles"    # first English subtitle is a commentary
        c = tracks.TrackChooser(langs("all", "best"), None).choose(t)
        self.assertEqual((c.audio, c.subtitles, c.by_lines), (None, [2, 3], []))

    def test_drop_forced_keeps_one_full_track_per_language(self):
        # subs: eng, dan, eng forced. The forced English follows the Danish track, so MakeMKV writes it
        # as a track of its own (3 tracks); with keep_forced_subtitles = false it goes.
        t = make_title(1, 7000, audio=("eng",), subs=("eng", "dan", "eng"))
        t.streams[4].attrs[AP_STREAM_FLAGS] = str(FLAG_FORCED_SUBTITLES)
        c = tracks.TrackChooser(langs("all", "all", forced=False), None).choose(t)
        self.assertEqual((c.audio, c.subtitles), (None, [1, 2]))
        self.assertIsNone(tracks.TrackChooser(langs(), None).choose(t))               # default: keep it
        # forced streams MakeMKV folds into the full track can't be dropped and aren't counted
        self.assertIsNone(tracks.TrackChooser(langs("all", "all", forced=False), None).choose(title_with_dupes()))

    def test_forced_stream_after_its_full_track_is_not_a_track(self):
        # Evangelion: eng, eng forced, eng, eng forced, ... -> the file has half as many tracks
        t = make_title(1, 7000, audio=("eng",), subs=("eng", "eng", "eng", "eng"))
        for st in (t.streams[3], t.streams[5]):
            st.attrs[AP_STREAM_FLAGS] = str(FLAG_FORCED_SUBTITLES)
        self.assertEqual(len(tracks.kept_streams(t, langs())["subtitle"]), 2)
        c = tracks.TrackChooser(langs("all", "best", forced=False), None).choose(t)
        self.assertEqual(c.subtitles, [1])

    def test_forced_track_is_kept_when_it_is_the_only_one_in_its_language(self):
        t = make_title(1, 7000, audio=("eng",), subs=("eng", "dan"))
        t.streams[3].attrs[AP_STREAM_FLAGS] = str(FLAG_FORCED_SUBTITLES)   # Danish exists only as forced
        self.assertIsNone(tracks.TrackChooser(langs(forced=False), None).choose(t))

    def test_ask_is_not_asked_about_forced_tracks_that_are_dropped(self):
        t = make_title(1, 7000, audio=("eng",), subs=("eng", "eng", "eng"))
        t.streams[3].attrs[AP_STREAM_FLAGS] = str(FLAG_FORCED_SUBTITLES)
        t.streams[4].attrs[AP_STREAM_FLAGS] = str(FLAG_FORCED_SUBTITLES)
        asked = []
        c = tracks.TrackChooser(langs("all", "ask", forced=False),
                                lambda title, groups: asked.append(groups) or {}).choose(t)
        self.assertEqual(asked, [])
        self.assertEqual(c.subtitles, [1])

    def test_config(self):
        cfg = make_config(Path("/tmp"), languages={"duplicate_audio": "ask"})
        self.assertEqual((cfg.languages.duplicate_audio, cfg.languages.duplicate_subtitles), ("ask", "all"))
        self.assertEqual(make_config(Path("/tmp"), languages={"duplicate_audio": "best"}).languages.duplicate_audio,
                         "best")
        self.assertTrue(make_config(Path("/tmp")).languages.keep_forced_subtitles)
        self.assertFalse(make_config(Path("/tmp"), languages={"keep_forced_subtitles": False})
                         .languages.keep_forced_subtitles)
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
        out = json.loads((self.cfg.paths.rip_dir / ".encoding" / f"{job.id}.incomplete.mkv.tracks.json").read_text())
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


class MostLinesTests(unittest.TestCase):
    def evangelion(self):
        t = make_title(1, 1400, audio=("eng", "jpn"), subs=("eng", "eng", "eng", "eng"))
        return t

    def test_most_waits_for_the_rip_then_keeps_the_busiest_track(self):
        c = tracks.TrackChooser(langs("best", "most"), None).choose(self.evangelion())
        self.assertEqual((c.subtitles, c.by_lines), (None, [[1, 2, 3, 4]]))     # all kept until counted
        c = tracks.apply_line_counts(c, {1: 22, 2: 404, 3: 378, 4: 510})
        self.assertEqual((c.subtitles, c.by_lines), ([4], []))

    def test_most_without_counts_keeps_the_first(self):
        c = tracks.TrackChooser(langs("all", "most"), None).choose(self.evangelion())
        self.assertEqual(tracks.apply_line_counts(c, None).subtitles, [1])

    def test_most_per_language_and_ties(self):
        t = make_title(1, 1400, audio=("eng",), subs=("eng", "dan", "eng", "dan"))
        c = tracks.TrackChooser(langs("all", "most"), None).choose(t)
        c = tracks.apply_line_counts(c, {1: 300, 2: 50, 3: 300, 4: 60})
        self.assertEqual(c.subtitles, [1, 4])          # tie -> first English; more lines -> Danish 4

    def test_mismatched_file_keeps_everything(self):
        c = tracks.TrackChooser(langs("all", "most"), None).choose(self.evangelion())
        three = [Track("video", ""), Track("audio", "eng"), Track("audio", "jpn")] + [Track("subtitle", "eng")] * 3
        self.assertIsNone(tracks.check_against_file(c, three))


class FullSubtitleTests(unittest.TestCase):
    """Anime: one English subtitle with only a few lines, one that translates everything."""

    def pick(self, mode, counts, timing=None, subs=("eng", "eng")):
        t = make_title(1, 6300, audio=("eng", "jpn"), subs=subs)
        c = tracks.TrackChooser(langs("best", mode), None).choose(t)
        return tracks.apply_line_counts(c, counts, timing)

    def test_best_passes_over_a_first_track_with_only_a_few_lines(self):
        c = self.pick("best", {1: 40, 2: 1100})
        self.assertEqual((c.subtitles, c.decided), ([2], "lines"))

    def test_best_keeps_the_first_of_two_full_tracks(self):
        self.assertEqual(self.pick("best", {1: 900, 2: 1100}).subtitles, [1])      # 2: sound descriptions too
        self.assertEqual(self.pick("best", {1: 22, 2: 404, 3: 378, 4: 510}, subs=("eng",) * 4).subtitles, [2])

    def test_best_leaves_other_languages_alone(self):
        self.assertEqual(self.pick("best", {1: 40, 2: 300, 3: 1100}, subs=("eng", "dan", "eng")).subtitles, [2, 3])

    def test_best_only_counts_on_anime(self):
        chooser = tracks.TrackChooser(langs("best", "best"), None)
        both = make_title(1, 6300, audio=("eng", "jpn"), subs=("eng", "eng"))
        english = make_title(1, 6300, audio=("eng",), subs=("eng", "eng"))
        for title, original, counted in ((both, "jpn", True), (english, "jpn", True), (both, "", True),
                                         (both, "eng", False), (english, "", False)):
            c = chooser.choose(title, original)
            self.assertEqual((c.subtitles, c.by_lines), (None, [[1, 2]]) if counted else ([1], []))
        c = tracks.apply_line_counts(chooser.choose(both, "jpn"), None)
        self.assertEqual(c.subtitles, [1])                      # can't count: the first

    def test_dub_timing_never_picks_a_track_with_only_a_few_lines(self):
        self.assertEqual(self.pick("dub", {1: 40, 2: 1100}, {1: 0.9, 2: 0.2}).subtitles, [2])

    def test_a_commentary_is_not_counted(self):
        t = make_title(1, 6300, audio=("jpn",), subs=("eng", "eng", "eng"))
        t.streams[4].attrs[AP_NAME] = "Commentary subtitles"
        for mode in ("best", "most", "dub"):
            c = tracks.TrackChooser(langs("all", mode), None).choose(t)
            self.assertEqual((c.subtitles, c.by_lines), ([1, 2], [[1, 2]]))
            self.assertEqual(tracks.apply_line_counts(c, {1: 40, 2: 1100, 3: 2500}).subtitles, [2])

    def test_dvd_subtitles_are_counted_too(self):
        from unittest import mock
        from discrip import pipeline
        cfg, tools = mock.Mock(languages=langs("best", "best")), mock.Mock()
        with mock.patch.object(pipeline.subcheck, "line_counts", return_value={}), \
                mock.patch.object(pipeline.subcheck, "vobsub_counts", return_value={1: 30, 2: 400}):
            self.assertEqual(pipeline.subtitle_evidence(cfg, tools, Path("x.mkv")), ({1: 30, 2: 400}, None))


class TinyTrackTests(unittest.TestCase):
    def test_disclaimer_tracks_are_dropped_when_counted(self):
        t = make_title(1, 1400, audio=("eng",), subs=("eng", "eng", "dan"))
        c = tracks.TrackChooser(langs("all", "most"), None).choose(t)
        c = tracks.apply_line_counts(c, {1: 300, 2: 200, 3: 2})      # Danish: a 2-line disclaimer
        self.assertEqual(c.subtitles, [1])
        c = tracks.TrackChooser(langs("all", "most"), None).choose(make_title(1, 1, audio=("eng",), subs=("eng",) * 2))
        c = tracks.apply_line_counts(c, {1: 1, 2: 2})                 # all tiny: nothing dropped for it
        self.assertEqual(c.subtitles, [2])


class MemoryTests(unittest.TestCase):
    def test_counted_choice_is_reused_from_memory(self):
        t = make_title(1, 1400, audio=("eng",), subs=("eng", "eng", "eng", "eng"))
        c = tracks.TrackChooser(langs("all", "most"), None).choose(t)
        c = tracks.apply_line_counts(c, {1: 22, 2: 404, 3: 378, 4: 510})
        self.assertEqual((c.decided, c.subtitles), ("lines", [4]))
        memory = {c.signature: {"audio": c.audio, "subtitles": c.subtitles}}
        again = tracks.TrackChooser(langs("all", "most"), None, memory).choose(
            make_title(7, 1500, audio=("eng",), subs=("eng", "eng", "eng", "eng")))   # same layout, next disc
        self.assertEqual((again.decided, again.subtitles, again.by_lines), ("memory", [4], []))
        other = tracks.TrackChooser(langs("all", "most"), None, memory).choose(
            make_title(8, 1500, audio=("eng",), subs=("eng", "eng", "eng")))          # different layout
        self.assertEqual(other.decided, "")

    def test_asked_choice_is_marked_and_rules_are_not(self):
        c = tracks.TrackChooser(langs("ask", "all"), lambda t, g: {0: [3]}).choose(title_with_dupes())
        self.assertEqual(c.decided, "ask")
        self.assertEqual(tracks.TrackChooser(langs("best", "best"), None).choose(title_with_dupes()).decided, "")

    def test_a_choice_that_did_not_fit_is_not_remembered(self):
        c = tracks.TrackChooser(langs("ask", "all"), lambda t, g: {0: [3]}).choose(title_with_dupes())
        c = tracks.check_against_file(c, [Track("video", ""), Track("audio", "eng")])
        self.assertIsNone(c)
