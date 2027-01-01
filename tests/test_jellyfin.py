"""The films in Jellyfin: only asked for, never changed, and used to spot a film you already have."""

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock
from urllib.parse import parse_qs, urlparse

from discrip import config, jellyfin, mailer, pipeline, series, serverfilms
from tests.test_pipeline import SERIES_DISC, Base, ScriptedUI
from tests.test_window_fit import WindowFitTests


def film(name, year, tmdb, *paths, **more):
    # the shape a real Jellyfin 10.11 answers with (tried 2026-12-29)
    return {"Name": name, "ProductionYear": year, "ProviderIds": {"Tmdb": str(tmdb)} if tmdb else {}, "Path": paths[0],
            "MediaSources": [{"Path": p, "Container": p.rsplit(".", 1)[-1]} for p in paths], **more}


FILMS = [film("Alien", 1979, 348, "/data/Movies/Alien (1979)/Alien (1979).mp4"),
         film("Dune", 1984, 841, "/data/Movies/Dune/Dune.mkv", "/data/Movies/Dune/Dune - DVD.mp4"),
         film("Frost", 2013, None, r"D:\Movies\Frozen\Frozen (2013).MKV", OriginalTitle="Frozen"),
         film("Heat (1995) [tmdbid-949]", None, None, "/data/Movies/Heat.mkv"),
         film("Old", 1950, None, "/data/Movies/Old.avi")]

SHOWS = [{"Id": "s1", "Name": "Matador", "ProductionYear": 1978, "ProviderIds": {"Tmdb": "1234"}},
         {"Id": "s2", "Name": "Huset", "ProductionYear": 2001, "ProviderIds": {}, "OriginalTitle": "The House"},
         {"Id": "s3", "Name": "Empty", "ProductionYear": 2001, "ProviderIds": {}}]


def episode(show, path, season=None, number=None, **more):
    return {"SeriesId": show, "Path": path, "ParentIndexNumber": season, "IndexNumber": number, **more}


EPISODES = [episode("s1", "/tv/Matador/S1.E1 ∙ Skellet.mkv", 1, 1), episode("s1", "/tv/Matador/S1.E2 ∙ Genboen.mkv", 1, 2),
            episode("s1", "/tv/Matador/Matador S02E03-E04.mp4", 9, 9),         # your own numbers win
            episode("s2", r"T:\Huset\Pilot.mkv", 1, 1, IndexNumberEnd=2), episode("s2", "/tv/Huset/x.mkv"),
            episode("s3", None, 1, 1)]                                       # missing: no file


class Server:
    def __init__(self):
        self.asked, self.admin, self.moved, self.plain, self.no, self.empty = [], False, "", False, None, False
        self.id, self.kept = "srv1", {"CustomPrefs": {"chromecastVersion": "stable"}, "Client": "DiscRip"}
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def say(self, code, body=None, **headers):
                self.send_response(code)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(b"<html>" if me.plain else json.dumps(body).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                me.asked.append(("POST", self.path))
                me.agent = self.headers["User-Agent"]
                if me.no:
                    code, text, headers = me.no
                    self.send_response_only(code)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(text.encode())
                    return None
                if self.path.startswith("/DisplayPreferences/"):
                    me.kept = body
                    self.send_response(204)                          # as Jellyfin 12.3: no text at all
                    return self.end_headers()
                if me.moved:
                    return self.say(302, Location=me.moved + self.path)
                if (body["Username"], body["Pw"]) != ("DiscRip", "right"):
                    return self.say(401)
                self.say(200, {"AccessToken": "tok", "ServerId": me.id, "User": {"Id": "u1", "Policy": {"IsAdministrator": me.admin}}})

            def do_GET(self):
                me.asked.append(("GET", self.path))
                q = parse_qs(urlparse(self.path).query)
                if 'Token="tok"' not in self.headers["Authorization"] or q["userId"] != ["u1"]:
                    return self.say(401)
                if self.path.startswith("/DisplayPreferences/"):
                    return self.say(200, me.kept)
                a, n = int(q["StartIndex"][0]), int(q["Limit"][0])
                every = {"Movie": FILMS, "Series": SHOWS, "Episode": EPISODES}[q["IncludeItemTypes"][0]]
                if me.empty:
                    every = []
                self.say(200, {"Items": every[a:a + n], "TotalRecordCount": len(every)})
        self.http = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


class JellyfinTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)
        self.server = Server()
        self.addCleanup(self.server.close)
        self.cfg = NS(state_dir=self.dir / "state", behavior=NS(server_films=""),
                      paths=NS(output_dir=self.dir / "Movies"),
                      jellyfin=NS(address=self.server.url + "/web/#/home", username="DiscRip"))
        mailer.save_password(self.cfg.state_dir, "right", jellyfin.PASSWORD_FILE)
        jellyfin._refused.clear()

    def test_address(self):
        for typed in ("192.168.1.10:8096", "http://192.168.1.10:8096/", "http://192.168.1.10:8096/web/index.html#!/home",
                      " 192.168.1.10:8096/web/#/home "):
            self.assertEqual(jellyfin.address(typed), "http://192.168.1.10:8096")
        self.assertEqual(jellyfin.address("https://tv.example/jellyfin/web/"), "https://tv.example/jellyfin")
        self.assertEqual(jellyfin.address(" "), "")

    def test_list(self):
        with mock.patch.object(jellyfin, "PAGE", 2), mock.patch.object(jellyfin, "EPISODES", 4):
            got = serverfilms.refresh(self.cfg)["films"]
        self.assertEqual({f["name"]: f["kinds"] for f in got}, {
            "Alien": ["DVD"], "Dune": ["Blu-ray", "DVD"], "Frost": ["Blu-ray"], "Heat": ["Blu-ray"]})
        self.assertEqual(next(f for f in got if f["name"] == "Dune")["files"], ["Dune.mkv", "Dune - DVD.mp4"])
        self.assertEqual(serverfilms.find(got, "Frozen", 2013)["name"], "Frost")         # by its original title
        self.assertEqual(serverfilms.find(got, "heat", 1995)["name"], "Heat")
        self.assertEqual(serverfilms.have(self.cfg, "Whatever", None, 348), (["DVD"], "on your server"))

    def test_answers_are_the_same_on_every_pc(self):
        from discrip import showlinks
        from discrip.showfilm import SEASON, Place
        home, other = self.cfg, NS(**{**vars(self.cfg), "state_dir": self.dir / "other"})
        mailer.save_password(other.state_dir, "right", jellyfin.PASSWORD_FILE)
        there = lambda cfg: {a["film"]: a["place"] and a["place"]["season"] for a in showlinks.load(cfg.state_dir)}
        say = lambda cfg, film, season, **more: showlinks.remember(
            cfg.state_dir, film, 2000, "Show", Place("Show", SEASON, season) if season else None, **more)
        say(home, "A", 1)
        say(home, "B", None)
        self.assertEqual((showlinks.share(home), showlinks.share(other)), ("", ""))
        self.assertEqual(there(other), {"A": 1, "B": None})
        self.assertEqual(self.server.kept["CustomPrefs"]["chromecastVersion"], "stable")
        say(other, "A", 2)                                               # the newest wins, and one you took back stays away
        showlinks.forget(other.state_dir, "B", 2000, "Show")
        say(other, "C", 3)
        say(home, "C", 1, itself=True)                                   # DiscRip's own pick never beats yours
        for cfg in (other, home, other):
            self.assertEqual(showlinks.share(cfg), "")
            self.assertEqual(there(cfg), {"A": 2, "C": 3})
        posts = self.server.asked.count(("POST", next(p for m, p in self.server.asked if m == "POST" and "Display" in p)))
        showlinks.share(home)
        self.assertEqual(posts, sum("Display" in p and m == "POST" for m, p in self.server.asked))      # nothing new: nothing sent
        self.server.kept["CustomPrefs"]["answers"] = "not json"          # a broken list takes nothing away
        showlinks.share(home)
        self.assertEqual(there(home), {"A": 2, "C": 3})
        self.assertIn('"A"', self.server.kept["CustomPrefs"]["answers"])

    def test_another_jellyfin_has_its_own_answers(self):
        from discrip import showlinks
        films = lambda: [a["film"] for a in showlinks.load(self.cfg.state_dir)]
        showlinks.remember(self.cfg.state_dir, "A", 2000, "Show", None)
        showlinks.share(self.cfg)
        mine, self.server.id, self.server.kept = self.server.kept, "srv2", {"CustomPrefs": None}
        showlinks.share(self.cfg)
        self.assertEqual((films(), self.server.kept["CustomPrefs"]), ([], None))
        showlinks.remember(self.cfg.state_dir, "B", 2000, "Show", None)
        showlinks.share(self.cfg)
        self.server.id, self.server.kept = "srv1", mine
        showlinks.share(self.cfg)
        self.assertEqual(films(), ["A"])
        self.server.no = (503, "down", {})
        showlinks.remember(self.cfg.state_dir, "C", 2000, "Show", None)   # the server is off: kept here
        self.assertTrue(showlinks.share(self.cfg))
        self.assertEqual(films(), ["A", "C"])
        showlinks.share_soon(self.cfg, 0)
        self.server.no = None
        for _ in range(200):
            showlinks.share_soon(self.cfg, 0)
            if '"C"' in self.server.kept["CustomPrefs"]["answers"]:
                break
            threading.Event().wait(0.02)
        self.assertIn('"C"', self.server.kept["CustomPrefs"]["answers"])
        while showlinks._sending.locked():
            threading.Event().wait(0.02)

    def test_shows(self):
        got = serverfilms.refresh(self.cfg)["shows"]
        self.assertEqual([(s["name"], s["seasons"]) for s in got], [
            ("Huset", {"1": {"1": ["Blu-ray"], "2": ["Blu-ray"]}}),
            ("Matador", {"1": {"1": ["Blu-ray"], "2": ["Blu-ray"]}, "2": {"3": ["DVD"], "4": ["DVD"]}})])
        self.assertEqual(set(got[1]["each"]), {"1.1", "1.2", "2.3"})                         # two in one file count once
        there = serverfilms.episodes(self.cfg, "Whatever", None, 1234)
        self.assertEqual(there[2, 3], {"DVD"})
        self.assertEqual(serverfilms.worth_keeping(there, "bluray"), {(1, 1), (1, 2)})
        self.assertEqual(len(serverfilms.worth_keeping(there, "dvd")), 4)
        self.assertEqual(len(serverfilms.episodes(self.cfg, "The House", 2001, 77)), 2)      # by its original name
        self.assertEqual(serverfilms.episodes(self.cfg, "Matador", 1999), {})                # another year
        self.assertEqual(serverfilms.episodes(self.cfg, "Matador", 1978, 99), {})            # another show's number

    def test_a_list_from_before_shows_is_fetched_again(self):
        data = serverfilms.refresh(self.cfg)
        del data["shows"], data["list"]
        (self.cfg.state_dir / serverfilms.FILE).write_text(json.dumps(data))
        self.assertTrue(serverfilms.episodes(self.cfg, "Matador", 1978))

    def test_an_empty_list_is_asked_for_again(self):
        self.server.empty = True                             # the user didn't see the libraries yet
        self.assertEqual(serverfilms.films(self.cfg), [])
        self.server.empty = False
        self.assertEqual(len(serverfilms.films(self.cfg)), 4)

    def test_words(self):
        self.assertEqual(serverfilms.codes({(1, 1), (1, 2), (1, 3), (1, 5), (2, 7)}), "S01 E01-E03, E05 and S02 E07")
        there = {(1, 1): {"DVD"}, (1, 2): {"DVD"}}
        self.assertEqual(serverfilms.episodes_question("Lost", set(there), there, True, "dvd"),
                         "You already have Lost S01 E01-E02 from DVD, in Jellyfin. Rip them again?")
        there = {(1, 1): {"Blu-ray"}}
        said = serverfilms.episodes_question("Lost", set(there), there, False, "dvd")
        self.assertIn("poorer picture. Rip only the rest", said)

    def test_it_only_logs_in_and_asks_for_films(self):
        serverfilms.refresh(self.cfg)
        self.assertEqual({(m, p.split("?")[0]) for m, p in self.server.asked},
                         {("POST", "/Users/AuthenticateByName"), ("GET", "/Items")})

    def test_the_password_is_in_no_file_but_its_own(self):
        serverfilms.refresh(self.cfg)
        self.assertNotIn("right", (self.cfg.state_dir / serverfilms.FILE).read_text())

    def test_last_list_while_the_server_sleeps(self):
        serverfilms.refresh(self.cfg)
        with mock.patch.object(jellyfin, "_open", side_effect=OSError("away")):
            data = serverfilms.refresh(self.cfg)
        self.assertEqual(len(data["films"]), 4)
        self.assertIn("can't be reached", data["problem"])
        self.assertNotIn("problem", serverfilms.load(self.cfg.state_dir))

    def test_wrong_password_is_tried_once(self):
        mailer.save_password(self.cfg.state_dir, "wrong", jellyfin.PASSWORD_FILE)
        for _ in range(3):
            self.assertIn("username or password", serverfilms.refresh(self.cfg)["problem"])
        self.assertEqual(len(self.server.asked), 1)
        serverfilms.refresh(self.cfg, asked=True)                       # you pressed Look again
        self.assertEqual(len(self.server.asked), 2)
        mailer.save_password(self.cfg.state_dir, "right", jellyfin.PASSWORD_FILE)
        self.assertEqual(len(serverfilms.refresh(self.cfg)["films"]), 4)

    def test_password_goes_nowhere_else(self):
        other = Server()
        self.addCleanup(other.close)
        self.server.moved = other.url
        self.assertIn(other.url + " in Settings", serverfilms.refresh(self.cfg)["problem"])
        self.assertEqual(other.asked, [])

    def test_it_says_who_it_is(self):
        serverfilms.refresh(self.cfg)
        self.assertTrue(self.server.agent.startswith("DiscRip/"))       # Cloudflare turns "Python-urllib" away

    def test_who_said_no(self):
        def said(code, text, **headers):
            self.server.no = (code, text, headers)
            jellyfin._refused.clear()
            return serverfilms.refresh(self.cfg)["problem"]
        self.assertIn("Allow remote connections", said(403, "Error processing request."))       # Jellyfin's own words
        self.assertIn("Cloudflare in front of Jellyfin stops DiscRip", said(403, "error code: 1010", Server="cloudflare"))
        self.assertIn("(error 1010)", said(403, "error code: 1010", Server="cloudflare"))
        self.assertIn("Something in front", said(403, "<html>403 Forbidden</html>", Server="nginx"))
        self.assertIn("username or password", said(401, "Error processing request."))
        self.assertIn("username or password", said(401, "Error processing request.", Server="cloudflare"))
        self.server.no = None                                           # a no from in front isn't held against the login
        self.assertEqual(len(serverfilms.refresh(self.cfg, asked=True)["films"]), 4)

    def test_a_login_page_in_front(self):
        self.server.no = (302, "", {"Location": "https://me.cloudflareaccess.com/login"})
        self.assertIn("sends DiscRip on to me.cloudflareaccess.com", serverfilms.refresh(self.cfg)["problem"])

    def test_not_jellyfin(self):
        self.server.plain = True
        self.assertIn("not like Jellyfin", serverfilms.refresh(self.cfg)["problem"])

    def test_try_it(self):
        said = jellyfin.try_it(self.server.url, "DiscRip", "right")
        self.assertIn("4 films: 3 on Blu-ray (MKV) and 1 only from DVD (MP4)", said)
        self.assertIn("2 TV shows with 6 episodes", said)
        self.assertNotIn("administrator", said)
        self.assertNotIn("sees no", said)
        self.server.empty = True
        self.assertIn("The login works.\n\nThis user sees no films and TV shows.",
                      jellyfin.try_it(self.server.url, "DiscRip", "right"))
        self.server.empty = False
        self.server.admin = True
        self.assertIn("administrator", jellyfin.try_it(self.server.url, "DiscRip", "right"))
        with self.assertRaises(jellyfin.JellyfinError):
            jellyfin.try_it("", "DiscRip", "right")

    def test_jellyfin_wins_over_the_folder_and_blank_is_off(self):
        self.cfg.behavior.server_films = "Z:/Movies"
        self.assertIn("Jellyfin", serverfilms.source(self.cfg))
        self.cfg.jellyfin.address = ""
        self.assertEqual(serverfilms.source(self.cfg), "Z:/Movies")


class DiscOfAShowTests(Base):
    """A disc with episodes 1 to 4 of Matador, and what Jellyfin has of them."""

    def setUp(self):
        super().setUp()
        self.store = series.SessionStore(self.cfg.state_dir)
        self.store.start("Matador", 1)
        self.there = {}
        p = mock.patch.object(serverfilms, "episodes", lambda *a: dict(self.there))
        p.start()
        self.addCleanup(p.stop)

    def rip(self, kind, answer, volume="MATADOR_D1", **ui):
        self.use_disc({**SERIES_DISC, "volume": volume, "type": "DVD disc" if kind == "dvd" else "Blu-ray disc"})
        ui = ScriptedUI(confirm=answer, **ui)
        r = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(), ui)
        return [Path(j.dst).stem[-6:] for j in r.jobs], [q for k, q in ui.asked if "in Jellyfin" in q], r

    def have(self, *numbers, kind="Blu-ray"):
        self.there = {(1, n): {kind} for n in numbers}

    def test_nothing_there(self):
        self.assertEqual(self.rip("bluray", False)[:2], (["S01E01", "S01E02", "S01E03", "S01E04"], []))

    def test_all_there(self):
        self.have(1, 2, 3, 4)
        jobs, asked, r = self.rip("bluray", False)
        self.assertEqual((jobs, asked), ([], ["You already have Matador S01 E01-E04 on Blu-ray, in Jellyfin. "
                                              "Rip them again?"]))
        self.assertIn("already have", r.skipped)
        self.assertEqual(self.store.active().next_episode, 5)                # the next disc goes on after it
        jobs, asked, _ = self.rip("bluray", True)                            # the same disc: its own numbers, asked again
        self.assertEqual((jobs, len(asked)), (["S01E01", "S01E02", "S01E03", "S01E04"], 1))

    def test_some_there(self):
        self.have(1, 4)
        jobs, asked, _ = self.rip("bluray", True)
        self.assertEqual(jobs, ["S01E02", "S01E03"])
        self.assertIn("E01, E04 on Blu-ray, in Jellyfin. Rip only the rest", asked[0])
        s = self.store.active()
        self.assertEqual(s.next_episode, 5)
        self.assertEqual(next(iter(s.discs.values()))["episodes"], [1, 2, 3, 4])

    def test_some_there_and_all_wanted(self):
        self.have(1)
        self.assertEqual(len(self.rip("bluray", False)[0]), 4)

    def test_nobody_to_ask_rips(self):
        self.have(1, 2, 3, 4)
        self.assertEqual(len(self.rip("bluray", None)[0]), 4)

    def test_bluray_of_episodes_from_dvd(self):
        self.have(1, 2, 3, 4, kind="DVD")
        self.assertEqual(self.rip("bluray", False)[1], [])

    def test_dvd_of_episodes_from_dvd(self):
        self.have(1, 2, 3, 4, kind="DVD")
        self.assertIn("from DVD, in Jellyfin", self.rip("dvd", False)[1][0])

    def test_moved_to_the_server_isnt_missing(self):
        self.rip("bluray", True)
        s = self.store.active()
        s.episode_titles = {str(n): f"Episode {n}" for n in range(1, 9)}
        s.next_episode = 9
        self.store.save(s)
        self.have(*range(1, 9))
        ui = ScriptedUI(confirm=False)
        r = pipeline.rip_disc(self.cfg, self.tools, self.queue, pipeline.RipOptions(), ui)
        self.assertEqual(r.skipped, "already ripped in this session")
        self.assertFalse([q for _, q in ui.asked if "missing from your library" in q])


class JellyfinSettingsTests(WindowFitTests):
    def test_settings_and_window(self):
        from discrip.gui import dialogs
        from discrip.gui.serverfilmsdialog import ServerFilmsDialog
        server = Server()
        self.addCleanup(server.close)
        win = self.open()
        d = dialogs.SettingsDialog(win.cfg.source, win, win.cfg.state_dir)
        d.set_value(("jellyfin", "address"), server.url)
        d.set_value(("jellyfin", "username"), "DiscRip")
        d.jellyfin_edit.setText("right")
        with mock.patch.object(dialogs.QMessageBox, "information") as info:
            d.jellyfin_try.click()
        self.assertIn("It works", info.call_args[0][2])
        own = config.user_config_dir() / jellyfin.PASSWORD_FILE
        self.assertFalse(own.is_file())                                 # Try it saves nothing
        self.addCleanup(own.unlink, missing_ok=True)
        d._save()
        self.assertNotIn("right", Path(win.cfg.source).read_text(encoding="utf-8").split("[jellyfin]")[1][:200])
        self.assertTrue(own.is_file())
        win.cfg.jellyfin.address, win.cfg.jellyfin.username = server.url, "DiscRip"
        mailer.save_password(win.cfg.state_dir, "right", jellyfin.PASSWORD_FILE)
        f = ServerFilmsDialog(win.cfg)
        f._thread.join(10)
        f._looked()
        self.assertEqual(f.table.rowCount(), 4)
        f.which.setCurrentIndex(4)
        self.assertEqual([x["name"] for x in f.shown()], ["Dune"])
        f.which.setCurrentIndex(5)
        self.assertEqual([x["name"] for x in f.shown()], ["Huset", "Matador"])
        self.assertEqual(f.table.item(1, 2).text(), "Blu-ray (MKV) and DVD (MP4)")
        self.assertIn("S02 E03-E04: DVD (MP4)", f.table.item(1, 0).toolTip())
        self.assertIn("2 TV shows", f.said.text())
        f.close()


for _n in [n for n in dir(WindowFitTests) if n.startswith("test_")]:
    setattr(JellyfinSettingsTests, _n, None)
del WindowFitTests, Base

if __name__ == "__main__":
    unittest.main()
