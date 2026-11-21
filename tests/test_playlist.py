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

    def rip(self):
        return pipeline.rip_disc(self.cfg, self.tools, self.queue,
                                 pipeline.RipOptions(source=self.source, mode="series"), ScriptedUI())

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
