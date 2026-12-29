"""Updating a DiscRip folder that came from a GitHub zip."""

import io
import json
import os
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

from discrip import selfupdate, zipupdate


class GitHub:
    """commits: name -> files; heads: branch -> commit. Commits are in order: a later one has the earlier."""
    def __init__(self):
        self.commits, self.heads = {}, {}

    def push(self, branch, commit, **files):
        self.commits[commit] = {n.replace("__", "/", 1) + ".py": t for n, t in files.items()}
        self.commits[commit]["pyproject.toml"] = "x"
        self.heads[branch] = commit

    def __call__(self, url):
        tail = url.split(zipupdate.REPO + "/")[1]
        if "/commits/" in url:
            name = tail.split("/", 1)[1].replace("%2F", "/")
            if name not in self.heads:
                raise urllib.error.HTTPError(url, 422, "no commit", {}, None)
            return json.dumps({"sha": self.heads[name]}).encode()
        if "/compare/" in url:
            a, b = tail.split("/", 1)[1].split("...")
            n = list(self.commits).index(b) - list(self.commits).index(a)
            return json.dumps({"status": "ahead" if n > 0 else "behind", "ahead_by": max(n, 0)}).encode()
        if "raw.githubusercontent" in url:
            return self.commits[tail.split("/")[0]]["discrip/__init__.py"].encode()
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            for n, t in self.commits[tail.split("/")[1]].items():
                z.writestr("dshbn-x/" + n, t)
        return out.getvalue()


def init(v):
    return f'__version__ = "{v}"\n'


class ZipUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.hub = GitHub()
        self.hub.push("master", "m1", discrip____init__=init("1.0"))
        self.hub.push("claude/test", "t1", discrip____init__=init("1.0"), discrip__old="old", discrip__a="1")
        zipupdate.install(self.root, "claude/test", "t1", zipupdate.download("t1", self.hub))

    def text(self, name):
        return (self.root / name).read_text()

    def test_follows_its_branch_and_never_goes_back_to_master(self):
        self.assertIsNone(zipupdate.newer(self.root, self.hub))
        (self.root / "my-preset.json").write_text("mine")
        self.hub.push("claude/test", "t2", discrip____init__=init("1.0"), discrip__a="2", discrip__b="new")
        self.assertEqual(zipupdate.newer(self.root, self.hub), ("claude/test", "t2", 1))
        self.assertTrue(zipupdate.update(self.root, self.hub))
        self.assertEqual((self.text("discrip/a.py"), self.text("discrip/b.py")), ("2", "new"))
        self.assertFalse((self.root / "discrip/old.py").exists())
        self.assertEqual(self.text(".discrip-backup/discrip/a.py"), "1")
        self.assertEqual(self.text("my-preset.json"), "mine")
        self.assertFalse(zipupdate.update(self.root, self.hub))

    def test_goes_to_master_once_released(self):
        self.hub.push("master", "m2", discrip____init__=init("1.1"), discrip__a="3")
        del self.hub.heads["claude/test"]
        self.assertTrue(zipupdate.update(self.root, self.hub))
        self.assertEqual(zipupdate.read_marker(self.root)["branch"], "master")
        self.assertEqual(zipupdate.local_version(self.root), "1.1")

    def test_your_changes_are_never_overwritten(self):
        self.hub.push("claude/test", "t2", discrip____init__=init("1.0"), discrip__a="2")
        (self.root / "discrip/a.py").write_text("mine")
        with self.assertRaisesRegex(zipupdate.ZipUpdateError, "discrip/a.py"):
            zipupdate.update(self.root, self.hub)
        self.assertEqual(self.text("discrip/a.py"), "mine")

    def test_put_back_when_it_fails_halfway(self):
        self.hub.push("claude/test", "t2", discrip____init__=init("1.0"), discrip__a="2", discrip__b="new")
        real = os.replace

        def replace(a, b):
            if str(b).endswith("b.py"):
                raise PermissionError("in use")
            return real(a, b)
        with mock.patch.object(zipupdate.os, "replace", replace), self.assertRaises(zipupdate.ZipUpdateError):
            zipupdate.update(self.root, self.hub)
        self.assertEqual((self.text("discrip/a.py"), self.text("discrip/old.py")), ("1", "old"))
        self.assertEqual(sorted(p.name for p in (self.root / "discrip").iterdir()), ["__init__.py", "a.py", "old.py"])
        self.assertEqual(zipupdate.read_marker(self.root)["commit"], "t1")

    def test_a_damaged_download(self):
        with self.assertRaises(zipupdate.ZipUpdateError):
            zipupdate.download("t1", lambda url: b"not a zip")

    def test_a_plain_download_without_the_note(self):
        (self.root / zipupdate.MARKER).unlink()
        self.assertIsNone(zipupdate.newer(self.root, self.hub))
        self.hub.push("master", "m2", discrip____init__=init("1.10"))
        self.assertEqual(zipupdate.newer(self.root, self.hub)[1], "m2")
        self.assertEqual(zipupdate.remember(self.root, "claude/test", "t1", self.hub), [])
        self.assertEqual(zipupdate.read_marker(self.root)["commit"], "t1")

    def test_the_new_way_of_counting_is_later_than_a_higher_old_number(self):
        (self.root / zipupdate.MARKER).unlink()
        mine = self.root / "discrip/__init__.py"
        mine.write_text(init("0.12.5.2"))
        self.hub.push("master", "m2", discrip____init__=init("0.7.1.2") + "NUMBERING = 2\n")
        self.assertEqual(zipupdate.newer(self.root, self.hub)[1], "m2")
        mine.write_text(init("0.7.1.2") + "NUMBERING = 2\n")
        self.assertIsNone(zipupdate.newer(self.root, self.hub))
        self.hub.push("master", "m3", discrip____init__=init("0.12.2.1"))
        self.assertIsNone(zipupdate.newer(self.root, self.hub))

    def test_through_selfupdate(self):
        self.hub.push("claude/test", "t2", discrip____init__=init("1.0"), discrip__a="2")
        with mock.patch.object(zipupdate.newer, "__defaults__", (self.hub,)), \
                mock.patch.object(zipupdate.remote_version, "__defaults__", (self.hub,)), \
                mock.patch.object(zipupdate.update, "__defaults__", (self.hub,)):
            self.assertEqual(selfupdate.look(self.root)[0].commits, 1)
            self.assertEqual(selfupdate.apply(self.root), (True, "DiscRip is updated to 1.0"))
        self.assertEqual(selfupdate.head_commit(self.root), "t2")


if __name__ == "__main__":
    unittest.main()
