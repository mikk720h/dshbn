import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from discrip import pcsetup, tools
from discrip.config import TranslateConfig

# HandBrakeCLI 1.12.0 --help on a laptop with an NVIDIA and an AMD graphics chip (shortened)
HELP = """
   -e, --encoder <string>  Select video encoder:
                               svt_av1
                               svt_av1_10bit
                               x264
                               x264_10bit
                               vce_h264
                               nvenc_h264
                               x265
                               x265_10bit
                               vce_h265
                               vce_h265_10bit
                               nvenc_h265
                               nvenc_h265_10bit
                               VP9_10bit
       --encoder-preset <string>
                               x264
"""
SOFT = {"x264", "x264_10bit", "x265", "x265_10bit", "svt_av1"}


def result(code=0, out=""):
    return types.SimpleNamespace(returncode=code, stdout=out, stderr="")


def preset(name="blu pgs", enc="vce_h265_10bit", **kw):
    return {"PresetName": name, "VideoEncoder": enc, "VideoPreset": "balanced", "VideoQualitySlider": 18,
            "VideoProfile": "main10", "AudioEncoderFallback": "av_aac", **kw}


def config(source=None):
    return types.SimpleNamespace(source=source, translate=TranslateConfig(), paths=types.SimpleNamespace(rip_dir=""))


class Encoders(unittest.TestCase):
    def test_read_from_the_help_text(self):
        got = pcsetup.encoders_from_help(HELP)
        self.assertIn("nvenc_h265_10bit", got)
        self.assertIn("vce_h264", got)
        self.assertNotIn("qsv_h265", got)
        self.assertEqual(len(got), 13)

    def test_blocked_is_tried_again(self):
        from discrip import proc
        run = mock.Mock(side_effect=[proc.Blocked("HandBrakeCLI.exe"), result(out=HELP)])
        self.assertIn("nvenc_h265_10bit", pcsetup.available_encoders(["hb"], run, wait=0))
        with self.assertRaises(proc.Blocked):
            pcsetup.available_encoders(["hb"], mock.Mock(side_effect=proc.Blocked("HandBrakeCLI.exe")), wait=0)

    def test_windows_own_number_is_understood(self):
        from discrip import proc
        exc = OSError("An Application Control policy has blocked this file")
        for number, kind in ((4551, proc.Blocked), (2, OSError)):
            exc.winerror = number
            with mock.patch("subprocess.Popen", side_effect=exc), self.assertRaises(OSError) as caught:
                proc.capture(["C:/x/HandBrakeCLI.exe", "--help"])
            self.assertIs(type(caught.exception), kind)

    def test_pick(self):
        here = pcsetup.encoders_from_help(HELP)
        # a laptop with an NVIDIA card and an AMD chip in the processor: the card
        self.assertEqual(pcsetup.pick_encoder("vce_h265_10bit", here), "nvenc_h265_10bit")
        self.assertEqual(pcsetup.pick_encoder("vce_h265_10bit", {"vce_h265_10bit", "qsv_h265_10bit"} | SOFT),
                         "vce_h265_10bit")                                                 # no NVIDIA: as it is
        self.assertEqual(pcsetup.pick_encoder("x265_10bit", here), "x265_10bit")           # chosen on purpose
        self.assertEqual(pcsetup.pick_encoder("qsv_h265_10bit", here), "nvenc_h265_10bit")
        self.assertEqual(pcsetup.pick_encoder("vce_h265_10bit", SOFT), "x265_10bit")
        self.assertEqual(pcsetup.pick_encoder("nvenc_h264_10bit", {"vce_h264"} | SOFT), "vce_h264")
        self.assertEqual(pcsetup.pick_encoder("vce_h265", set()), "vce_h265")              # couldn't look

    def test_fit_changes_only_the_encoder_settings(self):
        p = preset()
        got, note = pcsetup.fit_preset(p, {"nvenc_h265_10bit"} | SOFT)
        self.assertEqual((got["VideoEncoder"], got["VideoPreset"], got["VideoQualitySlider"]),
                         ("nvenc_h265_10bit", "medium", 18))
        self.assertEqual(got["VideoProfile"], "auto")
        self.assertEqual(got["AudioEncoderFallback"], "av_aac")
        self.assertIn("NVIDIA", note)
        self.assertEqual(p["VideoEncoder"], "vce_h265_10bit")                              # the original stays
        soft, _ = pcsetup.fit_preset(p, SOFT)
        self.assertEqual((soft["VideoEncoder"], soft["VideoPreset"], soft["VideoQualitySlider"]),
                         ("x265_10bit", "medium", 20))
        self.assertEqual(pcsetup.fit_preset(p, {"vce_h265_10bit"}), (p, ""))


class Shipped(unittest.TestCase):
    def test_the_presets_that_come_with_discrip(self):
        b = pcsetup.read_bundle()
        blu, dvd = b["PresetList"]
        self.assertEqual((blu["PresetName"], blu["FileFormat"]), ("blu pgs", "av_mkv"))
        self.assertEqual((dvd["PresetName"], dvd["FileFormat"]), ("DVD", "av_mp4"))
        here = pcsetup.encoders_from_help(HELP)
        for p in (blu, dvd):
            self.assertEqual(p["AudioList"][0]["AudioEncoder"], "copy")
            self.assertEqual(p["PictureCropMode"], 0)
            self.assertEqual(pcsetup.fit_preset(p, here)[0]["VideoEncoder"], "nvenc_h265_10bit")
        self.assertEqual(b["DiscRip"]["roles"], {"preset_name": "blu pgs", "dvd_preset_name": "DVD"})


class Load(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "HandBrake" / "presets.json"

    def test_bundle_and_load(self):
        main = Path(self.tmp.name) / "main.json"
        main.write_text(json.dumps({"VersionMajor": 72, "PresetList": [
            {"Folder": True, "PresetName": "Custom Presets", "ChildrenArray": [
                preset(), preset("DVD"), preset("Other")]}]}), encoding="utf-8")
        b = pcsetup.make_bundle(main, {"preset_name": "blu pgs", "dvd_preset_name": "DVD", "series_preset_name": ""})
        self.assertEqual([p["PresetName"] for p in b["PresetList"]], ["blu pgs", "DVD"])
        self.assertEqual(b["PresetList"][0], preset())                                     # copied unchanged
        with self.assertRaises(ValueError):
            pcsetup.make_bundle(main, {"preset_name": "nope"})

        self.store.parent.mkdir()
        self.store.write_text(json.dumps({"PresetList": [{"Folder": True, "PresetName": "F", "ChildrenArray": [
            preset(enc="nvenc_h265"), preset("Mine")]}]}), encoding="utf-8")
        lines, backup = pcsetup.load_into_handbrake(b, self.store, {"nvenc_h265_10bit"} | SOFT)
        self.assertTrue(backup.is_file())
        data = json.loads(self.store.read_text(encoding="utf-8"))
        folder = data["PresetList"][0]["ChildrenArray"]
        self.assertEqual([p["PresetName"] for p in folder], ["blu pgs", "Mine"])           # replaced in place
        self.assertEqual(folder[0]["VideoEncoder"], "nvenc_h265_10bit")
        self.assertEqual(data["PresetList"][1]["PresetName"], "DVD")                       # new: added
        self.assertEqual(len(lines), 2)
        lines, again = pcsetup.load_into_handbrake(b, self.store, {"nvenc_h265_10bit"} | SOFT)
        self.assertIsNone(again)                                                           # nothing new: no backup
        self.assertTrue(all("already loaded" in ln for ln in lines), lines)
        self.assertEqual(json.loads(self.store.read_text(encoding="utf-8")), data)

    def test_load_without_handbrakes_own_file(self):
        _, backup = pcsetup.load_into_handbrake({"VersionMajor": 72, "PresetList": [preset()]}, self.store, SOFT)
        self.assertIsNone(backup)
        self.assertEqual(json.loads(self.store.read_text(encoding="utf-8"))["VersionMajor"], 72)


class Winget(unittest.TestCase):
    prog = pcsetup.PROGRAMS[1]

    def test_installs_when_missing_and_updates_when_there(self):
        calls = []

        def run(cmd, timeout):
            calls.append(cmd)
            if cmd[1] == "list":
                n = sum(c[1] == "list" for c in calls)
                return result(0, f"HandBrakeCLI {self.prog.winget_id} 1.{10 + n}.0 winget") if self.there or n > 1 \
                    else result(1, "No installed package found")
            return result(0)
        self.there = False
        ok, line = pcsetup.install(self.prog, run)
        self.assertTrue(ok)
        self.assertIn("installed 1.12.0", line)
        self.assertEqual(calls[1][1], "install")
        calls.clear()
        self.there = True
        ok, line = pcsetup.install(self.prog, run)
        self.assertEqual(calls[1][1], "upgrade")
        self.assertIn("updated from 1.11.0 to 1.12.0", line)

    def test_a_version_written_with_a_v(self):
        line = "MakeMKV v1.18.2 GuinpinSoft.MakeMKV v1.18.2 v2.1.0    winget"
        self.assertEqual(pcsetup.installed_version(pcsetup.PROGRAMS[0], lambda c, t: result(0, line)), "1.18.2")

    def test_a_failure_says_why(self):
        ok, line = pcsetup.install(self.prog, lambda c, t: result(5, "Installer hash does not match"))
        self.assertFalse(ok)
        self.assertIn("hash does not match", line)

    def test_handbrakecli_from_winget_is_found_without_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d, "Microsoft", "WinGet", "Packages", "HandBrake.HandBrake.CLI_x", "HandBrakeCLI.exe")
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": d}):
                self.assertIn(exe, tools._winget_paths("HandBrakeCLI"))


class Dialog(unittest.TestCase):
    def test_opens_and_loads(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("no PySide6")
        self.app = QApplication.instance() or QApplication([])
        from discrip.gui import pcsetupdialog as d
        with tempfile.TemporaryDirectory() as tmp:
            toml = Path(tmp, "config.toml")
            toml.write_text('[handbrake]\npreset_file = "x.json"\npreset_name = "Old"\n', encoding="utf-8")
            store = Path(tmp, "presets.json")
            bundle = {"PresetList": [preset()], "DiscRip": {"roles": {"preset_name": "blu pgs"}}}
            cfg = config(toml)
            with mock.patch.object(d.pcsetup, "read_bundle", return_value=bundle), \
                    mock.patch.object(d, "handbrake_gui_presets", return_value=store), \
                    mock.patch.object(d.pcsetup, "available_encoders", return_value={"nvenc_h265_10bit"}):
                dlg = d.SetupPcDialog(cfg, ["HandBrakeCLI"])
                self.assertTrue(dlg.preset_box.isChecked())
                self.assertTrue(dlg._load_presets())
                self.assertTrue(dlg.changed)
                dlg.changed = False
                self.assertTrue(dlg._load_presets())                  # the same again: nothing new
                self.assertFalse(dlg.changed)
            text = toml.read_text(encoding="utf-8")
            self.assertIn('preset_name = "blu pgs"', text)
            self.assertIn('preset_file = ""', text)
            self.assertIn('output_ext = "auto"', text)
            self.assertTrue(dlg.changed_settings)
            dlg.deleteLater()

    def test_a_blocked_handbrake_leaves_the_presets_alone(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("no PySide6")
        self.app = QApplication.instance() or QApplication([])
        from discrip import proc
        from discrip.gui import pcsetupdialog as d
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp, "presets.json")
            store.write_text(json.dumps({"PresetList": [preset(enc="nvenc_h265_10bit")]}), encoding="utf-8")
            before, said = store.read_bytes(), []
            for answer in ({"side_effect": proc.Blocked("HandBrakeCLI.exe")}, {"return_value": set()}):
                with mock.patch.object(d.pcsetup, "read_bundle", return_value={"PresetList": [preset()]}), \
                        mock.patch.object(d, "handbrake_gui_presets", return_value=store), \
                        mock.patch.object(d.pcsetup, "available_encoders", **answer):
                    dlg = d.SetupPcDialog(config(), ["HandBrakeCLI"])
                    with mock.patch.object(dlg, "_say", said.append):
                        self.assertFalse(dlg._load_presets())
                    self.assertFalse(dlg.changed)
                    dlg.deleteLater()
            self.assertEqual(store.read_bytes(), before)
            self.assertEqual(len(list(Path(tmp).iterdir())), 1)           # and no backup either
            self.assertIn("Windows blocked HandBrakeCLI.exe", said[0])
            self.assertTrue(all("were not changed" in s for s in said))

    def test_the_translator_is_a_choice(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("no PySide6")
        self.app = QApplication.instance() or QApplication([])
        from discrip.gui import pcsetupdialog as d
        with tempfile.TemporaryDirectory() as tmp:
            toml = Path(tmp, "config.toml")
            toml.write_text('[translate]\nengine = "google"\n', encoding="utf-8")
            cfg = config(toml)
            cfg.translate.folder = str(Path(tmp, "t"))
            dlg = d.SetupPcDialog(cfg, None)
            self.assertFalse(dlg.translator_box.isChecked())             # 11 GB: only when you tick it
            for ok, engine in ((False, "google"), (True, "local")):
                with mock.patch.object(d.translator, "install", return_value=(ok, "Translator: x")) as install:
                    dlg._work([], False, False, True)
                install.assert_called_once()
                self.assertIn(f'engine = "{engine}"', toml.read_text(encoding="utf-8"))
                self.assertEqual(dlg.changed, ok)
            dlg.deleteLater()
            from discrip.config import load_config
            toml.write_text(toml.read_text(encoding="utf-8") + '[paths]\nrip_dir = "r"\noutput_dir = "o"\n[handbrake]\n'
                            'preset_file = "p.json"\npreset_name = "x"\n', encoding="utf-8")
            read, _ = load_config(toml)
            self.assertEqual((read.translate.engine, Path(read.translate.folder)), ("local", Path(tmp, "t")))

    def test_restart_only_when_something_changed(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("no PySide6")
        self.app = QApplication.instance() or QApplication([])
        from discrip.gui import pcsetupdialog as d
        prog = pcsetup.PROGRAMS[1]
        dlg = d.SetupPcDialog(config(), None)

        def run(line, vlc, ok=True):
            with mock.patch.object(d.pcsetup, "install", return_value=(ok, line)), \
                    mock.patch.object(dlg, "_vlc_blu_ray", return_value=(True, vlc)):
                dlg._work([prog], False, True)
            dlg._poll()
            return dlg.restart_btn.isVisibleTo(dlg)
        already = "Blu-ray in VLC: already set up"
        self.assertFalse(run("HandBrakeCLI: 1.12.0 is already the newest", already))
        self.assertIn("Nothing had to be changed", dlg.log_box.toPlainText())
        self.assertFalse(run("HandBrakeCLI: winget stopped", already, ok=False))
        self.assertTrue(run("HandBrakeCLI: updated from 1.11.0 to 1.12.0", already))
        self.assertIn("Press Restart DiscRip", dlg.log_box.toPlainText())
        dlg.restart_btn.click()
        self.assertTrue(dlg.restart_wanted)
        self.assertFalse(dlg.isVisible())
        dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
