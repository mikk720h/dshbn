import struct
import tempfile
import unittest
from pathlib import Path

from discrip import dvdifo, robot, series
from discrip.config import SeriesConfig


def _bcd(n):
    return ((n // 10) << 4) | (n % 10)


def ifo(chains, room=0):
    """A VTS IFO with these programme chains, each a list of cell lengths in seconds."""
    b = bytearray(2048 * 4)
    struct.pack_into(">I", b, 0xCC, 1)                   # PGCIT in sector 1
    pgcit = 2048
    struct.pack_into(">H", b, pgcit, len(chains))
    at = 8 + 8 * len(chains)
    for i, cells in enumerate(chains):
        struct.pack_into(">II", b, pgcit + 8 + i * 8, 0, at)
        p = pgcit + at
        b[p + 3] = len(cells)
        struct.pack_into(">H", b, p + 0xE8, 0xEC)
        for c, s in enumerate(cells):
            o = p + 0xEC + c * 24 + 4
            b[o:o + 4] = bytes([_bcd(s // 3600), _bcd(s // 60 % 60), _bcd(s % 60), 0xC0])
        at += 0xEC + 24 * len(cells) + room
    return bytes(b)


def scan(lengths, names):
    """MakeMKV info lines: titles of these lengths, added as these "#1/4" names."""
    lines = []
    for tid, (s, name) in enumerate(zip(lengths, names)):
        lines.append(f'MSG:3028,0,3,"Title #{name} was added (1 cell(s), 0:00:00)","x","{name}"')
        lines.append(f'TINFO:{tid},9,0,"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"')
    return robot.parse_info(lines)


class CutShortTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "VIDEO_TS").mkdir()
        # HIMYM S4 disc 2: the fifth chain is one episode in two cells (5:29 + 15:13)
        (self.root / "VIDEO_TS" / "VTS_01_0.IFO").write_bytes(
            ifo([[1244], [1213], [1234], [1232], [329, 913], [1221], [1243], [1239], [10]]))

    def tearDown(self):
        self.tmp.cleanup()

    def info(self):
        return scan([1244, 1213, 1234, 1232, 329, 1221, 1243, 1239, 10],
                    ["1"] + [f"1/{k}" for k in range(1, 9)])

    def test_the_programmes_cells_are_read(self):
        chains = dvdifo.programmes((self.root / "VIDEO_TS" / "VTS_01_0.IFO").read_bytes())
        self.assertEqual(chains[4], [329, 913])

    def test_a_title_that_is_only_the_first_cell_gets_its_full_length(self):
        info = self.info()
        marked = dvdifo.mark_cut_short(info, self.root)
        self.assertEqual([t.id for t in marked], [4])
        self.assertEqual(dvdifo.full_length(info.title(4)), 1242)
        self.assertEqual(dvdifo.full_length(info.title(0)), 1244)
        self.assertIn("only the first 5:29 of this 20:42 episode", dvdifo.flag(info.title(4)))
        self.assertEqual(dvdifo.flag(info.title(0)), "")

    def test_the_cut_short_episode_keeps_its_number(self):
        info = self.info()
        dvdifo.mark_cut_short(info, self.root)
        plans, _ = series._plan_titles(info, SeriesConfig(), 4, 9, None)
        eps = {p.title.id: p.episode for p in plans if p.include and p.kind == "episode"}
        self.assertEqual(eps, {0: 9, 1: 10, 2: 11, 3: 12, 4: 13, 5: 14, 6: 15, 7: 16})

    def test_the_length_checks_go_by_the_full_length(self):
        # HIMYM S4 disc 3: the 5:23 title was planned as an episode, then dropped by the TMDB walk
        info = self.info()
        dvdifo.mark_cut_short(info, self.root)
        plans, _ = series._plan_titles(info, SeriesConfig(), 4, 9, None)
        dropped = series.drop_non_episodes(plans, [23] * 24)
        self.assertNotIn(4, [p.title.id for p in dropped])
        eps = {p.title.id: p.episode for p in plans if p.include and p.kind == "episode"}
        self.assertEqual(eps[4], 13)
        self.assertEqual(series.check_lengths(plans), [])

    def _plans(self, lengths, names):
        info = scan(lengths, names)
        dvdifo.mark_cut_short(info, self.root)
        plans, _ = series._plan_titles(info, SeriesConfig(), 4, 17, None)
        by_id = {p.title.id: p for p in plans}
        return plans, by_id

    def test_one_episode_no_when_one_half_is_a_cut_short_episode(self):
        # HIMYM S4 disc 3: title 4 (5:23 of a 20:23 episode) and title 12 (a 15:23 extra in title set 2)
        (self.root / "VIDEO_TS" / "VTS_01_0.IFO").write_bytes(
            ifo([[1239], [1238], [1227], [1244], [323, 900], [1243], [1244], [1244]]))
        plans, p = self._plans([1239, 1238, 1227, 1244, 323, 1243, 1244, 1244, 923],
                               ["1"] + [f"1/{k}" for k in range(1, 8)] + ["2"])
        yes, why = series.one_episode(p[4], p[8], plans, [23] * 24)
        self.assertFalse(yes)
        self.assertIn("already a whole episode of 20:23", why)

    def test_one_episode_yes_for_two_halves(self):
        (self.root / "VIDEO_TS" / "VTS_01_0.IFO").write_bytes(ifo([[1300]] * 4 + [[500], [700]]))
        plans, p = self._plans([1300] * 4 + [500, 700], ["1", "1/1", "1/2", "1/3", "1/4", "1/5"])
        yes, why = series.one_episode(p[4], p[5], plans, [21] * 22)
        self.assertTrue(yes)
        self.assertIn("are 20:00 together", why)

    def test_one_episode_no_when_one_alone_is_an_episode(self):
        (self.root / "VIDEO_TS" / "VTS_01_0.IFO").write_bytes(ifo([[1240]] * 5 + [[300]]))
        plans, p = self._plans([1240] * 5 + [300], ["1", "1/1", "1/2", "1/3", "1/4", "1/5"])
        yes, why = series.one_episode(p[3], p[4], plans, [])
        self.assertFalse(yes)
        self.assertIn("alone is an episode's length", why)

    def test_without_the_disc_nothing_is_marked(self):
        info = self.info()
        self.assertEqual(dvdifo.mark_cut_short(info, None), [])
        self.assertEqual(dvdifo.mark_cut_short(info, self.root / "nothing"), [])

    def test_a_short_title_that_is_its_whole_programme_stays_short(self):
        (self.root / "VIDEO_TS" / "VTS_01_0.IFO").write_bytes(ifo([[1244], [329]]))
        info = scan([1244, 329], ["1", "1/1"])
        self.assertEqual(dvdifo.mark_cut_short(info, self.root), [])

    def test_a_title_that_doesnt_match_the_cells_is_left_alone(self):
        (self.root / "VIDEO_TS" / "VTS_01_0.IFO").write_bytes(ifo([[1244], [329, 913]]))
        info = scan([1244, 500], ["1", "1/1"])
        self.assertEqual(dvdifo.mark_cut_short(info, self.root), [])

    def test_a_broken_ifo_is_harmless(self):
        (self.root / "VIDEO_TS" / "VTS_01_0.IFO").write_bytes(b"\0" * 10)
        self.assertEqual(dvdifo.mark_cut_short(self.info(), self.root), [])


if __name__ == "__main__":
    unittest.main()


class KeepCountTests(unittest.TestCase):
    def test_the_count_you_typed_wins_over_the_length_check(self):
        # S4 disc 3 without the IFOs: 7 whole episodes, a 5:23 piece and a 15:23 extra; you said 8
        info = scan([1239, 1238, 1227, 1244, 323, 1243, 1244, 1244, 923],
                    ["1"] + [f"1/{k}" for k in range(1, 8)] + ["2"])
        plans, _ = series._plan_titles(info, SeriesConfig(), 4, 17, None)
        dropped = series.drop_non_episodes(plans, [23] * 24)
        back = series.keep_count(plans, 8, dropped)
        self.assertEqual([p.title.id for p in back], [8])          # 15:23 is closer to an episode than 5:23
        self.assertEqual(sum(1 for p in plans if p.include and p.kind == "episode"), 8)
        self.assertEqual(series.keep_count(plans, 8, dropped), [])


def disc_ifo(chains, gap_after=None):
    """Like ifo(), with each cell's sectors (one after the other), its place (VOB = chain number,
    cell 1, 2, ...) and the cell address table, as on a real disc. `gap_after`: (chain, cell)
    after which the next cell starts further on."""
    b = bytearray(ifo(chains, room=64))
    u32 = lambda o: struct.unpack_from(">I", b, o)[0]    # noqa: E731
    pgcit, sector, addresses = 2048, 100, []
    for i, cells in enumerate(chains):
        p = pgcit + u32(pgcit + 8 + i * 8 + 4)
        pos = 0xEC + 24 * len(cells)
        struct.pack_into(">H", b, p + 0xEA, pos)
        for c, s in enumerate(cells):
            o = p + 0xEC + c * 24
            first, last = sector, sector + s * 10
            struct.pack_into(">I", b, o + 8, first)
            struct.pack_into(">I", b, o + 16, last - 5)
            struct.pack_into(">I", b, o + 20, last)
            struct.pack_into(">HBB", b, p + pos + c * 4, i + 1, 0, c + 1)
            addresses.append((i + 1, c + 1, first, last))
            sector = last + 1 + (50 if gap_after == (i + 1, c + 1) else 0)
    struct.pack_into(">I", b, 0xE0, 3)                   # C_ADT in sector 3
    cadt = 3 * 2048
    struct.pack_into(">HHI", b, cadt, len(addresses), 0, 8 + 12 * len(addresses) - 1)
    for j, (vob, cell, first, last) in enumerate(addresses):
        struct.pack_into(">HBBII", b, cadt + 8 + j * 12, vob, cell, 0, first, last)
    return bytes(b)


class JoinCellsTests(unittest.TestCase):
    CHAINS = [[1239], [323, 900], [1243]]       # S4 disc 3: the second episode in two cells

    def test_the_episode_becomes_one_cell(self):
        old = disc_ifo(self.CHAINS)
        new = dvdifo.join_cells(old, 2)
        self.assertEqual(dvdifo.programmes(new), [[1239], [1223], [1243]])
        u32 = lambda b, o: struct.unpack_from(">I", b, o)[0]    # noqa: E731
        cadt = 3 * 2048 + 8 + 12 * 1                             # the address of chain 2's cell 1
        self.assertEqual(u32(new, cadt + 8), u32(old, cadt + 12 + 8))   # ends where its cell 2 ended

    def test_cells_apart_on_the_disc_are_left_alone(self):
        self.assertIsNone(dvdifo.join_cells(disc_ifo(self.CHAINS, gap_after=(2, 1)), 2))

    def test_one_cell_or_no_such_chain_is_left_alone(self):
        self.assertIsNone(dvdifo.join_cells(disc_ifo(self.CHAINS), 1))
        self.assertIsNone(dvdifo.join_cells(disc_ifo(self.CHAINS), 9))

    def test_the_copy_is_mended_in_the_ifo_and_its_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            vt = Path(tmp)
            for ext in ("IFO", "BUP"):
                (vt / f"VTS_01_0.{ext}").write_bytes(disc_ifo(self.CHAINS))
            self.assertTrue(dvdifo.mend_copy(vt, 1, 2))
            for ext in ("IFO", "BUP"):
                self.assertEqual(dvdifo.programmes((vt / f"VTS_01_0.{ext}").read_bytes())[1], [1223])
            self.assertFalse(dvdifo.mend_copy(vt, 1, 2))          # one cell now: nothing to join


class RipWholeTests(unittest.TestCase):
    """The rip of an episode MakeMKV cuts short: a copy of the disc, mended, the whole episode."""

    def setUp(self):
        from types import SimpleNamespace
        self.tmp = tempfile.TemporaryDirectory()
        self.raw = Path(self.tmp.name) / "raw"
        info = scan([1239, 323, 1243], ["1", "1/1", "1/2"])
        root = Path(self.tmp.name) / "disc"
        (root / "VIDEO_TS").mkdir(parents=True)
        (root / "VIDEO_TS" / "VTS_01_0.IFO").write_bytes(ifo(JoinCellsTests.CHAINS))
        dvdifo.mark_cut_short(info, root)
        self.title = info.title(1)
        self.sc = SimpleNamespace(info=info, source="disc:0", stats={})
        self.ui = SimpleNamespace(rip_progress=lambda *a: None, cancelled=lambda: False)
        self.tools = SimpleNamespace(makemkvcon=None)
        self.copied = []

    def tearDown(self):
        self.tmp.cleanup()

    def backup(self, tool, source, dest, on_progress=None):
        vt = Path(dest) / "VIDEO_TS"
        vt.mkdir(parents=True)
        for ext in ("IFO", "BUP"):
            (vt / f"VTS_01_0.{ext}").write_bytes(disc_ifo(JoinCellsTests.CHAINS))
        self.copied.append(vt)
        return vt

    def info_of_copy(self, tool, source, min_length, extra=None):
        lengths = [sum(c) for c in dvdifo.programmes((self.copied[0] / "VTS_01_0.IFO").read_bytes())]
        return scan(lengths, ["1", "1/1", "1/2"])

    def rip(self, tool, source, title, out_dir, *a, **k):
        self.ripped = (source, title.id, title.duration)
        out = Path(out_dir) / "title_t01.mkv"
        out.write_bytes(b"x")
        return out

    def test_the_whole_episode_is_ripped_from_the_mended_copy(self):
        from unittest import mock
        from discrip import makemkv, pipeline
        with mock.patch.object(makemkv, "backup_disc", self.backup), \
                mock.patch.object(makemkv, "disc_info", self.info_of_copy), \
                mock.patch.object(makemkv, "rip_title", self.rip):
            raw = pipeline._rip_once(None, self.tools, self.sc, self.title, self.raw, [], self.ui)
        self.assertEqual(raw.name, "title_t01.mkv")
        self.assertTrue(self.ripped[0].startswith("file:"))
        self.assertEqual(self.ripped[1:], (1, 1223))
        self.assertEqual(self.title.duration, 1223)               # the job expects the whole episode
        self.assertFalse(dvdifo.cut_short(self.title))
        self.assertEqual(dvdifo.flag(self.title), "")
        self.assertFalse((self.raw / pipeline.WHOLE_COPY).exists())   # the copy is gone

    def test_without_a_copy_the_part_is_ripped_as_before(self):
        from unittest import mock
        from discrip import makemkv, pipeline
        with mock.patch.object(makemkv, "backup_disc", lambda *a, **k: None), \
                mock.patch.object(makemkv, "rip_title", self.rip):
            pipeline._rip_once(None, self.tools, self.sc, self.title, self.raw, [], self.ui)
        self.assertEqual(self.ripped, ("disc:0", 1, 323))
        self.assertTrue(dvdifo.cut_short(self.title))


class MendImageTests(unittest.TestCase):
    def test_the_index_is_mended_inside_the_image(self):
        ifo_ = disc_ifo(JoinCellsTests.CHAINS)
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "disc.iso"
            # the IFO at sector 3 and its BUP at sector 40, plus a stray copy off the sector grid
            body = bytes(2048 * 3) + ifo_ + bytes(2048 * 33) + ifo_ + bytes(100) + ifo_ + bytes(2048)
            image.write_bytes(body)
            self.assertTrue(dvdifo.mend_image(image, ifo_, 2))
            out = image.read_bytes()
            self.assertEqual(len(out), len(body))
            for at in (2048 * 3, 2048 * 40):
                self.assertEqual(dvdifo.programmes(out[at:at + len(ifo_)])[1], [1223])
            stray = 2048 * 44 + 100
            self.assertEqual(out[stray:stray + len(ifo_)], ifo_)       # off the sector grid: untouched

    def test_an_image_without_the_index_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "disc.iso"
            image.write_bytes(bytes(2048 * 8))
            self.assertFalse(dvdifo.mend_image(image, disc_ifo(JoinCellsTests.CHAINS), 2))
            self.assertEqual(image.read_bytes(), bytes(2048 * 8))
