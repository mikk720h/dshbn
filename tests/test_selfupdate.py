"""Update DiscRip itself from GitHub when it closes (Update and restart)."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip import selfupdate

GIT = shutil.which("git")


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                   capture_output=True)


@unittest.skipUnless(GIT, "git not installed")
class SelfUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.github = self.tmp / "github"
        work = self.tmp / "work"
        work.mkdir()
        git(work, "init", "-q", "-b", "master")
        (work / "discrip").mkdir()
        (work / "discrip" / "__init__.py").write_text('__version__ = "0.12.1"\n')
        git(work, "add", ".")
        git(work, "commit", "-q", "-m", "v0.12.1")
        git(self.tmp, "clone", "-q", "--bare", str(work), str(self.github))
        self.mine = self.tmp / "DiscRip"                 # the owner's folder
        git(self.tmp, "clone", "-q", str(self.github), str(self.mine))
        self.work = work

    def release(self, version):
        (self.work / "discrip" / "__init__.py").write_text(f'__version__ = "{version}"\n')
        git(self.work, "commit", "-q", "-am", f"v{version}")
        git(self.work, "push", "-q", str(self.github), "master")

    def test_nothing_new(self):
        with mock.patch.object(selfupdate, "_current_version", return_value="0.12.1"):
            self.assertIsNone(selfupdate.check(self.mine))

    def test_a_newer_version_is_found_and_installed(self):
        self.release("0.12.2")
        with mock.patch.object(selfupdate, "_current_version", return_value="0.12.1"):
            found = selfupdate.check(self.mine)
        self.assertEqual((found.current, found.latest, found.commits), ("0.12.1", "0.12.2", 1))
        self.assertIn("DiscRip 0.12.2 is ready", found.text())
        (self.mine / "my-preset.json").write_text("{}")              # the owner's own file: not in the way
        ok, msg = selfupdate.apply(self.mine)
        self.assertTrue(ok, msg)
        self.assertIn("0.12.2", (self.mine / "discrip" / "__init__.py").read_text())
        self.assertTrue((self.mine / "my-preset.json").exists())

    def test_a_lost_run_mark_is_not_a_change(self):
        """Windows can't keep the mark of .githooks/pre-push; it stopped every update from 0.8.1.2 on."""
        hook = self.work / "hook"
        hook.write_text("#!/bin/sh\n")
        git(self.work, "add", ".")
        git(self.work, "update-index", "--chmod=+x", "hook")
        git(self.work, "commit", "-q", "-m", "hook")
        git(self.work, "push", "-q", str(self.github), "master")
        git(self.mine, "pull", "-q", "--ff-only")
        git(self.mine, "config", "core.fileMode", "true")
        (self.mine / "hook").chmod(0o644)
        self.release("0.12.2")
        selfupdate.check(self.mine)
        ok, msg = selfupdate.apply(self.mine)
        self.assertTrue(ok, msg)

    def test_your_changes_to_discrips_files_are_never_overwritten(self):
        self.release("0.12.2")
        selfupdate.check(self.mine)
        (self.mine / "discrip" / "__init__.py").write_text('__version__ = "mine"\n')
        ok, msg = selfupdate.apply(self.mine)
        self.assertFalse(ok)
        self.assertIn("not updated", msg)
        self.assertIn("mine", (self.mine / "discrip" / "__init__.py").read_text())

    def test_a_test_branch_follows_itself_and_then_master(self):
        git(self.work, "checkout", "-q", "-b", "claude/test")
        (self.work / "new.txt").write_text("1")
        git(self.work, "add", ".")
        git(self.work, "commit", "-q", "-m", "one")
        git(self.work, "push", "-q", str(self.github), "claude/test")
        git(self.mine, "fetch", "-q")
        git(self.mine, "checkout", "-q", "claude/test")
        self.assertEqual(selfupdate.look(self.mine), (None, ""))
        (self.work / "new.txt").write_text("2")
        git(self.work, "commit", "-q", "-am", "two")
        git(self.work, "push", "-q", str(self.github), "claude/test")
        self.assertEqual(selfupdate.look(self.mine)[0].commits, 1)
        self.assertTrue(selfupdate.apply(self.mine)[0])
        self.assertEqual((self.mine / "new.txt").read_text(), "2")
        # released: master has it and more, and the test branch is gone from GitHub
        git(self.work, "checkout", "-q", "master")
        git(self.work, "merge", "-q", "claude/test")
        self.release("0.13.0")
        git(self.work, "push", "-q", str(self.github), ":claude/test")
        self.assertEqual(selfupdate.look(self.mine)[0].latest, "0.13.0")
        self.assertTrue(selfupdate.apply(self.mine)[0])
        self.assertIn("0.13.0", (self.mine / "discrip" / "__init__.py").read_text())

    def test_a_branch_of_your_own_is_left_alone(self):
        self.release("0.12.2")
        git(self.mine, "checkout", "-q", "-b", "my-work")
        self.assertIsNone(selfupdate.check(self.mine))
        self.assertFalse(selfupdate.apply(self.mine)[0])

    def test_offline_says_so(self):
        shutil.rmtree(self.github)
        found, problem = selfupdate.look(self.mine)
        self.assertIsNone(found)
        self.assertIn("couldn't be reached", problem)

    def test_no_git_folder(self):
        self.assertIsNone(selfupdate.check(self.tmp))
        ok, msg = selfupdate.apply(None) if selfupdate.source_dir() is None else (False, "x")
        self.assertFalse(ok)


class RestartTests(unittest.TestCase):
    def test_started_the_same_way_again(self):
        with mock.patch.object(sys, "orig_argv", ["pythonw", "-m", "discrip", "gui"], create=True):
            self.assertEqual(selfupdate.restart_command(), [sys.executable, "-m", "discrip", "gui"])


if __name__ == "__main__":
    unittest.main()
