"""No update may arrive under an old version number (check_version.py)."""

import unittest
from unittest import mock

import check_version


def fake(old, new, toml=None, same=False):
    files = {"old:discrip/__init__.py": old, "new:discrip/__init__.py": new}

    def git(*args):
        if args[0] == "rev-parse":
            return "same" if same else args[1]
        if args[1] == "new:pyproject.toml":
            return f'version = "{toml or check_version._version(new)}"\n'
        return files[args[1]]
    return mock.patch.object(check_version, "git", git)


def init(v, numbering=2):
    return f'__version__ = "{v}"\nNUMBERING = {numbering}\n'


class CheckVersionTests(unittest.TestCase):
    def ask(self, *args, **kw):
        with fake(*args, **kw):
            return check_version.problem("old", "new")

    def test_the_same_or_a_lower_number_is_stopped(self):
        self.assertIn("raise it", self.ask(init("0.7.2"), init("0.7.2")))
        self.assertIn("raise it", self.ask(init("0.7.2"), init("0.7.1.9")))

    def test_a_higher_number_may_go(self):
        self.assertEqual(self.ask(init("0.7.9"), init("0.7.10")), "")
        self.assertEqual(self.ask(init("0.12.5.2", 1), init("0.7.1.2")), "")

    def test_nothing_to_send(self):
        self.assertEqual(self.ask(init("0.7.2"), init("0.7.2"), same=True), "")

    def test_the_two_places_must_agree(self):
        self.assertIn("pyproject.toml says 0.7.2", self.ask(init("0.7.2"), init("0.7.3"), toml="0.7.2"))


if __name__ == "__main__":
    unittest.main()
