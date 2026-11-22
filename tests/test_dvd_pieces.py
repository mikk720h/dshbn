"""DVD episodes cut from a play-all: tracks a piece loses, empty subtitle tracks, a failed piece."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import pipeline, playlist, tracks
from discrip.verify import Track, VerifyError


def file_tracks(audio, subs):
    return [Track("video", "")] + [Track("audio", a) for a in audio] + [Track("subtitle", s) for s in subs]


class TailTrackTests(unittest.TestCase):
    def choice(self):
        # One Piece: audio eng 5.1, eng stereo, jpn, eng commentary; keep 1 (eng 5.1) and 3 (jpn)
        return tracks.TrackChoice(audio=[1, 3], expected={"audio": ["eng", "eng", "jpn", "eng"],
                                                          "subtitle": ["eng", "jpn"]})

    def test_piece_without_the_last_track_keeps_the_choice(self):
        c = tracks.check_against_file(self.choice(), file_tracks(["eng", "eng", "jpn"], ["eng", "jpn"]))
        self.assertEqual(c.audio, [1, 3])

    def test_chosen_track_missing_keeps_everything(self):
        c = self.choice()
        c.audio = [1, 4]                      # the commentary was chosen, and it's the missing one
        c = tracks.check_against_file(c, file_tracks(["eng", "eng", "jpn"], ["eng", "jpn"]))
        self.assertIsNone(c)

    def test_other_order_keeps_everything(self):
        c = tracks.check_against_file(self.choice(), file_tracks(["eng", "jpn", "eng"], ["eng", "jpn"]))
        self.assertIsNone(c)


class EmptySubtitleTests(unittest.TestCase):
    def test_empty_track_dropped_full_one_kept(self):
        # the disc's "English" track: 1 picture; its "Japanese" track: 299 (the real English subtitles)
        c = tracks.drop_empty_subtitles(None, {1: 1, 2: 299})
        self.assertEqual(c.subtitles, [2])
        self.assertIsNone(c.audio)

    def test_choice_keeps_its_audio(self):
        c = tracks.drop_empty_subtitles(tracks.TrackChoice(audio=[1, 3]), {1: 1, 2: 299})
        self.assertEqual((c.audio, c.subtitles), ([1, 3], [2]))

    def test_never_drops_every_track(self):
        self.assertIsNone(tracks.drop_empty_subtitles(None, {1: 1, 2: 0}))
        self.assertIsNone(tracks.drop_empty_subtitles(None, {1: 400, 2: 299}))
        self.assertIsNone(tracks.drop_empty_subtitles(None, None))

    def test_only_kept_tracks_count(self):
        c = tracks.TrackChoice(subtitles=[2])
        self.assertIs(tracks.drop_empty_subtitles(c, {1: 1, 2: 299}), c)
        self.assertEqual(c.subtitles, [2])


class WholeRipKeptTests(unittest.TestCase):
    def test_whole_rip_kept_when_a_piece_fails_and_deleted_when_all_pass(self):
        with tempfile.TemporaryDirectory() as d:
            raw = Path(d)
            whole = raw / "title.mkv"
            whole.write_bytes(b"x")
            parent = SimpleNamespace(id=0, source_file="", duration=3000)
            pieces = [playlist.TitlePart(10000 + i, {}, [], parent_id=0, index=i, start=i * 1500.0,
                                         end=None if i else 1500.0, clip=f"ep{i + 1}") for i in range(2)]
            todo = [SimpleNamespace(title=p) for p in pieces]
            files = {p.id: raw / f"title-ep{p.index + 1}.mkv" for p in pieces}
            for f in files.values():
                f.write_bytes(b"y")
            sc = SimpleNamespace(info=SimpleNamespace(title=lambda tid: parent), kind="bluray")
            cfg = SimpleNamespace(languages=None, makemkv=SimpleNamespace(min_length_seconds=0))
            tools = SimpleNamespace(mkvmerge=None, ffprobe=None)
            ui = SimpleNamespace(cancelled=lambda: False, rip_eta=lambda s: None,
                                 rip_progress=lambda f, s: None)

            def verify(path, *a, **k):
                if path.name == "title-ep2.mkv" and fail[0]:
                    raise VerifyError("piece 2: length is 8860 s but the title is 1485 s")
                return None

            for fail in ([True], [False]):
                whole.write_bytes(b"x")
                cut = {}
                with mock.patch.object(pipeline, "_rip_with_retry", return_value=whole), \
                        mock.patch.object(pipeline, "verify_probe", side_effect=verify), \
                        mock.patch.object(pipeline.makemkv, "log_track_plan"), \
                        mock.patch.object(pipeline.playlist, "split_title", return_value=dict(files)):
                    pipeline._rip_piece(cfg, tools, sc, pieces[0], todo, raw, [], ui, None, cut)
                    self.assertTrue(whole.exists())               # one piece still to check
                    if fail[0]:
                        with self.assertRaises(VerifyError):
                            pipeline._rip_piece(cfg, tools, sc, pieces[1], todo, raw, [], ui, None, cut)
                        self.assertTrue(whole.exists())           # kept: cut it again without re-ripping
                    else:
                        pipeline._rip_piece(cfg, tools, sc, pieces[1], todo, raw, [], ui, None, cut)
                        self.assertFalse(whole.exists())          # every piece checked: deleted


if __name__ == "__main__":
    unittest.main()
