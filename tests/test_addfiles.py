import tempfile
import unittest
from pathlib import Path

from discrip import addfiles
from discrip.addfiles import FileEntry
from tests.helpers import make_config


class GuessTests(unittest.TestCase):
    def test_names(self):
        cases = {
            "The.Matrix.1999.1080p.BluRay.x264.mkv": ("movie", "The Matrix (1999)"),
            "ALIEN_t00.mkv": ("movie", "Alien"),
            "Jagten (2012).mkv": ("movie", "Jagten (2012)"),
            "The Aachen Story.mkv": ("movie", "The Aachen Story"),
            "Matador.S01E03.Title.Here.mkv": ("episode", "Matador - S01E03 - Title Here"),
            "Show - S02E01-E02 - Part One.mkv": ("episode", "Show - S02E01-E02 - Part One"),
        }
        for name, want in cases.items():
            e = addfiles.guess(Path(name))
            self.assertEqual((e.kind, e.name), want, name)
        self.assertEqual(addfiles.guess(Path("TV/Matador/Season 01/S01E04.mkv")).name, "Matador - S01E04")

    def test_find_videos(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "sub").mkdir()
            for n in ("a.mkv", "sub/b.MP4", "c.txt", "d.incomplete.mkv"):
                (root / n).write_bytes(b"x")
            self.assertEqual([p.name for p in addfiles.find_videos([root, root / "a.mkv"])], ["a.mkv", "b.MP4"])


class JobTests(unittest.TestCase):
    def test_movie_episode_and_dvd_preset(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d), handbrake={"dvd_preset_name": "DVD", "dvd_preset_file": str(Path(d) / "p.json")})
            movie = addfiles.make_job(cfg, FileEntry(Path("x.mkv"), "movie", "Alien (1979)"), duration=7000)
            self.assertEqual(Path(movie.dst).relative_to(cfg.paths.output_dir).as_posix(), "Alien (1979)/Alien (1979).mkv")
            self.assertEqual((movie.label, movie.expected_duration, movie.delete_raw), ("Alien (1979)", 7000, False))
            ep = addfiles.make_job(cfg, FileEntry(Path("y.mkv"), "episode", "Matador - S02E05 - Ny", "dvd"), True)
            self.assertEqual(Path(ep.dst).relative_to(cfg.paths.series_dir).as_posix(),
                             "Matador/Season 02/Matador - S02E05 - Ny.mkv")
            self.assertEqual((ep.preset_name, ep.delete_raw, ep.kind), ("DVD", True, "episode"))
            with self.assertRaises(ValueError):
                addfiles.make_job(cfg, FileEntry(Path("z.mkv"), "episode", "No number"))
