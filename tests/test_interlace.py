"""Interlaced and telecined DVDs get HandBrake's adaptive filters; Blu-rays and filtered presets don't."""

import unittest
from pathlib import Path
from unittest import mock

from discrip import interlace


class InterlaceTests(unittest.TestCase):
    def test_pal_dvd_is_decombed(self):
        self.assertEqual(interlace.filters(576, 25.0), ["--comb-detect", "--decomb"])

    def test_ntsc_dvd_is_also_detelecined(self):
        self.assertEqual(interlace.filters(480, 29.97), ["--detelecine", "--comb-detect", "--decomb"])

    def test_bluray_untouched(self):
        self.assertEqual(interlace.filters(1080, 23.976), [])
        self.assertEqual(interlace.filters(0, 0), [])

    def test_preset_with_its_own_filter_is_left_alone(self):
        with mock.patch.object(interlace, "video_of", return_value=(576, 25.0)):
            self.assertEqual(interlace.args_for(Path("x.mkv"), {"PictureDeinterlaceFilter": "decomb"}, None), [])
            self.assertEqual(interlace.args_for(Path("x.mkv"), {"PictureDetelecine": "default"}, None), [])
            self.assertEqual(interlace.args_for(Path("x.mkv"), {"PictureDeinterlaceFilter": "off"}, None),
                             ["--comb-detect", "--decomb"])

    def test_no_mkvmerge_no_change(self):
        self.assertIsNone(interlace.video_of(Path("x.mkv"), None))
        self.assertEqual(interlace.args_for(Path("x.mkv"), {}, None), [])

    def test_reads_mkvmerge(self):
        out = ('{"tracks": [{"type": "audio", "properties": {}}, {"type": "video", "properties": '
               '{"pixel_dimensions": "720x480", "default_duration": 33366666}}]}')
        res = mock.Mock(returncode=0, stdout=out)
        tool = mock.Mock()
        with mock.patch.object(interlace.proc, "capture", return_value=res):
            height, fps = interlace.video_of(Path("x.mkv"), tool)
        self.assertEqual(height, 480)
        self.assertAlmostEqual(fps, 29.97, places=2)


if __name__ == "__main__":
    unittest.main()
