import os
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from discrip.config import parse_config
from discrip.tomledit import update_toml

ROOT = Path(__file__).resolve().parent.parent


class TomlEditTests(unittest.TestCase):
    def test_edit_example_keeps_comments(self):
        text = (ROOT / "config.example.toml").read_text()
        new = update_toml(text, {
            "paths": {"rip_dir": "C:\\Rips", "output_dir": 'E:/Film "x"'},
            "languages": {"audio": ["dan", "eng", "swe"], "keep_untagged": False},
            "makemkv": {"min_length_seconds": 2700},
            "tmdb": {"api_key": "abc"},
            "newsection": {"x": 1},
        })
        data = tomllib.loads(new)
        self.assertEqual(data["paths"]["rip_dir"], "C:\\Rips")
        self.assertEqual(data["paths"]["output_dir"], 'E:/Film "x"')
        self.assertEqual(data["languages"]["audio"], ["dan", "eng", "swe"])
        self.assertIs(data["languages"]["keep_untagged"], False)
        self.assertEqual(data["makemkv"]["min_length_seconds"], 2700)
        self.assertEqual(data["newsection"], {"x": 1})
        self.assertIn("# temp MKV output", new)  # comment on an edited line survives
        self.assertIn("# keep tracks with no language tag", new)  # ...and comments survive
        self.assertEqual(len(new.splitlines()), len(text.splitlines()) + 3)  # only the new section added
        gui = ROOT / "tests" / "fixtures" / "handbrake" / "my-preset.json"   # stands in for HandBrake's presets
        with mock.patch.dict(os.environ, {"DISCRIP_HANDBRAKE_PRESETS": str(gui)}):
            parse_config(data, ROOT)  # still a valid config

    def test_missing_key_goes_into_its_section(self):
        new = update_toml("[a]\nx = 1\n\n[b]\ny = 2\n", {"a": {"z": "q"}})
        self.assertEqual(new, '[a]\nx = 1\nz = "q"\n\n[b]\ny = 2\n')

    def test_hash_inside_string_is_not_a_comment(self):
        new = update_toml('[a]\nname = "x # y"  # note\n', {"a": {"name": "z"}})
        self.assertEqual(new, '[a]\nname = "z"  # note\n')


if __name__ == "__main__":
    unittest.main()
