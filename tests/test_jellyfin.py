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

from discrip import config, jellyfin, mailer, serverfilms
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


class Server:
    def __init__(self):
        self.asked, self.admin, self.moved, self.plain, self.no = [], False, "", False, None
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
                if me.moved:
                    return self.say(302, Location=me.moved + self.path)
                if (body["Username"], body["Pw"]) != ("DiscRip", "right"):
                    return self.say(401)
                self.say(200, {"AccessToken": "tok", "User": {"Id": "u1", "Policy": {"IsAdministrator": me.admin}}})

            def do_GET(self):
                me.asked.append(("GET", self.path))
                q = parse_qs(urlparse(self.path).query)
                if 'Token="tok"' not in self.headers["Authorization"] or q["userId"] != ["u1"]:
                    return self.say(401)
                a, n = int(q["StartIndex"][0]), int(q["Limit"][0])
                self.say(200, {"Items": FILMS[a:a + n], "TotalRecordCount": len(FILMS)})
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
        with mock.patch.object(jellyfin, "PAGE", 2):
            got = serverfilms.refresh(self.cfg)["films"]
        self.assertEqual({f["name"]: f["kinds"] for f in got}, {
            "Alien": ["DVD"], "Dune": ["Blu-ray", "DVD"], "Frost": ["Blu-ray"], "Heat": ["Blu-ray"]})
        self.assertEqual(next(f for f in got if f["name"] == "Dune")["files"], ["Dune.mkv", "Dune - DVD.mp4"])
        self.assertEqual(serverfilms.find(got, "Frozen", 2013)["name"], "Frost")         # by its original title
        self.assertEqual(serverfilms.find(got, "heat", 1995)["name"], "Heat")
        self.assertEqual(serverfilms.have(self.cfg, "Whatever", None, 348), (["DVD"], "on your server"))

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
        self.assertNotIn("administrator", said)
        self.server.admin = True
        self.assertIn("administrator", jellyfin.try_it(self.server.url, "DiscRip", "right"))
        with self.assertRaises(jellyfin.JellyfinError):
            jellyfin.try_it("", "DiscRip", "right")

    def test_jellyfin_wins_over_the_folder_and_blank_is_off(self):
        self.cfg.behavior.server_films = "Z:/Movies"
        self.assertIn("Jellyfin", serverfilms.source(self.cfg))
        self.cfg.jellyfin.address = ""
        self.assertEqual(serverfilms.source(self.cfg), "Z:/Movies")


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
        f.close()


for _n in [n for n in dir(WindowFitTests) if n.startswith("test_")]:
    setattr(JellyfinSettingsTests, _n, None)
del WindowFitTests

if __name__ == "__main__":
    unittest.main()
