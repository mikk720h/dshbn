import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip import pipeline, playlist, series
from discrip.config import SeriesConfig
from discrip.jobqueue import DONE, EncodeQueue, EncodeWorker
from discrip.robot import AP_DURATION, AP_SEGMENTS_MAP, AP_SOURCE_FILE, DiscInfo, Title
from discrip.series import SessionStore
from tests.helpers import FIXTURES, hms, make_config
from tests.test_pipeline import ScriptedUI, ep, toolset

PRESET = FIXTURES / "handbrake" / "my-preset.json"


def mpls(clips):
    """A minimal .mpls with one PlayItem per (clip name, seconds)."""
    items, t = b"", 0
    for name, secs in clips:
        t_in, t_out = 90000 + t, 90000 + t + int(secs * 45000)   # times needn't start at 0
        body = name.encode() + b"M2TS" + b"\x00\x01" + b"\x00" + struct.pack(">II", t_in, t_out) + b"\x00" * 14
        items += struct.pack(">H", len(body)) + body
        t += int(secs * 45000)
    pl = struct.pack(">HHH", 0, len(clips), 0) + items
    header = b"MPLS0200" + struct.pack(">III", 40, 0, 0)
    return header + b"\x00" * (40 - len(header)) + struct.pack(">I", len(pl)) + pl


def title(tid, secs, src, segments):
    return Title(tid, {AP_DURATION: hms(secs), AP_SOURCE_FILE: src, AP_SEGMENTS_MAP: segments})


EPISODES = [("00000", 1400), ("00001", 1401), ("00002", 1399), ("00014", 330)]   # 3 episodes + a short extra


class PlaylistTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "BDMV" / "PLAYLIST").mkdir(parents=True)
        (self.root / "BDMV" / "PLAYLIST" / "00000.mpls").write_bytes(mpls(EPISODES))

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_and_read_clips(self):
        clips = playlist.parse_mpls(mpls(EPISODES))
        self.assertEqual([c.name for c in clips], ["00000", "00001", "00002", "00014"])
        self.assertEqual([round(c.start) for c in clips], [0, 1400, 2801, 4200])
        t = title(0, 4530, "00000.mpls", "0,1,2,14")
        self.assertEqual(len(playlist.read_clips(self.root, t)), 4)
        self.assertIsNone(playlist.read_clips(self.root, title(0, 4530, "00000.mpls", "0,1,2,15")))  # other clips
        self.assertIsNone(playlist.read_clips(self.root, title(0, 9000, "00000.mpls", "0,1,2,14")))  # other length
        self.assertIsNone(playlist.read_clips(self.root, title(0, 4530, "00009.m2ts", "9")))
        with self.assertRaises(ValueError):
            playlist.parse_mpls(b"nope")

    def test_splittable_only_when_episodes_have_no_titles_of_their_own(self):
        big = title(0, 4530, "00000.mpls", "0,1,2,14")
        info = DiscInfo(titles=[big, title(1, 60, "00009.m2ts", "9")])
        clips = playlist.disc_clips(self.root, info)
        parts = playlist.splittable(info, clips, 900, 5400)[0]
        self.assertEqual([(p.id, p.clip, p.duration) for p in parts],
                         [(10000, "00000", 1400), (10001, "00001", 1401), (10002, "00002", 1399), (10003, "00014", 330)])
        self.assertEqual((parts[1].start, parts[-1].end), (1400, None))
        self.assertEqual(parts[1].source_file, "00000.mpls:00001.m2ts")
        # an ordinary play-all: every episode is also a title of its own -> no cutting
        info.titles += [title(2, 1400, "00001.mpls", "0"), title(3, 1401, "00002.mpls", "1")]
        self.assertEqual(playlist.splittable(info, clips, 900, 5400), {})

    def test_plan_names_pieces_from_thediscdb(self):
        big = title(0, 4530, "00000.mpls", "0,1,2,14")
        info = DiscInfo(titles=[big])
        parts = playlist.splittable(info, playlist.disc_clips(self.root, info), 900, 5400)
        db_plan = series.EpisodePlan(big, True, 1, None, "One / Two / Three", "episode", "TheDiscDB", "thediscdb")
        with mock.patch.object(series, "_plan_titles", return_value=([db_plan], "thediscdb")):
            plans, source = series.plan_episodes(info, SeriesConfig(), 1, 8, None, parts=parts)
        self.assertEqual(source, "thediscdb")
        self.assertEqual([(p.code, p.episode_title, p.include) for p in plans],
                         [("S01E08", "One", True), ("S01E09", "Two", True), ("S01E10", "Three", True),
                          ("extra", "", False)])
        # names that don't fit the pieces are not guessed at
        db_plan.episode_title = "One / Two"
        with mock.patch.object(series, "_plan_titles", return_value=([db_plan], "thediscdb")):
            plans, _ = series.plan_episodes(info, SeriesConfig(), 1, 1, None, parts=parts)
        self.assertEqual([p.episode_title for p in plans if p.kind == "episode"], ["", "", ""])

    def test_split_command(self):
        parts = playlist.make_parts(title(3, 4530, "00000.mpls", "0,1,2,14"), playlist.parse_mpls(mpls(EPISODES)))
        tool = mock.Mock()
        tool.cmd = lambda *a: list(map(str, a))
        cmd = playlist.split_command(tool, Path("x.mkv"), [parts[0], parts[3]], Path("x-part.mkv"))
        self.assertEqual(cmd, ["-o", "x-part.mkv", "--split", "parts:00:00:00.000-00:23:20.000,01:10:00.000-", "x.mkv"])


class SplitRipTests(unittest.TestCase):
    """A series disc whose episodes all sit in one playlist: rip once, cut, encode each episode."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"DISCRIP_HOME": str(self.dir / "home"),   # same file as make_config's
                                                "FAKE_MAKEMKV_SETTINGS": str(self.dir / "makemkv" / "settings.conf")})
        self.env.start()
        disc = self.dir / "disc"
        (disc / "BDMV" / "PLAYLIST").mkdir(parents=True)
        (disc / "BDMV" / "STREAM").mkdir()
        (disc / "BDMV" / "PLAYLIST" / "00000.mpls").write_bytes(mpls(EPISODES))
        for name, _ in EPISODES:
            (disc / "BDMV" / "STREAM" / f"{name}.m2ts").write_bytes(b"\0" * 1024)
        self.source = f"file:{disc}"
        big = {**ep("All", 0, "00000.mpls", "0,1,2,14"), "duration": hms(4530), "name": "All"}
        logo = {**ep("Logo", 0, "00009.m2ts", "9"), "duration": "0:01:00"}
        p = self.dir / "disc.json"
        p.write_text(json.dumps({"name": "Eva", "volume": "EVA_D2", "titles": [big, logo]}))
        self.addCleanup(os.environ.pop, "FAKE_MAKEMKV_DISC", None)
        os.environ["FAKE_MAKEMKV_DISC"] = str(p)
        self.cfg = make_config(self.dir, handbrake={"preset_file": str(PRESET), "preset_name": "My Preset"})
        self.tools = toolset()
        self.queue = EncodeQueue(self.cfg.state_dir / "queue.json")
        SessionStore(self.cfg.state_dir).start("Eva", 1, first_episode=8)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def rip(self, ui=None):
        return pipeline.rip_disc(self.cfg, self.tools, self.queue,
                                 pipeline.RipOptions(source=self.source, mode="series"), ui or ScriptedUI())

    def test_rip_once_cut_and_encode_each_episode(self):
        res = self.rip()
        self.assertEqual([Path(j.dst).name for j in res.jobs], ["Eva - S01E08.mkv", "Eva - S01E09.mkv",
                                                                 "Eva - S01E10.mkv"])
        self.assertEqual([p.name for p in res.ripped], ["All_t00-00000.mkv", "All_t00-00001.mkv",
                                                        "All_t00-00002.mkv"])
        cuts = [json.loads(Path(str(p) + ".tracks.json").read_text())["cut"] for p in res.ripped]
        self.assertEqual(cuts, [[0, 1400], [1400, 2801], [2801, 4200]])
        self.assertFalse((res.ripped[0].parent / "All_t00.mkv").exists())     # the uncut rip is gone
        self.assertEqual([j.expected_duration for j in res.jobs], [1400, 1401, 1399])
        w = EncodeWorker(self.queue, self.cfg, self.tools, exit_when_idle=True)
        w.start()
        w.join(60)
        self.assertTrue(all(self.queue.get(j.id).status == DONE for j in res.jobs))
        self.assertTrue(all(Path(j.dst).is_file() for j in res.jobs))
        self.assertEqual(SessionStore(self.cfg.state_dir).active().next_episode, 11)

    def test_known_disc_is_recognised_again(self):
        self.rip()
        SessionStore(self.cfg.state_dir).start("Eva", 1, first_episode=20)
        with mock.patch.object(ScriptedUI, "confirm", return_value=True):     # "rip it again?" -> yes
            res = self.rip()
        self.assertEqual([Path(j.dst).name for j in res.jobs][:1], ["Eva - S01E08.mkv"])   # numbers remembered

    def test_split_failure_keeps_the_rip(self):
        with mock.patch.dict(os.environ, {"FAKE_MKVMERGE_FAIL": "1"}), self.assertRaises(playlist.SplitError):
            self.rip()
        self.assertEqual(self.queue.jobs, [])
        self.assertTrue(list((self.dir / "rips").rglob("All_t00.mkv")))           # nothing lost

    def test_without_mkvmerge_stops_before_ripping(self):
        self.tools.mkvmerge = None
        with self.assertRaises(playlist.SplitError):
            self.rip()
        self.assertFalse(list((self.dir / "rips").rglob("*.mkv")))

    def test_cancel_during_the_rip_stops_before_cutting(self):
        class CancelAfterRip(ScriptedUI):
            stop = False

            def cancelled(self):
                return self.stop
        ui = CancelAfterRip()
        real = pipeline.makemkv.rip_title

        def rip_then_cancel(*a, **kw):
            out = real(*a, **kw)
            ui.stop = True                       # Cancel pressed while MakeMKV was saving
            return out
        with mock.patch.object(pipeline.makemkv, "rip_title", rip_then_cancel), \
                mock.patch.object(playlist, "split_title") as split, self.assertRaises(pipeline.Cancelled):
            self.rip(ui)
        split.assert_not_called()
        self.assertEqual(self.queue.jobs, [])
        self.assertTrue(list((self.dir / "rips").rglob("All_t00.mkv")))           # the rip is kept

    def test_cancel_during_the_cut_says_cancelled(self):
        class CancelUI(ScriptedUI):
            stop = False

            def cancelled(self):
                return self.stop
        ui = CancelUI()

        def killed_cut(*a, **kw):
            ui.stop = True                       # Cancel stops mkvmerge -> the cut "fails"
            raise playlist.SplitError("mkvmerge couldn't cut (exit code 1)")
        with mock.patch.object(playlist, "split_title", killed_cut), self.assertRaises(pipeline.Cancelled):
            self.rip(ui)
        self.assertEqual(self.queue.jobs, [])

    def test_most_lines_keeps_the_dub_captions_on_every_episode(self):
        if type(self) is not SplitRipTests:
            self.skipTest("Blu-ray layout only")
        streams = [["Video", "", "", "V_MPEG4/ISO/AVC", "MPEG-4 AVC", 0, ""],
                   ["Audio", "eng", "English", "A_DTS", "DTS-HD MA", 0, "5.1"]] + \
            [["Subtitles", "eng", "English", "S_HDMV/PGS", "PGS", 0, ""] for _ in range(4)]
        big = {"name": "All", "duration": hms(4530), "size": "40 GB", "bytes": 40_000_000_000, "chapters": 36,
               "file": "00000.mpls", "segments": "0,1,2,14", "streams": streams, "sub_lines": [22, 404, 378, 510]}
        (self.dir / "disc.json").write_text(json.dumps({"name": "Eva", "volume": "EVA_D2", "titles": [big]}))
        self.cfg = make_config(self.dir, handbrake={"preset_file": str(PRESET), "preset_name": "My Preset"},
                               languages={"audio": ["eng"], "subtitles": ["eng"], "duplicate_subtitles": "most"})
        calls = []
        real = pipeline.subcheck.line_counts

        def counting(*a, **kw):
            calls.append(a[1].name)
            return real(*a, **kw)
        with mock.patch.object(pipeline.subcheck, "line_counts", counting):
            res = self.rip()
        self.assertEqual(calls, ["All_t00.mkv"])                     # counted once, on the whole title
        self.assertEqual([j.subtitle_tracks for j in res.jobs], [[4], [4], [4]])
        remembered = SessionStore(self.cfg.state_dir).active().track_choices
        self.assertEqual(list(remembered.values()), [{"audio": None, "subtitles": [4]}])
        # the next disc of the show has the same tracks: no counting, same choice
        calls.clear()
        with mock.patch.object(pipeline.subcheck, "line_counts", counting), \
                mock.patch.object(ScriptedUI, "confirm", return_value=True):
            res = self.rip()
        self.assertEqual(calls, [])
        self.assertEqual([j.subtitle_tracks for j in res.jobs], [[4], [4], [4]])
        # season 2 of the same show (same box set): season 1's choice is used, nothing counted
        SessionStore(self.cfg.state_dir).start("Eva", 2)
        with mock.patch.object(pipeline.subcheck, "line_counts", counting), \
                mock.patch.object(ScriptedUI, "confirm", return_value=True):
            res = self.rip()
        self.assertEqual(calls, [])
        self.assertEqual([j.subtitle_tracks for j in res.jobs], [[4], [4], [4]])
        # switched off: counted again
        self.cfg.series.remember_tracks = False
        with mock.patch.object(pipeline.subcheck, "line_counts", counting), \
                mock.patch.object(ScriptedUI, "confirm", return_value=True):
            self.rip()
        self.assertEqual(calls, ["All_t00.mkv"])

    def test_watch_flags_a_failed_cut_instead_of_stopping(self):
        from discrip.watcher import DISC_ERRORS
        self.assertTrue(issubclass(playlist.SplitError, DISC_ERRORS))


# --------------------------------------------------------------------------- TheDiscDB numbering

from discrip.thediscdb import CACHE_VERSION, DbDisc, DbTitle, TheDiscDB, parse_repo_disc  # noqa: E402


def repo_disc(index, episode, names, sep=" / ", hash_="H"):
    return {"ContentHash": hash_, "Name": f"Disc {index}", "Titles": [
        {"Index": 0, "SourceFile": "00002.mpls", "Duration": "0:00:09", "Size": 1, "Item": None},
        {"Index": 2, "SourceFile": "00000.mpls", "Duration": "2:49:10", "Size": 9,
         "Item": {"Title": sep.join(names), "Type": "Episode", "Season": "1", "Episode": episode}}]}


class TheDiscDBNumberingTests(unittest.TestCase):
    def test_episode_ranges_and_names(self):
        titles = parse_repo_disc(repo_disc(1, "1-7", ["Angel Attack", "The Beast", "A Transfer", "Hedgehog's Dilemma",
                                                      "Rei I", "Rei II", "A Human Work"], sep=", "))
        t = titles[1]
        self.assertEqual((t.episode, t.episode_last, t.episode_count), (1, 7, 7))
        self.assertEqual(t.episode_names()[3], "Hedgehog's Dilemma")
        commas = DbTitle(0, "x", 1, 1, "Asuka! / She Said, Don't / Weaving", "Episode", episode=8, episode_last=10)
        self.assertEqual(commas.episode_names(), ["Asuka!", "She Said, Don't", "Weaving"])   # " / " wins
        bad = DbTitle(0, "x", 1, 1, "One, Two", "Episode", episode=8, episode_last=10)
        self.assertEqual(bad.episode_names(), [])                                           # 2 names for 3
        self.assertEqual(parse_repo_disc(repo_disc(1, "5", ["Five"]))[1].episode_count, 1)

    def test_episodes_before_counts_earlier_discs(self):
        with tempfile.TemporaryDirectory() as d:
            fetched = []

            def fetch(url, data, headers, timeout):
                fetched.append(url)
                n = int(url.rsplit("disc", 1)[1][:2])
                if n == 1:
                    return json.dumps(repo_disc(1, "1-7", list("ABCDEFG"), sep=", ")).encode()
                return json.dumps(repo_disc(2, "", list("HIJKLMN"))).encode()   # no numbers: names count
            client = TheDiscDB(Path(d), fetch=fetch)
            disc = DbDisc("H3", "Show", 1995, "Series", "Box", release_slug="box", disc_index=3,
                          titles=[DbTitle(0, "00000.mpls", 1, 1, "x", "Episode", season=1)])
            self.assertEqual(client.episodes_before(disc), 14)
            self.assertEqual(len(fetched), 2)
            self.assertEqual(client.episodes_before(disc), 14)            # remembered: no new requests
            self.assertEqual(len(fetched), 2)
            self.assertIsNone(client.episodes_before(DbDisc("M", "Film", 2000, "Movie")))
            self.assertEqual(client.episodes_before(DbDisc("H1", "Show", 1995, "Series", release_slug="box",
                                                           disc_index=1)), 0)

    def test_old_cache_entries_are_looked_up_again(self):
        def offline(*a):
            raise OSError("offline")
        with tempfile.TemporaryDirectory() as d:
            client = TheDiscDB(Path(d), fetch=offline)
            (Path(d) / "ABC.json").write_text(json.dumps({"found": True, "checked": 0, "disc": DbDisc(
                "ABC", "Show", 1995, "Series").to_json()}))                 # saved by an older DiscRip
            self.assertEqual(client._read_cache("ABC"), (False, None))
            client._write_cache("ABC", DbDisc("ABC", "Show", 1995, "Series"))
            self.assertTrue(client._read_cache("ABC")[0])
            self.assertEqual(json.loads((Path(d) / "ABC.json").read_text())["v"], CACHE_VERSION)


# --------------------------------------------------------------------------- DVD: cut at chapters

class ChapterTests(unittest.TestCase):
    def test_parse_and_choose_cuts(self):
        text = "CHAPTER01=00:00:00.000\nCHAPTER01NAME=x\nCHAPTER02=00:05:00.000\nCHAPTER03=00:23:20.000\n"
        self.assertEqual(playlist.parse_simple_chapters(text), [0.0, 300.0, 1400.0])
        chapters = [0, 300, 1400, 1700, 2800, 3100, 4250, 4500]        # episodes start at 0/1400/2800/4250
        self.assertEqual(playlist.chapter_cuts(chapters, 5600, 4, 900, 5400), [1400, 2800, 4250])
        self.assertIsNone(playlist.chapter_cuts([0, 300, 1700, 3100], 5600, 4, 900, 5400))     # too far off
        self.assertIsNone(playlist.chapter_cuts([0, 1400, 2800, 4200], 5600, 4, 1500, 5400))   # too short

    def test_a_chapter_per_episode_is_cut_at_every_mark_however_uneven(self):
        # Murder Drones: 8 chapters, 8 episodes of 19-29 min; the 29-min pilot is far from 172/8
        starts = [0, 1740, 2880, 4140, 5520, 6840, 8220, 9900]
        self.assertEqual(playlist.chapter_cuts(starts, 11220, 8, 900, 5400), starts[1:])

    def test_chapter_parts_are_estimates(self):
        parts = playlist.chapter_parts(title(2, 5600, "1.mpls", ""), 4)
        self.assertEqual([(p.id, p.start, p.end, p.by_chapters) for p in parts][:2],
                         [(10200, 0.0, 1400.0, True), (10201, 1400.0, 2800.0, True)])
        self.assertIsNone(parts[-1].end)


class FakeDB:
    """TheDiscDB stand-in: this disc holds episodes 8-11 in one title; nothing is fetched."""

    def __init__(self, names):
        self.names = names

    def lookup(self, content_hash, label="", audio=()):
        return DbDisc(content_hash, "Show", 2001, "Series", "Box", "Disc 2", "DVD", source="api",
                      release_slug="box", disc_index=2, titles=[
                          DbTitle(0, "1.mpls", 5600, 1, " / ".join(self.names), "Episode", season=1,
                                  episode=8, episode_last=11)])

    def episodes_before(self, disc):
        return 7


class DvdSplitTests(SplitRipTests):
    """A DVD whose 4 episodes are one title: TheDiscDB says 'episodes 8-11', the chapters say where."""

    def setUp(self):
        super().setUp()
        disc = self.dir / "dvd"
        (disc / "VIDEO_TS").mkdir(parents=True)
        for name in ("VIDEO_TS.IFO", "VTS_01_0.IFO", "VTS_01_1.VOB"):
            (disc / "VIDEO_TS" / name).write_bytes(name.encode() * 64)
        self.source = f"file:{disc}"
        chapters = [0, 300, 1390, 1700, 2810, 3100, 4210, 4500]
        big = {**ep("All", 0, "1.mpls", ""), "duration": hms(5600), "name": "All", "chapters": len(chapters),
               "chapter_times": chapters}
        (self.dir / "disc.json").write_text(json.dumps({"name": "Show", "volume": "SHOW_D2", "type": "DVD disc",
                                                        "titles": [big]}))
        self.cfg = make_config(self.dir, handbrake={"preset_file": str(PRESET), "preset_name": "My Preset"},
                               thediscdb={"enabled": True})
        SessionStore(self.cfg.state_dir).end()
        self.queue = EncodeQueue(self.cfg.state_dir / "queue.json")

    def test_you_say_how_many_episodes(self):
        """No TheDiscDB: one long title is all there is, and you know it holds 4 episodes."""
        self.cfg = make_config(self.dir, handbrake={"preset_file": str(PRESET), "preset_name": "My Preset"})
        SessionStore(self.cfg.state_dir).start("Show", 1)
        opts = pipeline.RipOptions(source=self.source, mode="series", episodes=4)
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, opts, ScriptedUI())
        self.assertEqual([Path(j.dst).name[:13] for j in res.jobs],
                         ["Show - S01E01", "Show - S01E02", "Show - S01E03", "Show - S01E04"])
        cuts = [json.loads(Path(str(p) + ".tracks.json").read_text())["cut"] for p in res.ripped]
        self.assertEqual(cuts, [[0, 1390], [1390, 2810], [2810, 4210], [4210, 5600]])
        # too many for the title: rip what is there
        SessionStore(self.cfg.state_dir).start("Show", 2)
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue,
                                pipeline.RipOptions(source=self.source, mode="series", episodes=40),
                                ScriptedUI(confirm=True))
        self.assertEqual(len(res.jobs), 1)

    def _one_piece_subtitles(self, *more):
        """English tagged but empty, the real English on the track tagged Japanese (+ more languages)."""
        info = json.loads((self.dir / "disc.json").read_text())
        big = info["titles"][0]
        big["streams"] = [["Video", "", "", "V_MPEG2", "Mpeg2", 0, ""],
                          ["Audio", "dan", "Danish", "A_AC3", "DD", 0, "2.0"],
                          ["Subtitles", "eng", "English", "S_VOBSUB", "VobSub", 0, ""],
                          ["Subtitles", "jpn", "Japanese", "S_VOBSUB", "VobSub", 0, ""]]
        big["stream_lines"] = {"2": 3, "3": 1200}
        for code, name in more:
            big["stream_lines"][str(len(big["streams"]))] = 1000
            big["streams"].append(["Subtitles", code, name, "S_VOBSUB", "VobSub", 0, ""])
        (self.dir / "disc.json").write_text(json.dumps(info))
        self.cfg = make_config(self.dir, handbrake={"preset_file": str(PRESET), "preset_name": "My Preset"},
                               languages={"audio": ["dan"], "subtitles": ["dan", "eng"]})
        SessionStore(self.cfg.state_dir).start("Show", 1)

    def _cut_subtitles(self, res):
        return [[(t["lang"], t["lines"]) for t in json.loads(Path(str(p) + ".tracks.json").read_text())["tracks"]
                 if t["type"] == "subtitles"] for p in res.ripped]

    def test_mislabelled_subtitle_is_ripped_and_retagged(self):
        """The track tagged Japanese is ripped although Japanese isn't wanted, and kept as English."""
        self._one_piece_subtitles()
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue,
                                pipeline.RipOptions(source=self.source, mode="series", episodes=4), ScriptedUI())
        self.assertEqual(self._cut_subtitles(res), [[("eng", 1200)]] * 4)

    def test_one_time_extra_language_survives_the_cut(self):
        """German asked for this disc: kept, and not mistaken for the mislabelled English."""
        self._one_piece_subtitles(("ger", "German"))
        opts = pipeline.RipOptions(source=self.source, mode="series", episodes=4, extra_languages=["ger"])
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, opts, ScriptedUI())
        self.assertEqual(self._cut_subtitles(res), [[("eng", 1200), ("ger", 1000)]] * 4)

    def test_you_say_which_japanese_track_is_english(self):
        """Japanese asked for, two tracks tagged Japanese: the counts can't tell, so you are asked."""
        self._one_piece_subtitles(("jpn", "Japanese"))
        asked = []

        class Answer(ScriptedUI):
            def ask_subtitle_language(self, lang, path, candidates):
                asked.append((lang, [(c.lang, c.number, c.sample is not None) for c in candidates]))
                return candidates[0].id
        opts = pipeline.RipOptions(source=self.source, mode="series", episodes=4, extra_languages=["jpn"])
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, opts, Answer())
        self.assertEqual(asked, [("eng", [("jpn", 2, True), ("jpn", 3, True)])])      # asked once, not per episode
        self.assertEqual(self._cut_subtitles(res), [[("eng", 1200), ("jpn", 1000)]] * 4)

    def test_nobody_to_ask_keeps_the_tracks_as_tagged(self):
        self._one_piece_subtitles(("fre", "French"))
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue,
                                pipeline.RipOptions(source=self.source, mode="series", episodes=4), ScriptedUI())
        self.assertEqual(self._cut_subtitles(res), [[("jpn", 1200), ("fre", 1000)]] * 4)

    def _reading(self, text):
        """Subtitle Edit installed: the tracks' text reads as {stream index: language}."""
        from dataclasses import replace
        from tests.helpers import stub_tool
        info = json.loads((self.dir / "disc.json").read_text())
        info["titles"][0]["stream_text"] = text
        (self.dir / "disc.json").write_text(json.dumps(info))
        self.tools = replace(self.tools, subtitleedit=stub_tool("subtitleedit", "fake_subtitleedit.py"))
        no_tess = mock.patch("discrip.vobsub.find_tesseract", return_value=None)     # the stub reads them
        no_tess.start()
        self.addCleanup(no_tess.stop)

    def _never_asked(self):
        test = self

        class NoQuestion(ScriptedUI):
            def ask_subtitle_language(self, lang, path, candidates):
                test.fail("asked although the text said it")
        return NoQuestion()

    def test_text_says_the_japanese_track_is_english(self):
        self._one_piece_subtitles(("fre", "French"))         # two foreign tracks: counts alone can't tell
        self._reading({"3": "eng", "4": "fre"})
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue,
                                pipeline.RipOptions(source=self.source, mode="series", episodes=4), self._never_asked())
        self.assertEqual(self._cut_subtitles(res), [[("eng", 1200)]] * 4)

    def test_text_tells_the_real_japanese_from_the_english(self):
        self._one_piece_subtitles(("jpn", "Japanese"))
        self._reading({"3": "eng", "4": "jpn"})
        opts = pipeline.RipOptions(source=self.source, mode="series", episodes=4, extra_languages=["jpn"])
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, opts, self._never_asked())
        self.assertEqual(self._cut_subtitles(res), [[("eng", 1200), ("jpn", 1000)]] * 4)

    def test_wrong_tag_fixed_even_when_your_track_is_full(self):
        """English is there, and a track tagged German reads as Danish: kept, as Danish."""
        self._one_piece_subtitles(("ger", "German"))
        info = json.loads((self.dir / "disc.json").read_text())
        info["titles"][0]["stream_lines"]["2"] = 1100              # the English track has lines here
        (self.dir / "disc.json").write_text(json.dumps(info))
        self._reading({"2": "eng", "3": "jpn", "4": "dan"})
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue,
                                pipeline.RipOptions(source=self.source, mode="series", episodes=4), self._never_asked())
        self.assertEqual(self._cut_subtitles(res), [[("eng", 1100), ("dan", 1000)]] * 4)

    def test_reading_can_be_turned_off(self):
        from dataclasses import replace
        self._one_piece_subtitles(("fre", "French"))
        self._reading({"3": "eng", "4": "fre"})
        self.cfg = replace(self.cfg, languages=replace(self.cfg.languages, check_subtitle_text=False))
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue,
                                pipeline.RipOptions(source=self.source, mode="series", episodes=4), ScriptedUI())
        self.assertEqual(self._cut_subtitles(res), [[("jpn", 1200), ("fre", 1000)]] * 4)   # nobody asked: as tagged

    def test_own_selection_rule_is_left_alone(self):
        self._one_piece_subtitles(("fre", "French"))
        self.cfg.makemkv.selection_rule = "-sel:all,+sel:video,+sel:audio,+sel:(subtitle&eng)"
        res = pipeline.rip_disc(self.cfg, self.tools, self.queue,
                                pipeline.RipOptions(source=self.source, mode="series", episodes=4), ScriptedUI())
        self.assertEqual([[lang for lang, _ in subs] for subs in self._cut_subtitles(res)], [["eng"]] * 4)

    def rip(self, ui=None, names=("Eight", "Nine", "Ten", "Eleven")):
        return pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(source=self.source),
                                 ui or ScriptedUI(), db_client=FakeDB(list(names)))

    def test_rip_once_cut_and_encode_each_episode(self):
        res = self.rip()
        self.assertEqual([Path(j.dst).name for j in res.jobs],
                         ["Show - S01E08 - Eight.mkv", "Show - S01E09 - Nine.mkv", "Show - S01E10 - Ten.mkv",
                          "Show - S01E11 - Eleven.mkv"])
        cuts = [json.loads(Path(str(p) + ".tracks.json").read_text())["cut"] for p in res.ripped]
        self.assertEqual(cuts, [[0, 1390], [1390, 2810], [2810, 4210], [4210, 5600]])   # on the chapters
        self.assertEqual([j.expected_duration for j in res.jobs], [1390, 1420, 1400, 1390])
        w = EncodeWorker(self.queue, self.cfg, self.tools, exit_when_idle=True)
        w.start()
        w.join(60)
        self.assertTrue(all(self.queue.get(j.id).status == DONE for j in res.jobs))

    def test_known_disc_is_recognised_again(self):
        self.rip()
        with mock.patch.object(ScriptedUI, "confirm", return_value=True):
            res = self.rip()
        self.assertEqual(Path(res.jobs[0].dst).name, "Show - S01E08 - Eight.mkv")

    def test_split_failure_keeps_the_rip(self):
        big = json.loads((self.dir / "disc.json").read_text())
        big["titles"][0]["chapter_times"] = [0, 300, 2000, 3500]          # no chapter near the boundaries
        (self.dir / "disc.json").write_text(json.dumps(big))
        with self.assertRaises(playlist.SplitError) as cm:
            self.rip()
        self.assertIn("don't line up", str(cm.exception))
        self.assertEqual(self.queue.jobs, [])
        self.assertTrue(list((self.dir / "rips").rglob("All_t00.mkv")))


class SplitInReviewTests(unittest.TestCase):
    """'Split in two' in the episode review: a title IMDb counts as two episodes becomes two files."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"DISCRIP_HOME": str(self.dir / "home"),
                                           "FAKE_MAKEMKV_SETTINGS": str(self.dir / "makemkv" / "settings.conf")})
        env.start()
        self.addCleanup(env.stop)
        no_mount = mock.patch("discrip.discid.find_mount_point", return_value=None)
        no_mount.start()
        self.addCleanup(no_mount.stop)
        double = {**ep("Ep D", 41, "4.mpls", "4"), "chapter_times": [0, 300, 700, 1150, 1500, 2000]}
        titles = [ep("Ep A", 21, "1.mpls", "1"), ep("Ep B", 21, "2.mpls", "2"), ep("Ep C", 20, "3.mpls", "3"),
                  double]
        p = self.dir / "disc.json"
        p.write_text(json.dumps({"name": "Show", "volume": "SHOW_D3", "type": "DVD disc", "titles": titles}))
        os.environ["FAKE_MAKEMKV_DISC"] = str(p)
        self.addCleanup(os.environ.pop, "FAKE_MAKEMKV_DISC", None)
        self.cfg = make_config(self.dir, handbrake={"preset_file": str(PRESET), "preset_name": "My Preset"})
        self.tools = toolset()
        self.queue = EncodeQueue(self.cfg.state_dir / "queue.json")
        SessionStore(self.cfg.state_dir).start("Show", 7, first_episode=21)

    def test_split_title_becomes_two_episode_files(self):
        def split_last(plans):
            last = [p for p in plans if p.include and p.kind == "episode"][-1]
            self.assertTrue(series.can_split(last))
            series.split_plan(plans, last)

        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(mode="series"),
                                ScriptedUI(edit=split_last))
        self.assertEqual([Path(j.dst).name[:13] for j in res.jobs],
                         ["Show - S07E21", "Show - S07E22", "Show - S07E23", "Show - S07E24", "Show - S07E25"])
        cuts = [json.loads(Path(str(p) + ".tracks.json").read_text()).get("cut") for p in res.ripped[-2:]]
        self.assertEqual(cuts, [[0, 1150], [1150, 2460]])        # at the mark nearest the middle, however uneven

    def test_steps_after_the_rip_are_shown(self):
        # between the rip's 100% and the cut, the bar says what runs (it looked stuck at 100% before)
        steps = []

        class UI(ScriptedUI):
            def rip_step(self, status):
                steps.append(status)

        def split_last(plans):
            series.split_plan(plans, [p for p in plans if p.include and p.kind == "episode"][-1], 2)

        pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(mode="series"), UI(edit=split_last))
        self.assertTrue(any(s.startswith("Checking the rip of title") and "2 episodes" in s for s in steps), steps)
        self.assertTrue(any("chapter marks" in s for s in steps), steps)
        self.assertTrue(any(s.startswith("Checking part 2 of 2") for s in steps), steps)

    def test_split_title_into_four_episode_files(self):
        def split_last(plans):
            last = [p for p in plans if p.include and p.kind == "episode"][-1]
            self.assertEqual(series.split_most(last), 8)              # one episode per chapter at most
            series.split_plan(plans, last, 4)

        res = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(mode="series"),
                                ScriptedUI(edit=split_last))
        self.assertEqual([Path(j.dst).name[:13] for j in res.jobs],
                         [f"Show - S07E{n}" for n in range(21, 28)])
        cuts = [json.loads(Path(str(p) + ".tracks.json").read_text()).get("cut") for p in res.ripped[-4:]]
        self.assertEqual(cuts, [[0, 700], [700, 1150], [1150, 2000], [2000, 2460]])   # marks nearest even quarters


class SplitPlanTests(unittest.TestCase):
    def plans(self):
        out = []
        for i in range(4):
            t = Title(i, {AP_DURATION: "0:41:00" if i == 1 else "0:21:00", AP_SOURCE_FILE: f"{i}.mpls"})
            t.attrs[8] = "6"                               # chapters
            out.append(series.EpisodePlan(t, True, 7, 21 + i))
        return out

    def test_later_episodes_move_up_and_undo_puts_them_back(self):
        plans = self.plans()
        double = plans[1]
        pieces = series.split_plan(plans, double)
        self.assertEqual([p.episode for p in plans], [21, 22, 23, 24, 25])
        self.assertTrue(all(isinstance(p.title, playlist.TitlePart) and p.title.by_you for p in pieces))
        self.assertFalse(series.can_split(pieces[0]))
        series.undo_split(plans, pieces[1])
        self.assertEqual([p.episode for p in plans], [21, 22, 23, 24])
        self.assertIs(plans[1], double)

    def test_a_title_numbered_as_both_keeps_the_others(self):
        plans = self.plans()
        plans[1].episode_last = 23
        for p in plans[2:]:
            p.episode += 1
        series.split_plan(plans, plans[1])
        self.assertEqual([p.episode for p in plans], [21, 22, 23, 24, 25])

    def test_split_into_four_and_back(self):
        plans = self.plans()
        pieces = series.split_plan(plans, plans[1], 4)
        self.assertEqual([p.episode for p in plans], [21, 22, 23, 24, 25, 26, 27])
        self.assertEqual([p.title.index for p in pieces], [0, 1, 2, 3])
        series.undo_split(plans, pieces[2])
        self.assertEqual([p.episode for p in plans], [21, 22, 23, 24])

    def test_how_many_parts(self):
        plans = self.plans()
        self.assertTrue(series.can_split(plans[1], 6))
        self.assertFalse(series.can_split(plans[1], 7))             # more cuts than chapter marks
        self.assertFalse(series.can_split(plans[1], 11))            # at most 10
        plans[1].title.attrs[8] = "40"
        self.assertEqual(series.split_most(plans[1]), 10)

    def test_cut_at_the_mark_nearest_the_middle(self):
        self.assertEqual(playlist.nearest_cuts([0, 300, 700, 1150, 1500, 2000], 2460, 2), [1150])
        self.assertIsNone(playlist.nearest_cuts([0], 2460, 2))
