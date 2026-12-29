"""Settings: back to normal one at a time, a list of what you changed, and what a preset does in plain words."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from discrip import handbrake, settingslog
from tests.test_window_fit import WindowFitTests as _Window


class WordsTests(unittest.TestCase):
    def test_preset(self):
        p = {"VideoEncoder": "nvenc_h265_10bit", "VideoQualitySlider": 28, "VideoQualityType": 2}
        self.assertEqual(handbrake.plain_words(p), "Good picture, runs on your graphics card, so it's quick.")
        self.assertEqual(handbrake.plain_words(p, 0.3, 2.1), "Good picture, about 4.2 GB for a film of 2 hours, "
                         "which takes about 36 min on your graphics card.")
        self.assertEqual(handbrake.plain_words({"VideoEncoder": "x265", "VideoQualitySlider": 18, "PictureHeight": 576}, 1),
                         "Very good picture, made for DVD size (up to 576 lines), a film of 2 hours takes about 2 h 0 min "
                         "on the processor.")

    def test_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "a.mkv"
            with open(f, "wb") as fh:
                fh.truncate(1024 ** 3)
            jobs = [NS(preset_name="P", status="done", expected_duration=7200, dst=str(f)),
                    NS(preset_name="P", status="done", expected_duration=7200, dst=str(f) + "x")]
            self.assertEqual(handbrake.gb_an_hour(jobs, "P"), 0.5)
            self.assertIsNone(handbrake.gb_an_hour(jobs, "Q"))

    def test_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            settingslog.note(Path(tmp), [("behavior", "x", False, True, "X"), ("tmdb", "api_key", "old", "new", "Key")])
            a, b = settingslog.read(Path(tmp))
            self.assertEqual(settingslog.line(a), "X: off → on")
            self.assertEqual(settingslog.line(b), "Key: changed")
            self.assertNotIn('"new": "new"', (Path(tmp) / settingslog.FILE).read_text())


class SettingsTests(_Window):
    def test_window(self):
        from discrip.gui.dialogs import SettingsDialog
        win = self.open()
        state = win.cfg.state_dir
        d = SettingsDialog(win.cfg.source, win, state_dir=state, about_preset=win._preset_words())
        eject, awake = ("behavior", "eject_when_done"), ("behavior", "keep_awake")
        self.assertTrue(d.arrows[eject].isVisibleTo(d.arrows[eject].parentWidget()))       # off in this config
        self.assertFalse(d.arrows[awake].isVisibleTo(d.arrows[awake].parentWidget()))
        d.arrows[eject].click()
        self.assertTrue(d.fields[eject].isChecked())
        self.assertFalse(d.arrows[eject].isVisibleTo(d.arrows[eject].parentWidget()))
        d.set_value(("languages", "audio"), ["dan"])
        self.assertTrue(d.arrows[("languages", "audio")].isVisibleTo(d.arrows[("languages", "audio")].parentWidget()))
        self.assertIn("picture", d.fields[("handbrake", "preset_name")].property("about").text())
        d.tabs.setCurrentIndex(4)
        d._save()
        lines = [settingslog.line(e) for e in settingslog.read(state)]
        self.assertIn("Eject when done: off → on", lines)
        self.assertIn("Audio languages: dan, eng → dan", lines)
        self.assertEqual(len(lines), 2)                     # only what changed
        win.on_top_box.setChecked(True)
        self.assertEqual(settingslog.line(settingslog.read(state)[-1]), "Stay on top: off → on")
        self.assertTrue(json.loads((state / settingslog.FILE).read_text()))
        self.close(win)


for _name in [n for n in dir(_Window) if n.startswith("test_")]:
    setattr(SettingsTests, _name, None)
del _name, _Window


if __name__ == "__main__":
    unittest.main()
