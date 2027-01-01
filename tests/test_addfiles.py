import tempfile
import unittest
from unittest import mock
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
    def test_show_from_a_folder_with_its_id(self):
        entry = addfiles.guess(Path("tv/Lost (2004) [tmdbid-4607]/Season 01/S01E02 - Tabula Rasa.mkv"))
        self.assertEqual(entry.name, "Lost - S01E02 - Tabula Rasa")

    def test_new_folders_get_the_year_and_ids(self):
        def pin(session, key, fetch=None):
            session.year, session.tmdb_id, session.imdb_id = 2004, 4607, "tt0411008"
            return True
        with tempfile.TemporaryDirectory() as d, mock.patch("discrip.series.pin_show", side_effect=pin) as asked, \
                mock.patch("discrip.pipeline.film_imdb_id", return_value="tt0078748"), \
                mock.patch("discrip.series.tmdb_info", return_value=("eng", "Alien", 348)):
            cfg = make_config(Path(d), tmdb={"api_key": "k"})
            ep = Path(addfiles.make_job(cfg, FileEntry(Path("y.mkv"), "episode", "Lost - S01E01 - Pilot")).dst)
            self.assertEqual(ep.relative_to(cfg.paths.series_dir).parts[0], "Lost (2004) [imdbid-tt0411008] [tmdbid-4607]")
            ep.parent.mkdir(parents=True)
            again = Path(addfiles.make_job(cfg, FileEntry(Path("z.mkv"), "episode", "Lost - S01E02 - Pilot")).dst)
            self.assertEqual(again.parent, ep.parent)
            asked.assert_called_once()                       # the folder is there: nothing to look up
            film = Path(addfiles.make_job(cfg, FileEntry(Path("x.mkv"), "movie", "Alien (1979)")).dst)
            self.assertEqual(film.relative_to(cfg.paths.output_dir).as_posix(),
                             "Alien (1979) [imdbid-tt0078748] [tmdbid-348]/Alien (1979).mkv")

    def test_an_episode_is_named_like_the_ones_from_a_disc(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d), series={"naming": "S{season}.E{episode} ∙ {episode_title}"})
            for name, want in (("Lost - S06E13 - The Last Recruit", "S6.E13 ∙ The Last Recruit.mkv"),
                               ("Lost - S06E01-E02 - LA X", "S6.E1-E2 ∙ LA X.mkv"), ("Lost - S06E16", "S6.E16.mkv")):
                job = addfiles.make_job(cfg, FileEntry(Path("x.mkv"), "episode", name))
                self.assertEqual((Path(job.dst).name, job.label), (want, name))

    def test_movie_episode_and_dvd_preset(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = make_config(Path(d), handbrake={"dvd_preset_name": "DVD", "dvd_preset_file": str(Path(d) / "p.json")})
            movie = addfiles.make_job(cfg, FileEntry(Path("x.mkv"), "movie", "Alien (1979)"), duration=7000)
            self.assertEqual(Path(movie.dst).relative_to(cfg.paths.output_dir).as_posix(), "Alien (1979)/Alien (1979).mkv")
            self.assertEqual((movie.label, movie.expected_duration, movie.delete_raw), ("Alien (1979)", 7000, False))
            ep = addfiles.make_job(cfg, FileEntry(Path("y.mkv"), "episode", "Matador - S02E05 - Ny", "dvd"), True)
            self.assertEqual(Path(ep.dst).relative_to(cfg.paths.series_dir).as_posix(),
                             "Matador/Matador - S02E05 - Ny.mkv")
            self.assertEqual((ep.preset_name, ep.delete_raw, ep.kind), ("DVD", True, "episode"))
            with self.assertRaises(ValueError):
                addfiles.make_job(cfg, FileEntry(Path("z.mkv"), "episode", "No number"))
