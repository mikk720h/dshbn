"""Danish subtitles from OpenSubtitles.com: do they fit this version, which are tried, and the waiting."""

import io
import json
import random
import shutil
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from discrip import opensubs
from discrip.config import OpenSubtitlesConfig, TranslateConfig
from discrip.jobqueue import DONE, EncodeQueue, Job
from discrip.tools import Tool
from tests.test_window_fit import WindowFitTests as _Window

WORDS = "jeg ikke det er hvad vi har også været meget bliver nogen hvorfor sådan efter noget".split()


def speech(seed, minutes=100, every=4.5):
    """When people speak in a film: bursts of lines with quiet spells between."""
    r, t, out = random.Random(seed), 60.0, []
    while t < minutes * 60:
        out.append(t)
        t += 1.2 + r.expovariate(1 / (every - 1.2)) + (r.uniform(20, 90) if r.random() < 0.03 else 0)
    return out


def translated(times, seed, kept=0.75, jitter=0.2):
    """Another translator's lines for the same speech: some left out or joined, starting a little off."""
    r = random.Random(seed)
    return [t + r.gauss(0, jitter) for t in times if r.random() < kept]


def srt(times, seed=1):
    r = random.Random(seed)
    return "\n\n".join(f"{n}\n{opensubs._clock(t)} --> {opensubs._clock(t + 1.5)}\n<i>{' '.join(r.choices(WORDS, k=5))}</i>"
                       for n, t in enumerate(times, 1))


class FitTests(unittest.TestCase):
    def test_same_version(self):
        for seed in range(6):
            ref = speech(seed)
            f = opensubs.fit(translated(ref, seed + 50), ref)
            self.assertTrue(f.ok, f)
            self.assertAlmostEqual(f.offset, 0, delta=0.15)
            self.assertEqual(f.scale, 1.0)

    def test_moved_and_pal_speed(self):
        for seed in range(6):
            ref = speech(seed)
            lines = [(t - 21.4) * 24 / 25 for t in translated(ref, seed + 50)]
            f = opensubs.fit(lines, ref)
            self.assertTrue(f.ok, f)
            self.assertAlmostEqual(f.scale, 25 / 24, delta=0.0015)
            self.assertAlmostEqual(lines[-1] * f.scale + f.offset, (lines[-1] * 25 / 24) + 21.4, delta=0.4)

    def test_another_film_or_episode(self):
        for seed in range(12):
            for every in (3.0, 4.5, 7.0):
                f = opensubs.fit(translated(speech(seed + 100, every=every), seed), speech(seed, every=every))
                self.assertFalse(f.ok, f)

    def test_another_cut(self):
        """A scene of 40 seconds more in the middle: the second half is out of time."""
        for seed in range(6):
            ref = speech(seed)
            lines = [t if t < 3000 else t + 40 for t in translated(ref, seed + 50)]
            self.assertFalse(opensubs.fit(lines, ref).ok)

    def test_only_a_part(self):
        ref = speech(1)
        lines = translated(ref, 2)
        self.assertFalse(opensubs.fit([t for t in lines if t < 3000], ref).ok)
        self.assertFalse(opensubs.fit([t for t in lines if t > 3000], ref).ok)
        self.assertFalse(opensubs.fit(lines[::12], ref).ok)

    def test_srt(self):
        cues = opensubs.read_srt("\ufeff1\r\n00:00:01,000 --> 00:00:02,500\r\n<i>Hej</i>\r\ndu\r\n\r\n2\r\n"
                                 "00:01:00,000 --> 00:01:01,000\r\nFarvel\r\n")
        self.assertEqual(cues[0], (1.0, 2.5, "<i>Hej</i>\ndu"))
        self.assertEqual(opensubs.write_srt(opensubs.placed(cues, opensubs.Fit(1.0, -10.0, 1, True))),
                         "1\n00:00:50,000 --> 00:00:51,000\nFarvel\n")
        self.assertEqual(opensubs.decode("æøå".encode("cp1252")), "æøå")
        self.assertEqual(opensubs.decode("Celestine\u0092 æ".encode()), "Celestine’ æ")

    def test_lines_stay_long_enough(self):
        got = opensubs.long_enough([(1.0, 1.36, "Men..."), (5.0, 5.4, "Nej"), (5.7, 9, "x" * 20), (20, 20.5, "y" * 51)])
        self.assertEqual([round(b, 2) for _, b, _ in got], [2.0, 5.66, 9, 23])
        # moving b to the disc's 10.0 would leave only 0.4 s for a: b keeps its own start
        self.assertEqual(opensubs.on_the_disc_lines([(9.6, 10.3, "a"), (10.4, 12, "b")], [9.6, 10.0])[1][0], 10.4)

    def test_talk_that_is_missing(self):
        ref = [float(t) for t in range(0, 300, 5)]
        lines = [(t, t + 2, "x") for t in ref if not 100 <= t <= 150]
        self.assertEqual(opensubs.gaps(lines, ref), [(97.0, 155.0)])
        self.assertEqual(opensubs.gaps([(t, t + 2, "x") for t in ref], ref), [])
        self.assertEqual(opensubs.spoken("[growls]"), "")
        self.assertEqual(opensubs.spoken("(sighs)\nJOHN: Hi there"), "Hi there")
        self.assertEqual(opensubs.spoken("♪ Hungry bear ♪"), "")


    def test_the_lines_get_the_disc_s_moments(self):
        ref = [10.0, 12.0, 20.0, 30.0]
        got = opensubs.on_the_disc_lines([(9.8, 11.9, "a"), (12.3, 14, "b"), (12.45, 15, "c"), (24, 25, "d"), (30.3, 32, "e")], ref)
        self.assertEqual([c[0] for c in got], [10.0, 12.0, 12.45, 24, 30.0])
        self.assertEqual([c[1] for c in got], [11.9, 14, 15, 25, 32])
        got = opensubs.on_the_disc_lines([(8.0, 10.1, "a"), (10.2, 12, "b")], ref)      # b starts sooner now: a makes room
        self.assertEqual([c[:2] for c in got], [(8.0, 9.96), (10.0, 12)])


class AskTests(unittest.TestCase):
    def test_ids_and_names(self):
        ask = opensubs.what_to_ask
        self.assertEqual(ask(Path("M/Alien (1979) [imdbid-tt0078748] [tmdbid-348]/Alien (1979).mkv"), "movie"), {"tmdb_id": 348})
        self.assertEqual(ask(Path("M/Alien (1979) {imdb-tt0078748}/Alien (1979).mkv"), "movie"), {"imdb_id": 78748})
        self.assertEqual(ask(Path("M/Alien (1979)/Alien (1979).mkv"), "movie"),
                         {"query": "alien", "year": 1979, "type": "movie"})
        self.assertEqual(ask(Path("TV/Lost (2004) [tmdbid-4607]/Season 01/Lost - S01E03 - Tabula Rasa.mkv"), "episode"),
                         {"season_number": 1, "episode_number": 3, "parent_tmdb_id": 4607})
        self.assertEqual(ask(Path("TV/Lost/Lost - S01E03 - Tabula Rasa.mkv"), "episode"),
                         {"season_number": 1, "episode_number": 3, "query": "lost", "type": "episode"})

    def test_order(self):
        def a(i, **more):
            return {"language": "da", "files": [{"file_id": i}], "release": "", "download_count": 0, **more}
        found = [a(1, download_count=900), a(2, release="Alien.1080p.BluRay"), a(3, ai_translated=True),
                 a(4, files=[{"file_id": 4}, {"file_id": 5}]), a(6, from_trusted=True), a(7, language="no")]
        self.assertEqual([x["files"][0]["file_id"] for x in opensubs.in_order(found, "bluray")], [2, 6, 1])


class FakeSite:
    """OpenSubtitles.com, with `files` {id: srt text}."""

    def __init__(self, files, refuse=None):
        self.files, self.refuse, self.calls = files, refuse, []

    def __call__(self, url, data, headers, timeout):
        self.calls.append((url, json.loads(data) if data and "google" not in url else None, headers))
        if "/subtitles?" in url:
            return json.dumps({"data": [{"attributes": {"language": "da", "release": f"r{i}", "download_count": -i,
                                                        "files": [{"file_id": i}]}} for i in self.files]}).encode()
        if "translate.googleapis" in url:
            text = urllib.parse.parse_qs(data.decode())["q"][0]
            return json.dumps([[["\n".join("oversat " + x for x in text.split("\n"))]]]).encode()
        if url.endswith("/login"):
            return json.dumps({"token": "T", "base_url": "vip-api.opensubtitles.com"}).encode()
        if url.endswith("/download"):
            if self.refuse:
                raise urllib.error.HTTPError(url, self.refuse[0], "no", {}, io.BytesIO(json.dumps(self.refuse[1]).encode()))
            return json.dumps({"link": f"https://dl.example/{json.loads(data)['file_id']}"}).encode()
        return self.files[int(url.rsplit("/", 1)[1])].encode()


class SiteTests(unittest.TestCase):
    def test_login_and_where_the_key_goes(self):
        fake = FakeSite({5: "x"})
        site = opensubs.Site("KEY", "me", "pw", fake)
        self.assertEqual(site.download(5), "x")
        login, down, link = fake.calls
        self.assertEqual(login[1], {"username": "me", "password": "pw"})
        self.assertTrue(down[0].startswith("https://vip-api.opensubtitles.com/api/v1/"))
        self.assertEqual((down[2]["Api-Key"], down[2]["Authorization"]), ("KEY", "Bearer T"))
        self.assertEqual(set(link[2]), {"User-Agent"})

    def test_refusals(self):
        later = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 7200))
        for refuse, wait in (((406, {"remaining": 0, "reset_time_utc": later}), 7260), ((403, {}), opensubs.AGAIN_KEY),
                             ((503, {}), opensubs.AGAIN)):
            with self.assertRaises(opensubs.NotNow) as c:
                opensubs.Site("K", fetch=FakeSite({}, refuse)).download(1)
            self.assertAlmostEqual(c.exception.wait, wait, delta=5)
        with self.assertRaises(opensubs.SubsError):
            opensubs.Site("K", fetch=FakeSite({}, (406, {"message": "invalid file_id"}))).download(1)


@unittest.skipUnless(shutil.which("mkvmerge") and shutil.which("mkvextract"), "needs MKVToolNix")
class FileTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.tool = Tool("mkvmerge", (shutil.which("mkvmerge"),))
        self.ref = speech(3)

    def film(self, name="Alien (1979)", *tracks):
        folder = self.dir / name
        folder.mkdir(exist_ok=True)
        args = []
        for n, (lang, times) in enumerate(tracks or [("eng", self.ref)]):
            f = self.dir / f"t{n}.srt"
            f.write_text(srt(times), encoding="utf-8")
            args += ["--language", f"0:{lang}", str(f)]
        subprocess.run(["mkvmerge", "-q", "-o", str(folder / f"{name}.mkv"), *args], check=True)
        return folder / f"{name}.mkv"

    def add(self, fake, film, key="K"):
        cfg = NS(opensubtitles=OpenSubtitlesConfig(api_key=key), translate=TranslateConfig(), state_dir=self.dir)
        return opensubs.add_danish(cfg, NS(mkvmerge=self.tool, subtitleedit=None), film, "movie", fetch=fake)

    def test_the_one_that_fits_is_put_beside_it(self):
        fake = FakeSite({1: srt(translated(speech(99), 1)), 2: srt([t - 12 for t in translated(self.ref, 2)])})
        film = self.film()
        self.assertEqual(self.add(fake, film), opensubs.ADDED)
        cues = opensubs.read_srt(film.with_name("Alien (1979).da.srt").read_text(encoding="utf-8"))
        exact = {round(t, 2) for t in self.ref}
        self.assertGreater(sum(round(c[0], 2) in exact for c in cues), 0.9 * len(cues))
        self.assertTrue(all(a[0] < b[0] and a[0] < a[1] for a, b in zip(cues, cues[1:])))
        self.assertIn("<i>", cues[0][2])
        with self.assertRaisesRegex(opensubs.AlreadyThere, "already"):
            self.add(fake, film)

    def test_none_fits_so_the_english_ones_are_translated(self):
        wrong = FakeSite({n: srt(translated(speech(90 + n), 1)) for n in range(1, 6)})
        film = self.film()
        self.assertEqual(self.add(wrong, film), opensubs.MACHINE)
        self.assertEqual(sum(u.endswith("/download") for u, _, _ in wrong.calls), 3)
        cues = opensubs.read_srt(film.with_name("Alien (1979).Danish (computer translated).da.srt").read_text(encoding="utf-8"))
        self.assertEqual(len(cues), len(self.ref))
        self.assertAlmostEqual(cues[50][0], self.ref[50], delta=0.002)
        self.assertTrue(cues[0][2].startswith("oversat "))
        with self.assertRaises(opensubs.AlreadyThere):
            self.add(wrong, film)

    def test_talk_without_danish_is_translated(self):
        lines = [t for t in translated(self.ref, 2) if not 3000 < t < 3100]
        fake, film = FakeSite({2: srt(lines)}), self.film()
        self.assertEqual(self.add(fake, film), opensubs.FILLED)
        cues = opensubs.read_srt(film.with_name("Alien (1979).da.srt").read_text(encoding="utf-8"))
        extra = [c for c in cues if c[2].startswith("oversat")]
        self.assertGreater(len(extra), 5)
        self.assertTrue(all(2990 < c[0] < 3110 for c in extra))

    def test_the_best_of_them_is_taken(self):
        holes = [t for t in translated(self.ref, 2) if not 3000 < t < 3100]
        film = self.film()
        self.assertEqual(self.add(FakeSite({1: srt(holes), 2: srt(translated(self.ref, 4))}), film), opensubs.ADDED)

    def test_without_a_key_or_with_a_wrong_one(self):
        fake = FakeSite({1: srt(self.ref)})
        self.assertEqual(self.add(fake, self.film("A"), key=""), opensubs.MACHINE)
        self.assertFalse(any("opensubtitles" in u for u, _, _ in fake.calls))
        self.assertEqual(self.add(FakeSite({1: srt(self.ref)}, (403, {})), self.film("B")), opensubs.MACHINE)

    def test_nothing_to_translate_either(self):
        with self.assertRaisesRegex(opensubs.SubsError, "no English subtitles"):
            self.add(FakeSite({}), self.film("Fr", ("fre", self.ref)))
        with self.assertRaises(opensubs.AlreadyThere):
            self.add(FakeSite({}), self.film("Matador", ("eng", self.ref), ("dan", self.ref)))

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_an_mp4(self):
        mkv = self.film()
        mp4 = mkv.with_name("Dvd.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=1:d=6100", "-i", str(mkv), "-map", "0:v",
                        "-map", "1:s", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng", str(mp4)], check=True)
        self.assertEqual(self.add(FakeSite({}), mp4), opensubs.MACHINE)

    def finder(self, fake, picked=opensubs.DUE, **job):
        queue = EncodeQueue(self.dir / "queue.json")
        j = queue.add(Job(src="x", dst=str(self.film()), preset_file="", preset_name="", danish=picked, **job))
        j.status = DONE
        cfg = NS(opensubtitles=OpenSubtitlesConfig(api_key="K"), translate=TranslateConfig(), state_dir=self.dir)
        self.told = []
        finder = opensubs.Finder(queue, cfg, NS(mkvmerge=self.tool, subtitleedit=None), lambda j, words: self.told.append(words))
        finder.fetch = fake
        finder.kick()
        if finder._thread:
            finder._thread.join(60)
        return j, finder

    def test_by_itself_after_the_encode(self):
        j, _ = self.finder(FakeSite({2: srt(translated(self.ref, 2))}))
        self.assertEqual((j.danish, self.told), (opensubs.ADDED, ["It now has Danish subtitles from OpenSubtitles.com."]))

    def test_a_translation_is_told(self):
        j, _ = self.finder(FakeSite({}))
        self.assertEqual(j.danish, opensubs.MACHINE)
        self.assertIn("translated by a computer", self.told[0])

    def test_one_you_didnt_pick_is_left_alone(self):
        fake = FakeSite({2: srt(translated(self.ref, 2))})
        j, _ = self.finder(fake, picked="")
        self.assertEqual((j.danish, fake.calls), ("", []))

    def test_the_limit_is_waited_out(self):
        fake = FakeSite({2: srt(translated(self.ref, 2))}, (406, {"remaining": 0}))
        j, finder = self.finder(fake)
        self.assertEqual(j.danish, opensubs.DUE)
        calls = len(fake.calls)
        finder.kick()
        finder._thread.join(60)
        self.assertEqual(len(fake.calls), calls)             # not asked again yet
        fake.refuse, finder._not_before = None, 0.0
        finder.kick()
        finder._thread.join(60)
        self.assertEqual(j.danish, opensubs.ADDED)

    def test_closing_discrip_leaves_it_for_the_next_time(self):
        with mock.patch.object(opensubs, "add_danish", side_effect=opensubs.translator.Stopped("closed")):
            j, _ = self.finder(FakeSite({}))
        self.assertEqual((j.danish, self.told), (opensubs.DUE, []))

    def test_a_name_that_isnt_settled_waits(self):
        fake = FakeSite({2: srt(translated(self.ref, 2))})
        j, _ = self.finder(fake, names_due=True)
        self.assertEqual((j.danish, fake.calls), (opensubs.DUE, []))


class WindowTests(_Window):
    def test_the_message_says_what_a_computer_did(self):
        from unittest.mock import patch
        win, shown = self.open(), []
        win._background = lambda text, work, done, status: done(result)
        end = " The subtitles are in a file next to the movie. Jellyfin will show them after its next library scan."
        for result in (opensubs.ADDED, opensubs.FILLED, opensubs.MACHINE):
            with patch("discrip.gui.mainwindow.QMessageBox.information", lambda *a: shown.append(a[2])):
                win.find_danish("Alien (1979).mkv")
        self.assertEqual(shown[0], "Alien (1979).mkv now has Danish subtitles from OpenSubtitles.com." + end)
        self.assertEqual(shown[1], "Alien (1979).mkv now has Danish subtitles from OpenSubtitles.com. Some lines were missing "
                         "from the Danish subtitles. A computer translated those lines, so they may sound a little strange." + end)
        self.assertEqual(shown[2], "Alien (1979).mkv now has Danish subtitles translated by a computer from the English ones, "
                         "because no Danish subtitles from OpenSubtitles.com could be used for this movie. They may sound a "
                         "little strange." + end)
        with patch("discrip.gui.mainwindow.QMessageBox.information", lambda *a: shown.append(a[2])):
            result = opensubs.ADDED
            win.find_danish("Lost S01E02.mkv")
        self.assertIn("Lost S01E02.mkv now has", shown[3])
        self.assertIn("next to the episode", shown[3])

    def test_picking_on_the_disc_and_in_the_queue(self):
        win = self.open()
        win.start_encoder = lambda: None
        a = win.queue.add(Job(src="a", dst="Alien.mkv", preset_file="", preset_name="", label="Alien", status="held"))
        win._disc = {"name": "Alien", "label": "Alien", "kind": "movie", "jobs": [a.id], "stage": "encode"}
        win.danish_this_disc()
        self.assertEqual((a.danish, win._disc["danish"]), ("due", True))
        self.assertIn("after the encode", win.studio_danish_btn.text())
        self.assertIn("Danish subtitles are looked for after the encode", win._queue_cells(a)[0][6])
        late = win.queue.add(Job(src="b", dst="Extra cut.mkv", preset_file="", preset_name="", label="b", status="held"))
        win._on_disc_ripped(NS(jobs=[a, late], label="Alien", note="", season_done=""))
        self.assertEqual(late.danish, "due")
        win.danish_this_disc()
        self.assertEqual((a.danish, late.danish), ("", ""))


if __name__ == "__main__":
    unittest.main()
