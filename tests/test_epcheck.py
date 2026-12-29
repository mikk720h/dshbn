"""Which episode a file really is, by its subtitles and TMDB's episode summaries."""

import tempfile
import unittest
from pathlib import Path

from discrip import epcheck, vobsub

SUMMARIES = {
    1: "Pilot\nTed meets Robin at the bar and falls for her.",
    2: "Purple Giraffe\nTed keeps throwing parties so Robin will come; Lily paints a giraffe.",
    3: "Sweet Taste of Liberty\nBarney takes Ted to Philadelphia to see the Liberty Bell.",
    4: "The Slutty Pumpkin\nTed waits on the roof at the Halloween party for the girl in the pumpkin costume.",
    5: "The Duel\nLily moves into the apartment; Ted and Marshall fight with swords over who keeps the apartment.",
}
FILLER = "Ted Robin Marshall Lily Barney bar " * 30


def sub(*words, times=6):
    return FILLER + " ".join(w for w in words for _ in range(times))


class EpisodeCheckTests(unittest.TestCase):
    def test_episode_number_from_file_name(self):
        self.assertEqual(epcheck.episode_of(Path("S1.E6 ∙ The Slutty Pumpkin.mp4")), (1, 6))
        self.assertEqual(epcheck.episode_of(Path("Matador - S01E03 - Title.mkv")), (1, 3))
        self.assertIsNone(epcheck.episode_of(Path("Alien (1979).mkv")))

    def test_words_glued_together_are_found(self):
        sp = epcheck.Spoken("en sexet græskardragt og et græskar")
        self.assertEqual(sp.count("græskar"), 2)

    def check(self, texts, background=()):
        files = [Path(f"S1.E{n} ∙ x.mkv") for n in texts]
        read = {**{f: t for f, t in zip(files, texts.values())},
                **{Path(f"S1.E{90 + i} ∙ bg.mkv"): t for i, t in enumerate(background)}}
        return epcheck.check_files(files, SUMMARIES, read.__getitem__,
                                   background=[Path(f"S1.E{90 + i} ∙ bg.mkv") for i in range(len(background))])

    def test_right_episodes_are_confirmed_and_a_swap_is_found(self):
        vs = self.check({3: sub("philadelphia", "liberty"), 4: sub("halloween", "pumpkin"),
                         5: sub("giraffe", "parties"), 2: sub("apartment", "swords")},
                        background=[sub("pilot"), FILLER])
        by = {v.episode: v for v in vs}
        self.assertEqual(by[3].result, epcheck.CONFIRMED)
        self.assertEqual(by[4].result, epcheck.CONFIRMED)
        self.assertEqual((by[5].result, by[5].best), (epcheck.OTHER, 2))
        self.assertEqual((by[2].result, by[2].best), (epcheck.OTHER, 5))
        self.assertEqual([[v.episode for v in ring] for ring in epcheck.fixes(vs)], [[2, 5]])
        self.assertIn("looks more like E2", by[5].text({"2": "Purple Giraffe"}))

    def test_one_mention_is_not_enough(self):
        vs = self.check({4: sub("halloween", times=1), 3: FILLER, 2: FILLER}, background=[FILLER])
        self.assertEqual(vs[0].result, epcheck.UNSURE)

    def test_no_subtitles_is_said_so(self):
        vs = self.check({4: "", 3: FILLER})
        self.assertEqual(vs[0].result, epcheck.UNREAD)
        self.assertIn("couldn't be read", vs[0].text())

    def test_swap_names_swaps_the_files(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "S1.E7 ∙ Matchmaker.mp4", Path(d) / "S1.E8 ∙ The Duel.mp4"
            a.write_text("duel")
            b.write_text("matchmaker")
            epcheck.swap_names(None, a, b)
            self.assertEqual((a.read_text(), b.read_text()), ("matchmaker", "duel"))


class QueueCase(unittest.TestCase):
    def setUp(self):
        from discrip.jobqueue import EncodeQueue, Job
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.q = EncodeQueue(self.dir / "queue.json")
        self.a = self.q.add(Job(src=str(self.dir / "t6.mkv"), dst=str(self.dir / "S1.E7 ∙ Matchmaker.mp4"),
                                preset_file="", preset_name="", label="Show S01E07 Matchmaker", kind="episode",
                                disc_key="HASH"))
        self.b = self.q.add(Job(src=str(self.dir / "t7.mkv"), dst=str(self.dir / "S1.E8 ∙ The Duel.mp4"),
                                preset_file="", preset_name="", label="Show S01E08 The Duel", kind="episode",
                                disc_key="HASH"))

    def tearDown(self):
        self.tmp.cleanup()


class SwapTests(QueueCase):
    def test_not_yet_encoded_just_swap_names(self):
        epcheck.swap_jobs(self.q, self.a, self.b)
        self.assertEqual((Path(self.a.dst).name, self.a.label), ("S1.E8 ∙ The Duel.mp4", "Show S01E08 The Duel"))
        self.assertEqual(Path(self.b.dst).name, "S1.E7 ∙ Matchmaker.mp4")
        self.assertEqual(self.a.src, str(self.dir / "t6.mkv"))       # the ripped file stays with its job

    def test_one_encoded_is_renamed(self):
        from discrip.jobqueue import DONE
        Path(self.a.dst).write_text("duel")
        self.q.update(self.a, status=DONE)
        epcheck.swap_jobs(self.q, self.a, self.b)
        self.assertEqual((self.dir / "S1.E8 ∙ The Duel.mp4").read_text(), "duel")
        self.assertFalse((self.dir / "S1.E7 ∙ Matchmaker.mp4").exists())
        self.assertEqual(Path(self.b.dst).name, "S1.E7 ∙ Matchmaker.mp4")

    def test_one_being_encoded_changes_nothing(self):
        from discrip.jobqueue import RUNNING
        self.q.update(self.b, status=RUNNING)
        with self.assertRaises(OSError):
            epcheck.swap_jobs(self.q, self.a, self.b)
        self.assertEqual(Path(self.a.dst).name, "S1.E7 ∙ Matchmaker.mp4")

    def test_after_rip_swaps_by_itself(self):
        from types import SimpleNamespace as NS
        from unittest import mock
        va = epcheck.Verdict(Path(self.a.dst), 7, epcheck.OTHER, 8)
        vb = epcheck.Verdict(Path(self.b.dst), 8, epcheck.OTHER, 7)
        cfg = NS(behavior=NS(check_episodes=True), tmdb=NS(api_key="k"), state_dir=self.dir)
        with mock.patch.object(epcheck, "check", return_value=([va, vb], {})), \
                mock.patch("discrip.vobsub.find_tesseract", return_value=Path("tesseract.exe")):
            epcheck.after_rip(cfg, NS(mkvmerge=None), self.q, "HASH")
        self.assertEqual(Path(self.a.dst).name, "S1.E8 ∙ The Duel.mp4")
        self.assertEqual(Path(self.b.dst).name, "S1.E7 ∙ Matchmaker.mp4")

    def test_a_done_episode_is_read_from_its_own_file_not_a_later_rip_with_its_old_name(self):
        # The Tudors S2 disc 2: E5's ripped file was deleted after its encode, and E7's got the same name
        from types import SimpleNamespace as NS
        from unittest import mock
        from discrip.jobqueue import DONE, RUNNING
        Path(self.a.dst).write_text("the encoded episode")
        Path(self.b.src).write_text("the next rip")
        self.q.update(self.a, src=self.b.src, status=DONE, delete_raw=True)
        self.q.update(self.b, status=RUNNING)
        cfg = NS(behavior=NS(check_episodes=True), tmdb=NS(api_key="k"), state_dir=self.dir)
        with mock.patch.object(epcheck, "check", return_value=([], {})) as check, \
                mock.patch("discrip.vobsub.find_tesseract", return_value=Path("tesseract.exe")):
            epcheck.after_rip(cfg, NS(mkvmerge=None), self.q, "HASH")
        self.assertEqual(check.call_args.kwargs["sources"], {Path(self.b.dst): Path(self.b.src)})


class ActTests(QueueCase):
    """What is done with the check's answer."""

    def setUp(self):
        super().setUp()
        from types import SimpleNamespace as NS
        self.cfg = NS(behavior=NS(check_episodes=True), tmdb=NS(api_key="k"), state_dir=self.dir)
        self.first = Path(self.a.dst), Path(self.b.dst)

    def ring(self, result):
        return [epcheck.Verdict(self.first[0], 7, result, 8, ["duel"]),
                epcheck.Verdict(self.first[1], 8, result, 7, ["matchmaker"])]

    def names(self):
        return Path(self.a.dst), Path(self.b.dst)

    def test_a_sure_mix_up_is_put_right_and_can_be_undone_for_good(self):
        from discrip.jobqueue import DONE, EncodeQueue
        for j, holds in ((self.a, "duel"), (self.b, "matchmaker")):
            Path(j.dst).write_text(holds)
            self.q.update(j, status=DONE, flag=epcheck.LOOKS + "E8; something else")
        Path(self.first[0]).with_suffix(".da.srt").write_text("duel subs")
        self.assertTrue(epcheck.act_on(self.cfg, self.q, self.ring(epcheck.OTHER), {}))
        self.assertEqual(self.names(), self.first[::-1])
        self.assertEqual(self.first[1].read_text(), "duel")
        self.assertEqual(self.first[1].with_suffix(".da.srt").read_text(), "duel subs")
        self.assertEqual(self.a.flag, "something else")
        q = EncodeQueue(self.dir / "queue.json")                       # remembered after a restart
        self.assertTrue(epcheck.can_undo_swap(q, q.get(self.a.id)))
        epcheck.undo_swap(self.q, self.b)
        self.assertEqual((self.names(), self.first[0].read_text()), (self.first, "duel"))
        epcheck.act_on(self.cfg, self.q, self.ring(epcheck.OTHER), {})  # it isn't done again
        self.assertEqual((self.names(), self.a.ask_with), (self.first, []))
        self.assertFalse(epcheck.can_undo_swap(self.q, self.a))

    def test_a_running_encode_is_waited_for(self):
        from unittest import mock
        from discrip.jobqueue import DONE, RUNNING
        Path(self.a.dst).write_text("duel")
        self.q.update(self.a, status=DONE)
        self.q.update(self.b, status=RUNNING)

        def encoded(_seconds):
            self.assertEqual(self.names(), self.first)
            Path(self.b.dst).write_text("matchmaker")
            self.q.update(self.b, status=DONE)
        with mock.patch.object(epcheck.time, "sleep", side_effect=encoded):
            self.assertTrue(epcheck.act_on(self.cfg, self.q, self.ring(epcheck.OTHER), {}))
        self.assertEqual((self.names(), self.first[0].read_text()), (self.first[::-1], "matchmaker"))

    def test_names_you_gave_are_left_alone(self):
        self.q.update(self.a, renamed=["x", "y", self.a.dst])
        epcheck.act_on(self.cfg, self.q, self.ring(epcheck.OTHER), {})
        self.assertEqual((self.names(), self.a.flag), (self.first, ""))

    def test_what_only_leans_that_way_is_asked_once(self):
        epcheck.act_on(self.cfg, self.q, self.ring(epcheck.LEANS), {})
        self.assertEqual((self.names(), self.a.ask_with), (self.first, [self.a.id, self.b.id]))
        self.assertIn("mixed up with E8 (duel)", self.a.flag)
        epcheck.answer(self.q, self.a, swap=False)
        self.assertEqual((self.names(), self.a.flag, self.b.ask_with), (self.first, "", []))
        epcheck.act_on(self.cfg, self.q, self.ring(epcheck.LEANS), {})
        self.assertEqual(self.a.ask_with, [])

    def test_yes_to_the_question_changes_the_names(self):
        epcheck.act_on(self.cfg, self.q, self.ring(epcheck.LEANS), {})
        epcheck.answer(self.q, self.b, swap=True)
        self.assertEqual((self.names(), self.a.flag), (self.first[::-1], ""))

    def test_an_old_wrong_warning_goes_when_discrip_starts(self):
        from types import SimpleNamespace as NS
        from unittest import mock
        from discrip.jobqueue import DONE
        Path(self.a.dst).write_text("matchmaker")
        self.q.update(self.a, status=DONE, flag=epcheck.LOOKS + "E8 The Duel (said in it: duel)")
        right = [epcheck.Verdict(self.first[0], 7, epcheck.UNSURE, None)]
        with mock.patch.object(epcheck, "check", return_value=(right, {})) as check, \
                mock.patch("discrip.vobsub.find_tesseract", return_value=Path("tesseract.exe")):
            epcheck.catch_up(self.cfg, NS(mkvmerge=None), self.q)
            epcheck.catch_up(self.cfg, NS(mkvmerge=None), self.q)
        self.assertEqual((self.a.flag, self.a.names_due, check.call_count), ("", False, 1))

    def test_a_check_that_failed_is_done_again(self):
        from types import SimpleNamespace as NS
        from unittest import mock
        Path(self.a.src).write_text("rip")
        with mock.patch.object(epcheck, "check", side_effect=ValueError("TMDB is down")) as check, \
                mock.patch("discrip.vobsub.find_tesseract", return_value=Path("tesseract.exe")):
            epcheck.after_rip(self.cfg, NS(mkvmerge=None), self.q, "HASH")
            self.assertTrue(self.a.names_due)
            epcheck.catch_up(self.cfg, NS(mkvmerge=None), self.q)
        self.assertEqual(check.call_count, 2)


class RotationTests(unittest.TestCase):
    def other(self, ep, best, name=None):
        return epcheck.Verdict(Path(name or f"S4.E{ep} ∙ x.mp4"), ep, epcheck.OTHER, best)

    def test_three_files_that_each_hold_the_next_are_moved_round(self):
        a, b, c = self.other(13, 14), self.other(14, 15), self.other(15, 13)
        rings = epcheck.fixes([b, c, a, self.other(16, 9)])
        self.assertEqual([[v.episode for v in r] for r in rings], [[13, 14, 15]])

    def test_a_ring_with_two_unsure_ones_is_left_alone(self):
        a = self.other(13, 14)
        b = epcheck.Verdict(Path("b"), 14, epcheck.UNSURE, 15)
        c = epcheck.Verdict(Path("c"), 15, epcheck.UNSURE, 13)
        self.assertEqual(epcheck.fixes([a, b, c]), [])

    def test_rotate_jobs_gives_each_the_next_ones_name(self):
        from discrip.jobqueue import DONE, EncodeQueue, Job
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            q = EncodeQueue(d / "queue.json")
            jobs = []
            for ep, holds in ((13, "E14"), (14, "E15"), (15, "E13")):
                dst = d / f"S4.E{ep}.mp4"
                dst.write_text(holds)
                jobs.append(q.add(Job(src="", dst=str(dst), preset_file="", preset_name="", kind="episode",
                                      label=f"S04E{ep}", status=DONE)))
            epcheck.rotate_jobs(q, list(jobs))
            for ep in (13, 14, 15):
                self.assertEqual((d / f"S4.E{ep}.mp4").read_text(), f"E{ep}")
            self.assertEqual([j.label for j in jobs], ["S04E14", "S04E15", "S04E13"])


def _spu() -> bytes:
    """A 4x2 subtitle picture, every pixel colour 1 (white in the palette)."""
    pixels = bytes([0x11, 0x11])                       # one line per field: 4 pixels of colour 1
    ctrl = 4 + len(pixels)
    seq = (bytes([0, 0]) + ctrl.to_bytes(2, "big") + bytes([0x01, 0x03, 0x22, 0x30, 0x04, 0xFF, 0xF0,
           0x05, 0x00, 0x00, 0x03, 0x00, 0x00, 0x01, 0x06]) + (4).to_bytes(2, "big") + (5).to_bytes(2, "big")
           + bytes([0xFF]))
    body = pixels + seq
    return (4 + len(body)).to_bytes(2, "big") + ctrl.to_bytes(2, "big") + body


class VobSubTests(unittest.TestCase):
    def test_a_picture_is_decoded_from_the_program_stream(self):
        spu = _spu()
        pes_body = bytes([0x81, 0x80, 0x05]) + bytes(5) + bytes([0x20]) + spu
        pack = (b"\x00\x00\x01\xba" + bytes([0x44]) + bytes(8) + bytes([0xF8])
                + b"\x00\x00\x01\xbd" + len(pes_body).to_bytes(2, "big") + pes_body)
        with tempfile.TemporaryDirectory() as d:
            idx, s = Path(d) / "t.idx", Path(d) / "t.sub"
            idx.write_text("palette: 000000, 808080, 101010, fdfdfd\ntimestamp: 00:00:14:480, filepos: 000000000\n")
            s.write_bytes(pack)
            pics = vobsub.pictures(idx, s)
        self.assertEqual(len(pics), 1)
        self.assertAlmostEqual(pics[0].start, 14.48)
        self.assertEqual(set(pics[0].pixels), {0})     # all text

    def test_a_blu_ray_picture_keeps_the_letters_not_their_edge(self):
        from tests.stubs.pgs import picture_sup
        px = bytes([0, 0, 0, 0, 0,
                    2, 2, 2, 2, 0,
                    2, 1, 1, 2, 0])                    # 1 = white letter, 2 = its black edge
        got = vobsub.sup_pictures(picture_sup(5, 3, px, {1: 235, 2: 16}, 3.5))
        self.assertEqual([(p.start, p.width, p.height, p.pixels) for p in got],
                         [(3.5, 5, 1, bytes([255, 0, 0, 255, 255]))])

    def test_the_length_of_an_mp4(self):
        box = lambda kind, body: (8 + len(body)).to_bytes(4, "big") + kind + body    # noqa: E731
        mvhd = bytes(12) + (1000).to_bytes(4, "big") + (3063400).to_bytes(4, "big") + bytes(80)
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "S2.E4.mp4"
            f.write_bytes(box(b"ftyp", b"isom") + box(b"mdat", bytes(50)) + box(b"moov", box(b"mvhd", mvhd)))
            self.assertEqual(epcheck.file_length(None, f), 3063)
            f.write_bytes(b"not a video")
            self.assertEqual(epcheck.file_length(None, f), 0)

    def test_idx_palette_and_times(self):
        pal, entries = vobsub.parse_idx("palette: ff0000, 00ff00\ntimestamp: 01:02:03:004, filepos: 00001800\n")
        self.assertEqual(pal[:2], [(255, 0, 0), (0, 255, 0)])
        self.assertEqual(len(pal), 16)
        self.assertEqual(entries, [(3723.004, 0x1800)])


class RenamedFolderTests(unittest.TestCase):
    """Folders named like "My Name Is Earl (2005) [tmdbid-2317]"."""

    def test_the_show_is_found_from_the_folder(self):
        from unittest import mock
        from discrip import series
        from tests.helpers import make_config
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d), tmdb={"api_key": "k"})
            folder = Path(d) / "tv" / "My Name Is Earl (2005) [tmdbid-2317]"
            with mock.patch.object(series, "tmdb_search", side_effect=AssertionError("the id is in the name")):
                self.assertEqual(epcheck.find_season(cfg, folder, 4).tmdb_id, 2317)
            store = series.SessionStore(cfg.state_dir)
            s = store.start("My Name Is Earl", 4)
            s.tmdb_id, s.episode_titles = 2317, {"1": "The Magic Hour"}
            store.save(s)
            self.assertEqual(epcheck.find_season(cfg, folder, 4).titles, {"1": "The Magic Hour"})
            only_year = folder.with_name("My Name Is Earl (2005)")
            self.assertEqual(epcheck.find_season(cfg, only_year, 4).titles, {"1": "The Magic Hour"})
            with mock.patch.object(series, "tmdb_search", return_value={"id": 4607}) as search:
                epcheck.find_season(cfg, folder.with_name("Lost (2004)"), 1)
            self.assertEqual(search.call_args[0][2:4], ("Lost", 2004))

    def test_a_finished_entry_finds_its_renamed_folder(self):
        from discrip.jobqueue import DONE, PENDING, EncodeQueue, Job, find_moved
        with tempfile.TemporaryDirectory() as d:
            tv = Path(d) / "tv"
            queue = EncodeQueue(Path(d) / "queue.json")
            job = lambda name, status=DONE: queue.add(Job(src="x", dst=str(tv / name), preset_file="p",   # noqa: E731
                                                          preset_name="n", status=status))
            new = tv / "My Name Is Earl (2005) [tmdbid-2317]"
            (new / "Season 04").mkdir(parents=True)
            for f in ("S4.E1.mkv", "Season 04/S4.E2.mkv"):
                (new / f).write_bytes(b"x")
            for f in ("S4.E1.mkv", "Season 04/S4.E2.mkv"):
                j = job(f"My name is Earl/{f}")
                self.assertTrue(find_moved(queue, j))
                self.assertEqual(Path(j.dst), new / f)
                self.assertTrue(find_moved(queue, j))
            for j in (job("My Name Is Earl/S4.E9.mkv"), job("My Name Is Earl (1999)/S4.E1.mkv"),
                      job("Earl/S4.E1.mkv"), job("My Name Is Earl/S4.E1.mkv", PENDING)):
                was = j.dst
                self.assertFalse(find_moved(queue, j))
                self.assertEqual(j.dst, was)
            twin = tv / "My Name Is Earl (2030)"                    # two that fit: not guessed
            twin.mkdir()
            (twin / "S4.E1.mkv").write_bytes(b"x")
            self.assertFalse(find_moved(queue, job("My Name Is Earl/S4.E1.mkv")))


if __name__ == "__main__":
    unittest.main()
