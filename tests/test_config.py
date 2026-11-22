import os
import platform as platform_mod
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from discrip.config import ConfigError, load_config, parse_config, user_config_dir
from discrip.tools import ToolNotFound, find_tool

ROOT = Path(__file__).resolve().parent.parent

MINIMAL = {
    "paths": {"rip_dir": "raw", "output_dir": "out"},
    "handbrake": {"preset_file": "p.json", "preset_name": "P"},
}


class ConfigTests(unittest.TestCase):
    def test_example_config_is_valid(self):
        with open(ROOT / "config.example.toml", "rb") as fh:
            raw = tomllib.load(fh)
        gui = ROOT / "tests" / "fixtures" / "handbrake" / "my-preset.json"   # stands in for HandBrake's own
        with mock.patch.dict(os.environ, {"DISCRIP_HANDBRAKE_PRESETS": str(gui)}):
            cfg, warnings = parse_config(raw, ROOT)
        self.assertEqual([w for w in warnings if "Windows path" not in w], [])
        self.assertEqual(cfg.languages.audio, ["dan", "eng"])
        self.assertEqual(cfg.makemkv.min_length_seconds, 3600)
        self.assertEqual(cfg.handbrake.preset_file, gui)
        self.assertEqual(cfg.handbrake.movie_preset("dvd"), (gui, "My Preset Name"))   # DVD blank = main

    def test_blank_preset_file_uses_handbrake_presets(self):
        gui = ROOT / "tests" / "fixtures" / "handbrake" / "my-preset.json"
        raw = {"paths": MINIMAL["paths"],
               "handbrake": {"preset_name": "blu pgs", "dvd_preset_name": "DVD", "series_preset_name": "TV"}}
        with mock.patch.dict(os.environ, {"DISCRIP_HANDBRAKE_PRESETS": str(gui)}):
            cfg, _ = parse_config(raw, Path("/base"))
        hb = cfg.handbrake
        self.assertEqual(hb.movie_preset("bluray"), (gui, "blu pgs"))
        self.assertEqual(hb.movie_preset("dvd"), (gui, "DVD"))
        self.assertEqual((hb.series_preset_file, hb.series_preset_name), (gui, "TV"))
        with self.assertRaises(ConfigError) as cm:                     # no HandBrake presets on this PC
            parse_config(raw, Path("/base"))
        self.assertIn("make a preset in the HandBrake window", str(cm.exception))
        with mock.patch.object(platform_mod, "system", return_value="Windows"), \
                mock.patch.dict(os.environ, {"APPDATA": str(ROOT / "nowhere")}):
            os.environ.pop("DISCRIP_HANDBRAKE_PRESETS")
            try:
                from discrip.config import handbrake_gui_presets
                self.assertIsNone(handbrake_gui_presets())
            finally:
                os.environ["DISCRIP_HANDBRAKE_PRESETS"] = ""

    def test_defaults_and_relative_paths(self):
        base = Path("/base")
        cfg, _ = parse_config(MINIMAL, base)
        self.assertEqual(cfg.paths.rip_dir, base / "raw")
        self.assertEqual(cfg.makemkv.title_mode, "longest")
        self.assertTrue(cfg.languages.keep_untagged)

    def test_collects_all_errors(self):
        raw = {
            "paths": {"rip_dir": 5},
            "makemkv": {"title_mode": "biggest", "min_length_seconds": True},
            "languages": {"audio": ["danish"]},
            "handbrake": {},
        }
        with self.assertRaises(ConfigError) as cm:
            parse_config(raw, Path("."))
        msg = str(cm.exception)
        for fragment in ("rip_dir must be a string", "output_dir is required", "title_mode",
                         "min_length_seconds must be a whole number", "'danish'", "preset_file is required"):
            self.assertIn(fragment, msg)

    def test_languages_normalised(self):
        raw = dict(MINIMAL, languages={"audio": ["DAN", "eng", "dan"], "subtitles": []})
        cfg, _ = parse_config(raw, Path("."))
        self.assertEqual(cfg.languages.audio, ["dan", "eng"])
        self.assertEqual(cfg.languages.subtitles, [])

    def test_unknown_keys_warn(self):
        raw = dict(MINIMAL, behavior={"nameing": "x"}, extra={})
        _, warnings = parse_config(raw, Path("."))
        self.assertTrue(any("nameing" in w for w in warnings))
        self.assertTrue(any("[extra]" in w for w in warnings))

    def test_dvd_preset(self):
        base = Path("/base")
        cfg, _ = parse_config(MINIMAL, base)
        self.assertEqual(cfg.handbrake.movie_preset("dvd"), (base / "p.json", "P"))
        raw = dict(MINIMAL, handbrake={**MINIMAL["handbrake"], "dvd_preset_file": "dvd.json", "dvd_preset_name": "D"})
        cfg, _ = parse_config(raw, base)
        self.assertEqual(cfg.handbrake.movie_preset("dvd"), (base / "dvd.json", "D"))
        self.assertEqual(cfg.handbrake.movie_preset("bluray"), (base / "p.json", "P"))
        self.assertEqual(cfg.handbrake.movie_preset(None), (base / "p.json", "P"))
        raw = dict(MINIMAL, handbrake={**MINIMAL["handbrake"], "dvd_preset_file": "dvd.json"})
        with self.assertRaises(ConfigError):
            parse_config(raw, base)

    def test_series_preset_by_disc_type(self):
        base = Path("/base")
        hb_raw = {**MINIMAL["handbrake"], "dvd_preset_name": "D"}
        for series_name in (None, "", "auto", "AUTO"):
            raw = dict(MINIMAL, handbrake={**hb_raw, **({} if series_name is None else
                                                        {"series_preset_name": series_name})})
            hb = parse_config(raw, base)[0].handbrake
            self.assertEqual(hb.series_preset("dvd"), (base / "p.json", "D"), series_name)
            self.assertEqual(hb.series_preset("bluray"), (base / "p.json", "P"), series_name)
        hb = parse_config(dict(MINIMAL, handbrake={**hb_raw, "series_preset_name": "TV"}), base)[0].handbrake
        self.assertEqual(hb.series_preset("dvd"), (base / "p.json", "TV"))          # a set series preset wins

    def test_size_differences_from_thediscdb(self):
        from types import SimpleNamespace
        from discrip import identify
        from discrip.robot import AP_DISK_SIZE_BYTES
        from discrip.thediscdb import DbDisc, DbTitle
        from tests.helpers import make_disc, make_title
        t = make_title(0, 7000, source="00800.mpls")
        t.attrs[AP_DISK_SIZE_BYTES] = str(30_000_000_000)
        db = DbDisc("H", "Film", 2000, "Movie", titles=[DbTitle(0, "00800.mpls", 7000, 32_000_000_000, "Film", "MainMovie")])
        sc = SimpleNamespace(info=make_disc([t]), db=db)
        self.assertEqual(len(identify.size_differences(sc)), 1)              # 30 vs 32 GB
        db.titles[0].size = 30_100_000_000
        self.assertEqual(identify.size_differences(sc), [])                  # within 2 %

    def test_extra_languages(self):
        from discrip.config import LanguagesConfig, parse_language_codes
        self.assertEqual(parse_language_codes(" GER, swe;ger  x1 "), (["ger", "swe"], ["x1"]))
        langs = LanguagesConfig(audio=["dan", "eng"], subtitles=["dan"])
        more = langs.with_extra(["ger", "eng"])
        self.assertEqual((more.audio, more.subtitles), (["dan", "eng", "ger"], ["dan", "ger", "eng"]))
        self.assertEqual(langs.audio, ["dan", "eng"])
        self.assertIs(langs.with_extra([]), langs)

    def test_bad_naming(self):
        raw = dict(MINIMAL, behavior={"naming": "{name}"})
        with self.assertRaises(ConfigError):
            parse_config(raw, Path("."))

    def test_load_from_file_and_invalid_toml(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.toml"
            p.write_text('[paths]\nrip_dir="r"\noutput_dir="o"\n[handbrake]\npreset_file="x.json"\npreset_name="X"\n')
            cfg, _ = load_config(p)
            self.assertEqual(cfg.source, p)
            self.assertEqual(cfg.paths.rip_dir, Path(d) / "r")
            p.write_text("[paths\n")
            with self.assertRaises(ConfigError):
                load_config(p)
        with self.assertRaises(ConfigError):
            load_config("/definitely/not/here.toml")

    def test_user_config_dir_override(self):
        with mock.patch.dict(os.environ, {"DISCRIP_HOME": "/tmp/xyz"}):
            self.assertEqual(user_config_dir(), Path("/tmp/xyz"))


class ToolTests(unittest.TestCase):
    def test_override_path(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "makemkvcon"
            exe.write_text("")
            self.assertEqual(find_tool("makemkvcon", str(exe)).argv, (str(exe),))

    def test_bad_override_raises(self):
        with self.assertRaises(ToolNotFound):
            find_tool("handbrake", "/nope/HandBrakeCLI")

    def test_missing_tool_message_has_hint(self):
        with mock.patch("shutil.which", return_value=None), \
             mock.patch("discrip.tools._flatpak_handbrake_installed", return_value=False), \
             mock.patch("pathlib.Path.is_file", return_value=False):
            with self.assertRaises(ToolNotFound) as cm:
                find_tool("handbrake")
        self.assertIn("HandBrakeCLI not found", str(cm.exception))

    def test_command_override(self):
        with mock.patch("shutil.which", side_effect=lambda n: "/usr/bin/flatpak" if n == "flatpak" else None):
            t = find_tool("handbrake", "flatpak run --command=HandBrakeCLI fr.handbrake.ghb")
        self.assertEqual(t.argv[0], "flatpak")
        self.assertEqual(t.cmd("-i", "x"), ["flatpak", "run", "--command=HandBrakeCLI", "fr.handbrake.ghb", "-i", "x"])


if __name__ == "__main__":
    unittest.main()
