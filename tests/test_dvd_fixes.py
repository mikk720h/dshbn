"""One Piece S1 DVD fixes: empty / mislabelled subtitles, a cut piece missing the last audio track,
and the whole rip kept when a cut piece fails its check."""

import unittest
from pathlib import Path

from discrip import playlist, tracks
from discrip.playlist import SubTrack
from discrip.verify import Track
from tests.helpers import make_title


class SubtitleFixTests(unittest.TestCase):
    def test_one_piece_english_empty_japanese_holds_english(self):
        subs = [SubTrack(5, "eng", 14), SubTrack(6, "jpn", 2030)]          # whole 2:52 rip
        keep, relabel = playlist.subtitle_fixes(subs, ["dan", "eng"], 2.87)
        self.assertEqual(keep, [6])
        self.assertEqual(relabel, {6: "eng"})

    def test_nothing_empty_nothing_changes(self):
        subs = [SubTrack(5, "eng", 290), SubTrack(6, "jpn", 300)]
        self.assertEqual(playlist.subtitle_fixes(subs, ["dan", "eng"], 0.4), ([5, 6], {}))

    def test_a_full_danish_track_is_never_retagged(self):
        subs = [SubTrack(3, "eng", 1), SubTrack(4, "dan", 400)]
        keep, relabel = playlist.subtitle_fixes(subs, ["dan", "eng"], 0.4)
        self.assertEqual((keep, relabel), ([4], {}))                     # empty English dropped only

    def test_two_candidates_no_guess(self):
        subs = [SubTrack(3, "eng", 0), SubTrack(4, "jpn", 300), SubTrack(5, "fre", 280)]
        keep, relabel = playlist.subtitle_fixes(subs, ["eng"], 0.4)
        self.assertEqual((keep, relabel), ([4, 5], {}))

    def test_all_empty_changes_nothing(self):
        subs = [SubTrack(3, "eng", 0), SubTrack(4, "jpn", 1)]
        self.assertEqual(playlist.subtitle_fixes(subs, ["eng"], 0.4), ([3, 4], {}))

    def test_split_command_carries_the_fixes(self):
        from tests.helpers import stub_tool
        from pathlib import Path
        tool = stub_tool("mkvmerge", "")
        part = playlist.TitlePart(1, {}, [], parent_id=0, index=0, start=0.0, end=None, clip="ep1")
        cmd = playlist.split_command(tool, Path("t.mkv"), [part], Path("o.mkv"), ([6], {6: "eng"}))
        self.assertIn("--subtitle-tracks", cmd)
        self.assertEqual(cmd[cmd.index("--subtitle-tracks") + 1], "6")
        self.assertEqual(cmd[cmd.index("--language") + 1], "6:eng")


class TailTrackTests(unittest.TestCase):
    def _choice(self):
        t = make_title(0, 10293, audio=("eng", "eng", "jpn", "eng"), subs=("eng", "jpn"))
        c = tracks.TrackChoice(audio=[1, 3], subtitles=None)
        c.expected = {"audio": ["eng", "eng", "jpn", "eng"], "subtitle": ["eng", "jpn"]}
        return t, c

    def test_last_audio_track_missing_keeps_the_choice(self):
        _, c = self._choice()
        file = [Track("video", ""), Track("audio", "eng"), Track("audio", "eng"), Track("audio", "jpn"),
                Track("subtitle", "eng"), Track("subtitle", "jpn")]
        self.assertEqual(tracks.check_against_file(c, file).audio, [1, 3])

    def test_a_chosen_track_missing_keeps_everything(self):
        _, c = self._choice()
        c.audio = [1, 4]
        file = [Track("video", ""), Track("audio", "eng"), Track("audio", "eng"), Track("audio", "jpn")]
        result = tracks.check_against_file(c, file)
        self.assertTrue(result is None or result.audio is None)     # None = keep every track

    def test_a_middle_track_missing_keeps_everything(self):
        _, c = self._choice()
        file = [Track("video", ""), Track("audio", "eng"), Track("audio", "jpn"), Track("audio", "eng")]
        result = tracks.check_against_file(c, file)
        self.assertTrue(result is None or result.audio is None)     # None = keep every track


class OwnLanguagesTests(unittest.TestCase):
    def test_one_time_extras_are_not_own(self):
        from discrip.config import LanguagesConfig
        langs = LanguagesConfig(audio=["dan", "eng"], subtitles=["dan", "eng"]).with_extra(["jpn"])
        self.assertEqual(langs.subtitles, ["dan", "eng", "jpn"])
        self.assertEqual(langs.own_subtitles(), ["dan", "eng"])

    def test_audio_only_and_subtitles_only_extras(self):
        from discrip.config import LanguagesConfig, describe_extra
        langs = LanguagesConfig(audio=["dan", "eng"], subtitles=["dan", "eng"]).with_extra(["jpn/a", "swe/s", "ger"])
        self.assertEqual(langs.audio, ["dan", "eng", "jpn", "ger"])
        self.assertEqual(langs.subtitles, ["dan", "eng", "swe", "ger"])
        self.assertEqual(langs.own_subtitles(), ["dan", "eng"])
        self.assertEqual(describe_extra(["jpn/a", "swe/s", "ger"]), "jpn (audio), swe (subtitles), ger")



class SubtitleReadProgressTests(unittest.TestCase):
    def tool(self, fail_once=()):
        """A stand-in Subtitle Edit: writes <name>.srt into /outputfolder (not for names in fail_once,
        the first time)."""
        import threading
        from unittest import mock
        seen, lock, running = set(), threading.Lock(), {"now": 0, "most": 0}

        def capture(cmd, timeout=None):
            import time
            src = Path(cmd[1])
            folder = Path(next(a for a in cmd if str(a).startswith("/outputfolder:"))[len("/outputfolder:"):])
            with lock:
                running["now"] += 1
                running["most"] = max(running["most"], running["now"])
                first = src.name not in seen
                seen.add(src.name)
            time.sleep(0.05)
            if not (first and src.name in fail_once):
                (folder / (src.stem + ".srt")).write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
            with lock:
                running["now"] -= 1
            return mock.Mock(returncode=0)

        tool = mock.Mock()
        tool.cmd.side_effect = lambda *a: list(a)
        return tool, capture, running

    def test_tracks_are_read_at_once_and_counted_on_the_bar(self):
        import tempfile
        from unittest import mock
        from discrip import sublang
        tool, capture, running = self.tool()
        seen = []
        with tempfile.TemporaryDirectory() as d, mock.patch("discrip.proc.capture", side_effect=capture), \
                mock.patch("os.cpu_count", return_value=24):
            out = Path(d)
            files = [out / f"t{i}.sub" for i in range(6)]
            sublang._ocr(tool, files, out, lambda done, total: seen.append((done, total)))
            self.assertEqual(sorted(p.name for p in out.iterdir()), sorted(f"t{i}.srt" for i in range(6)))
        self.assertGreater(running["most"], 1)                      # several copies at the same time
        self.assertEqual(seen[0], (0, 6))
        self.assertEqual(seen[-1], (6, 6))
        self.assertEqual([d for d, _ in seen], sorted(d for d, _ in seen))

    def test_a_track_that_comes_back_empty_is_read_again_alone(self):
        import tempfile
        from unittest import mock
        from discrip import sublang
        tool, capture, _ = self.tool(fail_once={"t2.sub"})
        with tempfile.TemporaryDirectory() as d, mock.patch("discrip.proc.capture", side_effect=capture):
            out = Path(d)
            sublang._ocr(tool, [out / f"t{i}.sub" for i in range(4)], out)
            self.assertTrue((out / "t2.srt").exists())

    def test_reading_does_not_use_the_lazy_names_of_concurrent_futures(self):
        """Python 3.15 imports ThreadPoolExecutor in concurrent.futures lazily; some builds gave back the
        placeholder ("'lazy_import' object is not callable") and the split title's rip stopped."""
        import concurrent.futures
        import tempfile
        from unittest import mock
        from discrip import sublang
        tool, capture, _ = self.tool()
        with tempfile.TemporaryDirectory() as d, mock.patch("discrip.proc.capture", side_effect=capture), \
                mock.patch.object(concurrent.futures, "ThreadPoolExecutor", object(), create=True):
            out = Path(d)
            sublang._ocr(tool, [out / f"t{i}.sub" for i in range(3)], out)
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["t0.srt", "t1.srt", "t2.srt"])

    def test_nobody_else_uses_them_either(self):
        """It came back in Movies in shows."""
        import re
        from pathlib import Path
        import discrip
        files = Path(discrip.__file__).parent.rglob("*.py")
        self.assertEqual([p.name for p in files if re.search(r"^\s*(from concurrent\.futures import|import concurrent\.futures\b(?!\.))",
                                                             p.read_text(encoding="utf-8"), re.M)], [])


if __name__ == "__main__":
    unittest.main()


class OneSubtitlePassTests(unittest.TestCase):
    """Empty and mislabelled DVD subtitles are found from one read of the rip, not two."""

    def test_vobsub_counts_and_subtitle_lines_share_one_read(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock

        from discrip import proc, subcheck
        from tests.helpers import stub_tool
        mkvmerge = stub_tool("mkvmerge", "fake_mkvmerge.py")
        with tempfile.TemporaryDirectory() as d:
            rip = Path(d) / "title.mkv"
            rip.write_bytes(b"x")
            Path(str(rip) + ".tracks.json").write_text(json.dumps({"duration": 3000, "tracks": [
                {"type": "video", "lang": "und"},
                {"type": "subtitles", "lang": "eng", "codec": "VobSub", "lines": 2},
                {"type": "subtitles", "lang": "jpn", "codec": "VobSub", "lines": 290}]}))
            real = proc.capture
            with mock.patch.object(proc, "capture", side_effect=real) as cap:
                counts = subcheck.vobsub_counts(mkvmerge, rip)
                subs = playlist.subtitle_lines(mkvmerge, rip)
            self.assertEqual(counts, {1: 2, 2: 290})
            self.assertEqual([(s.id, s.lang, s.lines) for s in subs], [(1, "eng", 2), (2, "jpn", 290)])
            extracts = [c for c in cap.call_args_list if "timestamps_v2" in c.args[0]]
            self.assertEqual(len(extracts), 1)


class DriveFromScanTests(unittest.TestCase):
    def test_scan_output_names_the_drive(self):
        from discrip import identify
        from discrip.robot import parse_info
        info = parse_info(['DRV:0,2,999,1,"BD-ROM DRIVE","MY_DISC","E:"', 'DRV:1,256,999,0,"","",""'])
        d = identify.drive_from_info(info, "disc:0")
        self.assertEqual((d.disc_name, d.device, d.has_disc), ("MY_DISC", "E:", True))
        self.assertIsNone(identify.drive_from_info(info, "disc:1"))
        self.assertIsNone(identify.drive_from_info(info, "file:C:/x"))


class WantedLanguageTests(unittest.TestCase):
    """Every subtitle track of a DVD is ripped (to find a mislabelled one); afterwards only your
    languages and this disc's one-time extras stay."""

    def test_other_languages_are_dropped(self):
        subs = [SubTrack(5, "eng", 290), SubTrack(6, "fre", 300), SubTrack(7, "dan", 280)]
        self.assertEqual(playlist.subtitle_fixes(subs, ["dan", "eng"], 0.4, wanted=["dan", "eng"]), ([5, 7], {}))

    def test_one_piece_mislabelled_track_is_still_found(self):
        subs = [SubTrack(5, "eng", 14), SubTrack(6, "jpn", 2030)]
        keep, relabel = playlist.subtitle_fixes(subs, ["dan", "eng"], 2.87, wanted=["dan", "eng"])
        self.assertEqual((keep, relabel), ([6], {6: "eng"}))

    def test_two_foreign_full_tracks_nobody_to_ask_keeps_them_as_tagged(self):
        subs = [SubTrack(5, "eng", 14), SubTrack(6, "jpn", 2030), SubTrack(7, "fre", 1900)]
        self.assertEqual(playlist.subtitle_fixes(subs, ["dan", "eng"], 2.87, wanted=["dan", "eng"]), ([6, 7], {}))

    def _ask(self, answer):
        asked = []

        def choose(lang, candidates):
            asked.append((lang, [c.id for c in candidates]))
            return answer
        return choose, asked

    def test_two_japanese_tracks_you_say_which_is_english(self):
        subs = [SubTrack(5, "eng", 14), SubTrack(6, "jpn", 2030), SubTrack(7, "jpn", 1900)]
        choose, asked = self._ask(7)
        keep, relabel = playlist.subtitle_fixes(subs, ["dan", "eng"], 2.87, wanted=["dan", "eng", "jpn"],
                                                choose=choose)
        self.assertEqual(asked, [("eng", [6, 7])])
        self.assertEqual((keep, relabel), ([6, 7], {7: "eng"}))       # 6 stays the real Japanese

    def test_only_track_is_in_the_extra_language_asks(self):
        """Japanese asked for and only one "Japanese" track: Japanese, or the English? Ask."""
        subs = [SubTrack(5, "eng", 14), SubTrack(6, "jpn", 2030)]
        choose, asked = self._ask(6)
        self.assertEqual(playlist.subtitle_fixes(subs, ["dan", "eng"], 2.87, wanted=["dan", "eng", "jpn"],
                                                 choose=choose), ([6], {6: "eng"}))
        self.assertEqual(asked, [("eng", [6])])
        choose, _ = self._ask(playlist.NONE_OF_THEM)                 # "it really is Japanese"
        self.assertEqual(playlist.subtitle_fixes(subs, ["dan", "eng"], 2.87, wanted=["dan", "eng", "jpn"],
                                                 choose=choose), ([6], {}))

    def test_none_of_them_drops_what_you_did_not_ask_for(self):
        subs = [SubTrack(5, "eng", 14), SubTrack(6, "jpn", 2030), SubTrack(7, "fre", 1900)]
        choose, _ = self._ask(playlist.NONE_OF_THEM)
        self.assertEqual(playlist.subtitle_fixes(subs, ["dan", "eng"], 2.87, wanted=["dan", "eng"],
                                                 choose=choose), ([], {}))

    def test_clear_case_is_not_asked(self):
        subs = [SubTrack(5, "eng", 14), SubTrack(6, "jpn", 2030)]
        choose, asked = self._ask(None)
        self.assertEqual(playlist.subtitle_fixes(subs, ["dan", "eng"], 2.87, wanted=["dan", "eng"],
                                                 choose=choose), ([6], {6: "eng"}))
        self.assertEqual(asked, [])

    def test_an_asked_for_extra_is_not_taken_for_the_mislabelled_one(self):
        subs = [SubTrack(5, "eng", 14), SubTrack(6, "jpn", 2030), SubTrack(7, "ger", 1900)]
        keep, relabel = playlist.subtitle_fixes(subs, ["dan", "eng"], 2.87, wanted=["dan", "eng", "ger"])
        self.assertEqual((keep, relabel), ([6, 7], {6: "eng"}))

    def test_one_time_extra_language_is_kept(self):
        subs = [SubTrack(5, "eng", 290), SubTrack(6, "ger", 300), SubTrack(7, "fre", 280)]
        keep, _ = playlist.subtitle_fixes(subs, ["dan", "eng"], 0.4, wanted=["dan", "eng", "ger"])
        self.assertEqual(keep, [5, 6])

    def test_extra_given_as_terminology_code(self):
        subs = [SubTrack(5, "ger", 300)]
        self.assertEqual(playlist.subtitle_fixes(subs, ["eng"], 0.4, wanted=["eng", "deu"])[0], [5])

    def test_untagged_follows_keep_untagged(self):
        subs = [SubTrack(5, "eng", 290), SubTrack(6, "und", 300)]
        self.assertEqual(playlist.subtitle_fixes(subs, ["eng"], 0.4, wanted=["eng"])[0], [5, 6])
        self.assertEqual(playlist.subtitle_fixes(subs, ["eng"], 0.4, wanted=["eng"], keep_untagged=False)[0], [5])

    def test_uncounted_tracks_are_sorted_by_language_only(self):
        subs = [SubTrack(5, "eng", -1), SubTrack(6, "jpn", -1)]
        self.assertEqual(playlist.subtitle_fixes(subs, ["eng"], 0.4, wanted=["eng"]), ([5], {}))

    def test_rule_takes_every_subtitle(self):
        from discrip.config import LanguagesConfig
        from discrip.selection import build_selection, validate_selection
        langs = LanguagesConfig(audio=["dan", "eng"], subtitles=["dan", "eng"]).with_extra(["ger/a"])
        rule = build_selection(langs, all_subtitles=True)
        self.assertIn("+sel:(audio&(dan|eng|ger|nolang))", rule)
        self.assertIn("+sel:subtitle,", rule)
        self.assertEqual(validate_selection(rule), [])
        self.assertNotIn("+sel:subtitle,", build_selection(langs))


class RetagTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _rip(self, name, langs=("eng", "jpn")):
        import json
        f = self.dir / name
        f.write_bytes(bytes((0x1A, 0x45, 0xDF, 0xA3)))
        tracks = [{"type": "video", "lang": "und"}] + [{"type": "subtitles", "lang": l} for l in langs]
        (self.dir / (name + ".tracks.json")).write_text(json.dumps({"duration": 1400, "tracks": tracks}))
        return f

    def _langs(self, f):
        import json
        return [t["lang"] for t in json.loads(Path(str(f) + ".tracks.json").read_text())["tracks"]
                if t["type"] == "subtitles"]

    def test_set_language_in_place(self):
        from discrip import subcheck
        from tests.helpers import stub_tool
        f = self._rip("ep.mkv")
        subcheck.set_subtitle_languages(stub_tool("mkvmerge", "fake_mkvmerge.py"), f, {2: "eng"})
        self.assertEqual(self._langs(f), ["eng", "eng"])

    def test_mp4_is_refused(self):
        from discrip import subcheck
        from tests.helpers import stub_tool
        with self.assertRaises(subcheck.SubCheckError) as cm:
            subcheck.set_subtitle_languages(stub_tool("mkvmerge", "fake_mkvmerge.py"), self.dir / "ep.mp4", {2: "eng"})
        self.assertIn(".mkv", str(cm.exception))

    def test_every_waiting_rip_of_the_disc_is_fixed(self):
        from discrip import pipeline
        from discrip.jobqueue import EncodeQueue, Job
        from tests.helpers import stub_tool
        q = EncodeQueue(self.dir / "queue.json")
        jobs = [Job(src=str(self._rip(f"ep{n}.mkv")), dst=str(self.dir / f"E{n}.mkv"), preset_file="", preset_name="", disc_key="d1", layout="L")
                for n in (1, 2)]
        other = Job(src=str(self._rip("x.mkv")), dst=str(self.dir / "X.mkv"), preset_file="", preset_name="", disc_key="d2", layout="L")
        for j in jobs + [other]:
            q.add(j)
        self.assertEqual(pipeline.retag_subtitles_for_disc(stub_tool("mkvmerge", "fake_mkvmerge.py"), q, jobs[0], {2: "eng"}), 2)
        self.assertEqual([self._langs(j.src) for j in jobs], [["eng", "eng"]] * 2)
        self.assertEqual(self._langs(other.src), ["eng", "jpn"])          # another disc: left alone


class ReadLanguageTests(unittest.TestCase):
    def test_guesses(self):
        from discrip import sublang
        g = sublang.guess_language
        self.assertEqual(g("I don't know what you want. It's not my fault, and he told me that. " * 3).lang, "eng")
        self.assertEqual(g("Jeg ved ikke hvad du vil. Det er ikke min skyld, og han har sagt noget af det til mig. "
                           "Nej. " * 2).lang, "dan")
        self.assertEqual(g("Jeg vet ikke hva du vil. Det er ikke min skyld, og han har sagt noe av det til meg. "
                           "Nei. " * 2).lang, "nor")
        self.assertEqual(g("Ich weiss nicht, was du willst. Das ist nicht meine Schuld und er hat es mir gesagt. "
                           * 2).lang, "ger")
        self.assertEqual(g("Iii1 l'7 BEJ 1ft ffil ZEE xi JB ff] Lk 7f " * 4).lang, sublang.NOT_LATIN)
        self.assertIsNone(g("Hey. Okay.").lang)                       # too little to say
