import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip import identify, makemkv
from discrip.robot import parse_info
from tests.helpers import make_config

FIXTURE = Path(__file__).parent / "fixtures" / "makemkv-alien-1.18.4.txt"


class ScanCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.cfg = make_config(base, thediscdb={"enabled": False})
        self.disc = base / "F"
        (self.disc / "VIDEO_TS").mkdir(parents=True)
        for name, size in (("VIDEO_TS.IFO", 10), ("VTS_01_0.IFO", 20), ("VTS_01_1.VOB", 300)):
            (self.disc / "VIDEO_TS" / name).write_bytes(b"x" * size)
        self.scans = 0
        p = [mock.patch("discrip.discid.find_mount_point", return_value=self.disc),
             mock.patch.object(makemkv, "disc_info", side_effect=self.fake_scan),
             mock.patch.object(identify, "resolve_drive", return_value=None),
             mock.patch("discrip.dvdifo.mark_cut_short")]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def fake_scan(self, *a, **kw):
        self.scans += 1
        return parse_info(FIXTURE.read_text(encoding="utf-8").splitlines())

    def scan(self, extra=()):
        return identify.scan(self.cfg, None, "disc:0", list(extra))

    def test_same_disc_again_is_not_scanned_again(self):
        first = self.scan()
        self.assertEqual(self.scans, 1)
        self.assertTrue(first.content_hash)
        again = self.scan()
        self.assertEqual(self.scans, 1)                                   # MakeMKV not asked again
        self.assertEqual(again.content_hash, first.content_hash)
        self.assertEqual([t.id for t in again.info.titles], [t.id for t in first.info.titles])
        self.assertEqual(again.label, first.label)

    def test_another_disc_or_another_rule_is_scanned(self):
        self.scan()
        (self.disc / "VIDEO_TS" / "VTS_02_0.IFO").write_bytes(b"y")       # another disc in the drive
        self.scan()
        self.assertEqual(self.scans, 2)
        self.scan(["--profile=other.xml"])                                # MakeMKV told another track rule
        self.assertEqual(self.scans, 3)

    def test_forget_this_disc_forgets_the_scan(self):
        sc = self.scan()
        self.assertTrue(identify.forget_scan(self.cfg, sc.content_hash))
        self.scan()
        self.assertEqual(self.scans, 2)

    def test_no_disc_in_the_drive_scans_as_usual(self):
        self.scan()
        import shutil
        shutil.rmtree(self.disc)
        self.scan()                           # nothing to hash: MakeMKV scans, as always
        self.assertEqual(self.scans, 2)


if __name__ == "__main__":
    unittest.main()
