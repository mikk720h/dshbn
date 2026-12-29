"""DiscRip fixing itself: one button on an error, MakeMKV's key, settings that clash, a new PC, a bad update."""

import datetime
import json
import os
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from discrip import fixes, makemkvkey, moving, notes, selfupdate, settingsfit, zipupdate
from discrip.jobqueue import DONE, PENDING, Job
from tests.test_pipeline import Base

KEY = "T-" + "a1B2_" * 13


class FixTests(Base):
    def test_which_button(self):
        for text, do in (("not enough space to rip title 1: it needs 8.0 GB", fixes.ROOM),
                         ("[Errno 28] No space left on device", fixes.ROOM),
                         ("This application version is too old. Please download the latest version", fixes.UPDATE),
                         ("Your evaluation period has expired", fixes.KEY),
                         ("HandBrakeCLI not found. Install it from ...", fixes.INSTALL),
                         ("MakeMKV (makemkvcon) not found. x", fixes.INSTALL),
                         ("Rip of title 3 failed (exit code 1)", fixes.AGAIN), ("", fixes.AGAIN)):
            self.assertEqual(fixes.fix_for(text).do, do, text)

    def test_real_missing_tool_text(self):
        from discrip import tools
        with mock.patch.object(tools.shutil, "which", return_value=None):
            for name in ("makemkvcon", "handbrake", "mkvmerge"):
                try:
                    tools.find_tool(name, "")
                except tools.ToolNotFound as exc:
                    self.assertEqual(fixes.fix_for(str(exc)).do, fixes.INSTALL, str(exc))
                except Exception:  # noqa: BLE001 - another signature
                    raise

    def test_only_what_nothing_needs_is_offered(self):
        rip, lib = Path(self.cfg.paths.rip_dir), self.dir / "lib"
        rip.mkdir(parents=True, exist_ok=True)
        lib.mkdir()
        jobs = []
        for name, status, finished in (("done", DONE, True), ("waiting", PENDING, True), ("lost", DONE, False)):
            (rip / f"{name}.mkv").write_bytes(b"x" * 10)
            if finished:
                (lib / f"{name}.mkv").write_bytes(b"y")
            jobs.append(Job(preset_file="", preset_name="", src=str(rip / f"{name}.mkv"), dst=str(lib / f"{name}.mkv"), status=status))
        (self.dir / "mine.mkv").write_bytes(b"x")                                      # not in the rip folder
        (lib / "mine.mkv").write_bytes(b"y")
        jobs.append(Job(preset_file="", preset_name="", src=str(self.dir / "mine.mkv"), dst=str(lib / "mine.mkv"), status=DONE))
        jobs.append(Job(preset_file="", preset_name="", src=str(lib / "done.mkv"), dst=str(lib / "done.mkv"), status=DONE))
        self.assertEqual([p.name for p, _ in fixes.leftovers(self.cfg, jobs)], ["done.mkv"])


class KeyTests(Base):
    PAGE = f"<p>The current beta key is</p><code>{KEY}</code><br>This key is valid until end of&nbsp;%s 2026."

    def look(self, key, page, day):
        cfg = NS(state_dir=self.dir, makemkv=NS(settings_file=""))
        with mock.patch.object(makemkvkey, "my_key", return_value=key):
            return makemkvkey.look(cfg, lambda url: page, datetime.date.fromisoformat(day))

    def test_page(self):
        self.assertEqual(makemkvkey.read_page(self.PAGE % "February"), (KEY, datetime.date(2026, 2, 28)))
        for text, day in (("valid until February 1, 2026", (2026, 2, 1)), ("valid till 5th March 2026", (2026, 3, 5)),
                          ("valid until the end of Jan 2026", (2026, 1, 31))):
            self.assertEqual(makemkvkey.read_page(f"{KEY} {text}")[1], datetime.date(*day), text)
        self.assertIsNone(makemkvkey.read_page("nothing here"))

    def test_told_a_few_days_before_and_once(self):
        page = self.PAGE % "February"
        self.assertEqual(self.look(KEY, page, "2026-02-10"), "")
        self.assertIn("ends on 2026-02-28", self.look(KEY, page, "2026-02-24"))
        self.assertEqual(self.look(KEY, page, "2026-02-24"), "")
        newer = page.replace(KEY, "T-" + "z" * 66).replace("February", "April")
        self.assertIn("The new one is on MakeMKV's page now", self.look(KEY, newer, "2026-02-26"))
        self.assertEqual(len(notes.load(self.dir)), 1)
        self.look("T-" + "z" * 66, newer, "2026-02-27")                                 # the new key is in
        self.assertEqual(notes.load(self.dir), [])
        self.assertNotIn(KEY, (self.dir / makemkvkey.FILE).read_text())

    def test_a_bought_key_is_never_looked_up(self):
        cfg = NS(state_dir=self.dir, makemkv=NS(settings_file=""))
        with mock.patch.object(makemkvkey, "my_key", return_value="M-abc"):
            self.assertEqual(makemkvkey.look(cfg, lambda url: self.fail("asked")), "")


class ClashTests(unittest.TestCase):
    def found(self, **v):
        have = {tuple(k.split("__")): x for k, x in v.items()}
        return settingsfit.clashes(lambda s, k: have.get((s, k)))

    def test_pairs(self):
        c, = self.found(paths__rip_dir=r"Z:\Movies\raw", paths__output_dir=r"z:\movies")
        self.assertEqual(c.change, {("paths", "rip_dir"): r"z:\DiscRip raw"})
        c, = self.found(handbrake__output_ext="mp4", languages__subtitles=["dan"])
        self.assertEqual(c.change, {("handbrake", "output_ext"): "mkv"})
        c, = self.found(languages__audio=["eng"], languages__preferred="dan")
        self.assertEqual(c.change[("languages", "audio")], ["dan", "eng"])
        c, = self.found(behavior__quiet_from="22:00", behavior__quiet_to="")
        self.assertEqual(c.change[("behavior", "quiet_to")], "8:00")

    def test_normal_settings_go_together(self):
        import tomllib
        raw = tomllib.loads((Path(__file__).parent.parent / "config.example.toml").read_text(encoding="utf-8"))
        self.assertEqual(settingsfit.clashes(lambda s, k: raw.get(s, {}).get(k)), [])


class NewPcTests(Base):
    def test_there_and_back(self):
        old, new = self.dir / "old", self.dir / "new"
        (old / "sessions").mkdir(parents=True)
        (old / "cache").mkdir()
        new.mkdir()
        (old / "config.toml").write_text('[paths]\nrip_dir = "/not/here/raw"\noutput_dir = "."\n')
        (old / "known_discs.json").write_text('{"a": 1}')
        (old / "sessions" / "lost.json").write_text("{}")
        (old / "cache" / "x.json").write_text("{}")
        (old / "mail-password.bin").write_text("secret")
        (old / "queue.json").write_text(json.dumps([{"src": "/gone.mkv", "dst": "x", "status": "pending"},
                                                    {"src": "/gone2.mkv", "dst": "y", "status": "done"}]))
        (new / "known_discs.json").write_text('{"b": 2}')
        file = self.dir / "move.zip"
        moving.save(NS(state_dir=old, source=old / "config.toml"), file)
        names = zipfile.ZipFile(file).namelist()
        self.assertNotIn("state/mail-password.bin", names)
        self.assertFalse([n for n in names if "cache" in n])
        self.assertIn("DiscRip", moving.look(file))
        moving.bring_in(file, new)
        self.assertTrue(moving.read_waiting(new))
        self.assertEqual((new / "known_discs.json").read_text(), '{"a": 1}')
        self.assertTrue((new / "sessions" / "lost.json").is_file())
        self.assertEqual([j["status"] for j in json.loads((new / "queue.json").read_text())], ["failed", "done"])
        kept = next(new.glob("before-move-*"))
        self.assertEqual((kept / "state" / "known_discs.json").read_text(), '{"b": 2}')
        self.assertIn("/not/here/raw", notes.load(new)[0]["text"])
        self.assertFalse(moving.read_waiting(new))

    def test_something_else(self):
        bad = self.dir / "x.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("discrip-move.json", "{}")
            z.writestr("config.toml", "")
            z.writestr("state/../../evil.json", "{}")
        for f in (bad, self.dir / "nothing.zip"):
            with self.assertRaises(moving.MoveError):
                moving.look(f)

    def test_nothing_changes_when_it_goes_wrong(self):
        (self.dir / "config.toml").write_text("old")
        with zipfile.ZipFile(self.dir / moving.WAITING, "w") as z:
            z.writestr("discrip-move.json", "{}")
            z.writestr("config.toml", "new")
            z.writestr("state/queue.json", "not json")
        self.assertFalse(moving.read_waiting(self.dir))
        self.assertEqual((self.dir / "config.toml").read_text(), "old")


class BadUpdateTests(Base):
    """A real git folder and real programs: the new version stops at once, and the old one is back."""

    def setUp(self):
        super().setUp()
        self.root = self.dir / "copy"
        (self.root / "discrip").mkdir(parents=True)
        (self.root / "pyproject.toml").write_text("")
        self.state = self.dir / "state"
        for p in (mock.patch.dict(os.environ, {"DISCRIP_HOME": str(self.state)}),
                  mock.patch.object(selfupdate, "source_dir", lambda: self.root),
                  mock.patch.object(selfupdate, "restart_command", lambda: [sys.executable, "app.py"])):
            p.start()
            self.addCleanup(p.stop)

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.root), "-c", "user.name=x", "-c", "user.email=x@example.com",
                               "-c", "commit.gpgsign=false", *a], check=True, capture_output=True, text=True).stdout.strip()

    def version(self, number, app):
        (self.root / "discrip" / "__init__.py").write_text(f'__version__ = "{number}"\n')
        (self.root / "app.py").write_text(app)
        self.git("add", "-A")
        self.git("commit", "-qm", number)
        return self.git("rev-parse", "HEAD")

    GOOD = f"import os, pathlib\np = os.environ.get('{selfupdate.OPENED}')\np and pathlib.Path(p).write_text('x')\n"

    def test_git(self):
        self.git("init", "-q")
        a = self.version("1.0", self.GOOD)
        self.assertTrue(selfupdate.restart_guarded(self.version("1.1", self.GOOD), 20))
        good = self.git("rev-parse", "HEAD")
        bad = self.version("1.2", "import nothing_like_this\n")
        self.assertFalse(selfupdate.restart_guarded(good, 20))
        self.assertEqual(self.git("rev-parse", "HEAD"), good)
        self.assertNotEqual(a, good)
        self.assertEqual(selfupdate.bad_update(), bad)
        text = notes.load(self.state)[0]["text"]
        self.assertIn("DiscRip 1.2 couldn't open, so 1.1 was put back", text)
        self.assertIn("nothing_like_this", text)

    def test_zip(self):
        def files(v, app, **more):
            return {"discrip/__init__.py": f'__version__ = "{v}"\n'.encode(), "pyproject.toml": b"",
                    "app.py": app.encode(), **more}
        zipupdate.install(self.root, "b", "c1", files("1.0", self.GOOD, **{"old.py": b"1"}))
        zipupdate.install(self.root, "b", "c2", files("1.1", "raise SystemExit(3)", **{"new.py": b"2"}))
        self.assertFalse(selfupdate.restart_guarded("c1", 20))
        self.assertEqual(zipupdate.local_version(self.root), "1.0")
        self.assertTrue((self.root / "old.py").is_file())
        self.assertFalse((self.root / "new.py").exists())
        self.assertEqual(zipupdate.read_marker(self.root)["commit"], "c1")
        self.assertEqual(zipupdate.changed_files(self.root), [])
        self.assertEqual(selfupdate.bad_update(), "c2")


class WindowTests(Base):
    def test_settings_window_offers_the_pair(self):
        from PySide6.QtWidgets import QApplication, QPushButton
        from discrip.gui.dialogs import SettingsDialog
        app = QApplication.instance() or QApplication([])
        path = self.dir / "config.toml"
        path.write_text('[paths]\nrip_dir = "/lib/raw"\noutput_dir = "/lib"\n[handbrake]\npreset_name = "x"\n')
        d = SettingsDialog(path, None)
        self.assertEqual([c.offer for c in d._clashes], [f"Rip to {Path('/DiscRip raw')}"])
        d.clash_box.findChild(QPushButton).click()
        app.processEvents()
        d._show_clashes()
        self.assertEqual(d._clashes, [])
        self.assertTrue(d.clash_box.isHidden())


del Base

if __name__ == "__main__":
    unittest.main()
