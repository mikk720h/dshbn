"""The title a Blu-ray gives itself (BDMV/META/DL) is used when the disc's label says nothing."""

import tempfile
import unittest
from pathlib import Path

from discrip import discid
from discrip.identify import DiscScan
from discrip.robot import DiscInfo

BDMT = """<?xml version="1.0" encoding="utf-8"?>
<disclib xmlns="urn:BDA:bdmv;disclib" xmlns:di="urn:BDA:bdmv;discinfo">
  <di:discinfo><di:title><di:name>{}</di:name></di:title></di:discinfo>
</disclib>"""


class MetaTitleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dl = self.root / "BDMV" / "META" / "DL"
        self.dl.mkdir(parents=True)

    def write(self, lang, name):
        (self.dl / f"bdmt_{lang}.xml").write_text(BDMT.format(name), encoding="utf-8")

    def scan(self, volume_label, name=""):
        info = DiscInfo()
        info.attrs[32] = volume_label
        if name:
            info.attrs[2] = name
        return DiscScan("disc:0", info)

    def test_generic_labels(self):
        for label in ("DISC1", "BD_ROM", "BLURAY", "Disc 2", "VOLUME_1", "LOGICAL_VOLUME_ID", "20101103", ""):
            self.assertTrue(discid.is_generic_label(label), label)
        for label in ("ALIEN", "HIMYM_S1_D1", "MATADOR_D1", "JD_MTM_EURO"):
            self.assertFalse(discid.is_generic_label(label), label)

    def test_english_title_first(self):
        self.write("fra", "Le Seigneur des anneaux")
        self.write("eng", "The Lord of the Rings &amp; More")
        self.assertEqual(discid.meta_title(self.root), "The Lord of the Rings & More")

    def test_any_language_when_no_english(self):
        self.write("deu", "Der Herr der Ringe")
        self.assertEqual(discid.meta_title(self.root), "Der Herr der Ringe")

    def test_no_meta_or_generic_meta(self):
        self.assertIsNone(discid.meta_title(self.root))
        self.assertIsNone(discid.meta_title(None))
        self.write("eng", "Disc 1")
        self.assertIsNone(discid.meta_title(self.root))

    def test_label_uses_meta_only_when_generic(self):
        sc = self.scan("DISC1")
        sc.meta_title = "Alien"
        self.assertEqual(sc.label, "Alien")
        self.assertEqual(sc.disc_label, "DISC1")
        sc = self.scan("ALIEN_EURO")
        sc.meta_title = "Something else"
        self.assertEqual(sc.label, "ALIEN_EURO")

    def test_label_falls_back_to_makemkvs_name(self):
        self.assertEqual(self.scan("BD_ROM", name="Wreck-It Ralph").label, "Wreck-It Ralph")
        self.assertEqual(self.scan("BD_ROM", name="DISC1").label, "BD_ROM")


if __name__ == "__main__":
    unittest.main()
