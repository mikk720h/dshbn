import json
import os
import random
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from discrip import makemkv
from discrip.config import LanguagesConfig
from discrip.discid import content_hash, hash_mounted_disc
from discrip.mkvsettings import (BACKUP_NAME, ConfFileSettings, SettingsOverride, make_profile,
                                 recover_pending)
from discrip.robot import ProgressState, parse_info, parse_line, split_fields
from discrip.selection import build_selection, predict_tracks, validate_selection
from discrip.thediscdb import TREE_URL, DbDisc, TheDiscDB, parse_repo_disc
from discrip.titlepick import (KnownDiscs, TitlePickError, find_play_all, match_db_titles, pick_titles, remember,
                               segment_chains)
from discrip.verify import VerifyError, verify_file
from tests.helpers import FIXTURES, make_disc, make_title, stub_tool

LANGS = LanguagesConfig()
ALIEN_HASH = "394AD63181B2C0A626214D317EA984F8"


def alien_info():
    return parse_info((FIXTURES / "makemkv-alien-1.18.4.txt").read_text(encoding="utf-8").splitlines())


def alien_db():
    raw = json.loads((FIXTURES / "thediscdb/alien-2013-blu-ray-disc01.json").read_text())
    return DbDisc(ALIEN_HASH, "Alien", 1979, "Movie", "Blu-ray", "Disc 1", "Blu-ray", parse_repo_disc(raw))


# --------------------------------------------------------------------------- robot parser

class RobotParserTests(unittest.TestCase):
    def test_split_fields_quotes_and_escapes(self):
        self.assertEqual(split_fields('1,2,"a, b","say \\"hi\\""'), ["1", "2", "a, b", 'say "hi"'])
        self.assertEqual(parse_line('TCOUNT:3'), ("TCOUNT", ["3"]))
        self.assertIsNone(parse_line("random text"))

    def test_real_makemkv_log(self):
        info = alien_info()
        self.assertEqual(info.label, "ALIEN_WW")
        self.assertEqual(info.title_count, 74)
        self.assertEqual(info.version, "1.18.4")
        t = info.titles[1]
        self.assertEqual((t.id, t.source_file, t.duration, t.chapters, t.size_bytes),
                         (1, "00800.mpls", 6997, 32, 32532436992))
        self.assertEqual(t.segment_count, 31)
        self.assertEqual(t.segments[:3], [983, 985, 984])
        audio = [s for s in t.streams if s.type == "audio"]
        self.assertTrue(audio[0].flags & 1024)     # DTS-HD MA "has core"
        self.assertTrue(audio[1].is_core)         # its DTS core (flags 2304)

    def test_drives(self):
        lines = ['DRV:0,2,999,1,"BD-ROM X","MOVIE","/dev/sr0"', 'DRV:1,256,999,0,"","",""',
                 'DRV:2,0,999,0,"DVD Y","","/dev/sr1"']
        drives = [d for d in parse_info(lines).drives if d.present]
        self.assertEqual([(d.index, d.has_disc, d.disc_name) for d in drives], [(0, True, "MOVIE"), (2, False, "")])

    def test_progress(self):
        p = ProgressState()
        self.assertTrue(p.feed("PRGV:32768,16384,65536"))
        self.assertAlmostEqual(p.total, 0.25)
        self.assertTrue(p.feed('PRGC:5017,0,"Saving to MKV file"'))
        self.assertEqual(p.current_task, "Saving to MKV file")
        self.assertFalse(p.feed('MSG:1,0,0,"x","x"'))


# --------------------------------------------------------------------------- selection rule

class SelectionTests(unittest.TestCase):
    def test_plan_string(self):
        self.assertEqual(build_selection(LANGS),
                         "-sel:all,+sel:video,+sel:((audio|subtitle)&(dan|eng|nolang)),-sel:mvcvideo,-sel:core")

    def test_separate_lists_and_untagged(self):
        langs = LanguagesConfig(audio=["dan", "eng", "swe"], subtitles=["dan"], keep_untagged=False)
        self.assertEqual(build_selection(langs),
                         "-sel:all,+sel:video,+sel:(audio&(dan|eng|swe)),+sel:(subtitle&(dan)),-sel:mvcvideo,-sel:core")
        self.assertNotIn("subtitle", build_selection(LanguagesConfig(subtitles=[])))

    def test_validator(self):
        self.assertEqual(validate_selection(build_selection(LANGS)), [])
        self.assertEqual(validate_selection("-sel:all,+sel:(favlang|nolang|single),-sel:(havemulti|havecore),"
                                            "-sel:mvcvideo,=100:all,-10:favlang"), [])  # MakeMKV's own default
        self.assertTrue(validate_selection("+sel:(bogus)"))
        self.assertTrue(validate_selection("+sel:((audio)"))
        self.assertTrue(validate_selection("sel:audio"))

    def test_rule_keeps_only_wanted_tracks_in_fake_makemkv(self):
        """Run the generated rule through the stub's MakeMKV-style selection engine."""
        import tests.stubs.fake_makemkvcon as fake
        streams = fake.DISC["titles"][0]["streams"]
        selected = fake.apply_rule(build_selection(LANGS), streams, "dan")
        kept = [(s[0], s[1], s[4]) for s, k in zip(streams, selected) if k]
        self.assertEqual(kept, [
            ("Video", "", "MPEG-4 AVC"),
            ("Audio", "eng", "DTS-HD MA"), ("Audio", "dan", "DD"), ("Audio", "", "DD"), ("Audio", "eng", "DD"),
            ("Subtitles", "eng", "PGS"), ("Subtitles", "dan", "PGS"), ("Subtitles", "dan", "PGS"),
            ("Subtitles", "", "PGS"),
        ])  # no German, no MVC 3D video, no DTS core

    def test_prediction_matches_engine(self):
        info = parse_info(_run_stub_info())
        title = info.titles[0]
        decisions = predict_tracks(title, LANGS)
        import tests.stubs.fake_makemkvcon as fake
        engine = fake.apply_rule(build_selection(LANGS), fake.DISC["titles"][0]["streams"], "dan")
        self.assertEqual([d.keep for d in decisions], engine)


def _run_stub_info(*extra):
    from discrip import proc
    res = proc.capture(stub_tool("makemkvcon", "fake_makemkvcon.py").cmd("-r", "--minlength=0", *extra, "info", "disc:0"))
    return res.stdout.splitlines()


# --------------------------------------------------------------------------- settings backup/restore

class SettingsTests(unittest.TestCase):
    ORIGINAL = ('#\n# MakeMKV settings file\n#\n\napp_DestinationDir = "/home/x/Videos/"\n'
                'app_Key = "SECRET-KEY"\napp_DefaultSelectionString = "-sel:all,+sel:favlang"\n')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.conf = self.dir / "settings.conf"
        self.conf.write_text(self.ORIGINAL)
        self.state = self.dir / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def test_override_and_restore_keeps_other_keys(self):
        backend = ConfFileSettings(self.conf)
        with SettingsOverride(backend, {"app_DefaultSelectionString": "NEW", "app_PreferredLanguage": "dan"}, self.state):
            vals = backend.read(["app_DefaultSelectionString", "app_PreferredLanguage", "app_Key"])
            self.assertEqual(vals, {"app_DefaultSelectionString": "NEW", "app_PreferredLanguage": "dan",
                                    "app_Key": "SECRET-KEY"})
            self.assertTrue((self.state / BACKUP_NAME).is_file())
        self.assertEqual(self.conf.read_text(), self.ORIGINAL)  # byte-identical
        self.assertFalse((self.state / BACKUP_NAME).exists())

    def test_restore_on_exception(self):
        backend = ConfFileSettings(self.conf)
        with self.assertRaises(KeyboardInterrupt):
            with SettingsOverride(backend, {"app_DefaultSelectionString": "NEW"}, self.state):
                raise KeyboardInterrupt
        self.assertEqual(self.conf.read_text(), self.ORIGINAL)

    def test_crash_recovery_on_next_start(self):
        backend = ConfFileSettings(self.conf)
        ov = SettingsOverride(backend, {"app_DefaultSelectionString": "NEW"}, self.state)
        ov.__enter__()          # simulate being killed: no __exit__, no atexit
        import atexit
        atexit.unregister(ov.restore_now)
        self.assertIn("NEW", self.conf.read_text())
        self.assertTrue(recover_pending(self.state, backend))
        self.assertEqual(self.conf.read_text(), self.ORIGINAL)

    def test_no_restore_when_disabled(self):
        backend = ConfFileSettings(self.conf)
        with SettingsOverride(backend, {"app_DefaultSelectionString": "NEW"}, self.state, restore=False):
            pass
        self.assertIn('app_DefaultSelectionString = "NEW"', self.conf.read_text())

    def test_missing_file_is_created_and_removed_keys_restored(self):
        conf = self.dir / "new" / "settings.conf"
        backend = ConfFileSettings(conf)
        with SettingsOverride(backend, {"app_PreferredLanguage": "dan"}, self.state):
            self.assertEqual(backend.read(["app_PreferredLanguage"])["app_PreferredLanguage"], "dan")
        self.assertIsNone(backend.read(["app_PreferredLanguage"])["app_PreferredLanguage"])

    def test_registry_backend_with_fake_winreg(self):
        store = {}

        class FakeKey:
            def __enter__(self): return self
            def __exit__(self, *a): return False

        fake = mock.MagicMock()
        fake.HKEY_CURRENT_USER = "HKCU"
        fake.OpenKey.return_value = FakeKey()
        fake.CreateKeyEx.return_value = FakeKey()

        def query(h, k):
            if k not in store:
                raise FileNotFoundError(k)
            return store[k], 1
        fake.QueryValueEx.side_effect = query
        fake.SetValueEx.side_effect = lambda h, k, _r, _t, v: store.__setitem__(k, v)
        fake.DeleteValue.side_effect = lambda h, k: store.pop(k) if k in store else (_ for _ in ()).throw(FileNotFoundError())
        store["app_DefaultSelectionString"] = "USER-RULE"
        with mock.patch.dict("sys.modules", {"winreg": fake}):
            from discrip.mkvsettings import RegistrySettings
            backend = RegistrySettings()
            with SettingsOverride(backend, {"app_DefaultSelectionString": "NEW", "app_PreferredLanguage": "dan"}, self.state):
                self.assertEqual(store, {"app_DefaultSelectionString": "NEW", "app_PreferredLanguage": "dan"})
        self.assertEqual(store, {"app_DefaultSelectionString": "USER-RULE"})

    def test_profile_generation(self):
        xml = ('<profile><name lang="mogz">:5086</name><profileSettings app_DefaultSelectionString="x"/>'
               '<trackSettings input="default"><output outputSettingsName="copy" '
               'defaultSelection="$app_DefaultSelectionString"></output></trackSettings></profile>')
        out = make_profile(xml, "-sel:all,+sel:((audio|subtitle)&(dan|eng))")
        self.assertIn('defaultSelection="-sel:all,+sel:((audio|subtitle)&amp;(dan|eng))"', out)
        self.assertNotIn("$app_DefaultSelectionString", out)


# --------------------------------------------------------------------------- makemkvcon wrapper

class WrapperTests(unittest.TestCase):
    def setUp(self):
        self.tool = stub_tool("makemkvcon", "fake_makemkvcon.py")
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.settings = self.dir / "settings.conf"
        self.env = mock.patch.dict(os.environ, {"FAKE_MAKEMKV_SETTINGS": str(self.settings)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_list_drives(self):
        drives = makemkv.list_drives(self.tool)
        self.assertEqual([(d.index, d.has_disc, d.disc_name, d.device) for d in drives],
                         [(0, True, "THE_MATRIX", "/dev/sr0")])

    def test_info_and_rip_with_rule(self):
        self.settings.write_text(f'app_DefaultSelectionString = "{build_selection(LANGS)}"\n')
        info = makemkv.disc_info(self.tool, "disc:0", 0)
        self.assertEqual(len(info.titles), 3)
        progress = []
        out = makemkv.rip_title(self.tool, "disc:0", info.titles[0], self.dir / "rip", 0,
                                on_progress=lambda f, s: progress.append(f))
        self.assertTrue(out.is_file())
        self.assertEqual(progress[-1], 1.0)
        langs = sorted(t["lang"] for t in json.loads(Path(str(out) + ".tracks.json").read_text())["tracks"]
                       if t["type"] == "audio")
        self.assertEqual(langs, ["dan", "eng", "eng", "und"])

    def test_rejected_rule_is_detected(self):
        self.settings.write_text('app_DefaultSelectionString = "-sel:all,+sel:bogus"\n')
        with self.assertRaises(makemkv.MakeMKVError) as cm:
            makemkv.disc_info(self.tool, "disc:0", 0)
        self.assertIn("rejected", str(cm.exception))

    def test_minlength_filters(self):
        self.assertEqual(len(makemkv.disc_info(self.tool, "disc:0", 3600).titles), 2)

    def test_failed_rip(self):
        info = makemkv.disc_info(self.tool, "disc:0", 0)
        with mock.patch.dict(os.environ, {"FAKE_MAKEMKV_FAIL_RIP": "1"}):
            with self.assertRaises(makemkv.MakeMKVError):
                makemkv.rip_title(self.tool, "disc:0", info.titles[0], self.dir / "rip", 0, on_progress=lambda *a: None)

    def test_titles_with_the_same_file_name_each_get_their_own(self):
        """Firefly's Blu-ray: MakeMKV names every title 'FIREFLY- DISC 1.mkv'. The second title must
        not fail on (or be mistaken for) the first one's file."""
        with mock.patch.dict(os.environ, {"FAKE_MAKEMKV_SAME_NAME": "FIREFLY- DISC 1.mkv"}):
            info = makemkv.disc_info(self.tool, "disc:0", 0)
            first = makemkv.rip_title(self.tool, "disc:0", info.titles[0], self.dir / "rip", 0,
                                      on_progress=lambda *a: None)
            second = makemkv.rip_title(self.tool, "disc:0", info.titles[1], self.dir / "rip", 0,
                                       on_progress=lambda *a: None)
        self.assertEqual(first.name, "FIREFLY- DISC 1.mkv")
        self.assertNotEqual(first, second)
        self.assertTrue(first.is_file() and second.is_file())
        self.assertEqual(second.parent, first.parent)
        self.assertIn("title 1", second.name)
        self.assertEqual([p.name for p in (self.dir / "rip").iterdir() if p.is_dir()], [])

    def test_nothing_saved_is_a_failed_rip(self):
        """MakeMKV's 'Copy complete. 0 titles saved, 1 failed.' with exit code 0 is a failure, and an
        older file of that name is never taken for the rip."""
        info = makemkv.disc_info(self.tool, "disc:0", 0)
        rip = self.dir / "rip"
        rip.mkdir()
        with mock.patch.dict(os.environ, {"FAKE_MAKEMKV_SAME_NAME": "X.mkv"}):
            (rip / "X.mkv").write_bytes(b"old")
            with mock.patch.object(type(info.titles[0]), "output_file", property(lambda t: "")):
                with self.assertRaises(makemkv.MakeMKVError):
                    makemkv.rip_title(self.tool, "disc:0", info.titles[0], rip, 0, on_progress=lambda *a: None)

    def test_verify_duration_and_tracks(self):
        info = makemkv.disc_info(self.tool, "disc:0", 0)
        mkvmerge = stub_tool("mkvmerge", "fake_mkvmerge.py")
        self.settings.write_text(f'app_DefaultSelectionString = "{build_selection(LANGS)}"\n')
        out = makemkv.rip_title(self.tool, "disc:0", info.titles[0], self.dir / "a", 0, on_progress=lambda *a: None)
        self.assertEqual(verify_file(out, LANGS, mkvmerge, None, "rip", info.titles[0].duration), [])
        with mock.patch.dict(os.environ, {"FAKE_MAKEMKV_DURATION_OFFSET": "-600"}):
            out = makemkv.rip_title(self.tool, "disc:0", info.titles[0], self.dir / "b", 0, on_progress=lambda *a: None)
        with self.assertRaises(VerifyError):
            verify_file(out, LANGS, mkvmerge, None, "rip", info.titles[0].duration)

    def test_profile_method_in_stub(self):
        prof = self.dir / "p.mmcp.xml"
        prof.write_text(make_profile('<x defaultSelection="$app_DefaultSelectionString"/>', build_selection(LANGS)))
        info = makemkv.disc_info(self.tool, "disc:0", 0, [f"--profile={prof}"])
        out = makemkv.rip_title(self.tool, "disc:0", info.titles[0], self.dir / "rip", 0,
                                [f"--profile={prof}"], on_progress=lambda *a: None)
        tracks = json.loads(Path(str(out) + ".tracks.json").read_text())["tracks"]
        self.assertNotIn("ger", {t["lang"] for t in tracks})


# --------------------------------------------------------------------------- ContentHash

class ContentHashTests(unittest.TestCase):
    def test_official_vectors(self):
        for f in sorted((FIXTURES / "odm").glob("*.json")):
            disc = json.loads(f.read_text())["disc"]
            want = next(i["value"] for i in disc["identifiers"] if i["kind"] == "thediscdb-content-hash")
            got = content_hash([(x["path"], x["sizeBytes"]) for x in disc["files"]], disc["format"] == "dvd")
            self.assertEqual(got, want, f.name)

    def test_order_and_case_independent_of_listing(self):
        files = [("BDMV/STREAM/00002.m2ts", 10), ("bdmv/stream/00001.M2TS", 20), ("BDMV/STREAM/00001.ssif", 99),
                 ("BDMV/BACKUP/x.m2ts", 5), ("BDMV/PLAYLIST/00800.mpls", 1)]
        self.assertEqual(content_hash(files, False), content_hash(list(reversed(files)), False))
        import hashlib, struct
        self.assertEqual(content_hash(files, False),
                         hashlib.md5(struct.pack("<q", 20) + struct.pack("<q", 10)).hexdigest().upper())

    def test_mounted_folder(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "BDMV" / "STREAM").mkdir(parents=True)
            (root / "BDMV" / "STREAM" / "00001.m2ts").write_bytes(b"x" * 4096)
            h, kind = hash_mounted_disc(root)
            self.assertEqual(kind, "bluray")
            self.assertEqual(h, content_hash([("BDMV/STREAM/00001.m2ts", 4096)], False))


# --------------------------------------------------------------------------- TheDiscDB

class FakeNet:
    """Maps URLs to responses; records calls. GraphQL answers depend on the hash variable."""

    def __init__(self, api=None, files=None, api_down=False):
        self.api = api or {}
        self.files = files or {}
        self.api_down = api_down
        self.calls = []

    def __call__(self, url, data, headers, timeout):
        self.calls.append((url, json.loads(data) if data else None, headers))
        assert headers["User-Agent"] == "DiscRip/1.0"
        if data:
            if self.api_down:
                raise urllib.error.URLError("connection refused")
            body = json.loads(data)
            return json.dumps(self.api.get(body["variables"]["h"], {"data": {"mediaItems": {"nodes": []}}})).encode()
        for key, value in self.files.items():
            if url.endswith(key) or url == key:
                return value if isinstance(value, bytes) else json.dumps(value).encode()
        raise urllib.error.HTTPError(url, 404, "not found", {}, None)


class TheDiscDBTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name)
        self.identify = json.loads((FIXTURES / "thediscdb/identify-match.json").read_text())
        self.disc = json.loads((FIXTURES / "thediscdb/alien-2013-blu-ray-disc01.json").read_text())

    def tearDown(self):
        self.tmp.cleanup()

    def test_match_via_api_and_repo_file(self):
        net = FakeNet({ALIEN_HASH: self.identify},
                      {"Alien%20%281979%29/2013-blu-ray/disc01.json": self.disc})
        db = TheDiscDB(self.cache, fetch=net).lookup(ALIEN_HASH.lower(), "ALIEN_WW")
        self.assertEqual((db.media_title, db.year, db.source), ("Alien", 1979, "api"))
        self.assertEqual([t.item_title for t in db.main_features],
                         ["Alien 1979 Theatrical Release", "Alien Director's Cut"])
        # cached: no more network
        n = len(net.calls)
        again = TheDiscDB(self.cache, fetch=net).lookup(ALIEN_HASH, "ALIEN_WW")
        self.assertEqual(len(net.calls), n)
        self.assertEqual(again.source, "cache")

    def test_no_match_is_cached(self):
        net = FakeNet()
        self.assertIsNone(TheDiscDB(self.cache, fetch=net).lookup("0" * 32, "X"))
        self.assertIsNone(TheDiscDB(self.cache, fetch=net).lookup("0" * 32, "X"))
        self.assertEqual(len(net.calls), 1)

    def test_api_down_falls_back_to_repo(self):
        tree = json.loads((FIXTURES / "thediscdb/tree-sample.json").read_text())
        net = FakeNet(api_down=True, files={TREE_URL: tree,
                                            "Alien%20%281979%29/2013-blu-ray/disc01.json": self.disc,
                                            "Alien%20%281979%29/40th-aniversary/disc01.json": {"ContentHash": "OTHER"}})
        db = TheDiscDB(self.cache, fetch=net).lookup(ALIEN_HASH, "ALIEN_WW")
        self.assertEqual((db.media_title, db.year, db.source, db.release), ("Alien", 1979, "repo", "2013-blu-ray"))
        # Aliens (1986) must not be fetched: label "Alien" only matches the "Alien (1979)" folder
        self.assertFalse(any("Aliens" in c[0] for c in net.calls))

    def test_everything_down_returns_none_and_does_not_cache(self):
        net = FakeNet(api_down=True)
        self.assertIsNone(TheDiscDB(self.cache, fetch=net).lookup(ALIEN_HASH, "ALIEN_WW"))
        self.assertFalse((self.cache / f"{ALIEN_HASH}.json").exists())

    def test_api_key_header(self):
        net = FakeNet()
        TheDiscDB(self.cache, api_key="k", fetch=net).lookup("1" * 32)
        self.assertEqual(net.calls[0][2]["X-API-Key"], "k")


# --------------------------------------------------------------------------- title picking

class TitlePickTests(unittest.TestCase):
    def pick(self, info, **kw):
        kw.setdefault("langs", LANGS)
        kw.setdefault("min_length", 3600)
        return pick_titles(info, **kw)

    def test_segment_chains(self):
        self.assertEqual(segment_chains(list(range(30))), 1)
        info = alien_info()
        self.assertEqual(segment_chains(info.titles[1].segments), 2)  # theatrical, local swaps
        self.assertEqual(segment_chains(info.titles[2].segments), 2)  # director's cut, branching
        rnd = list(range(983, 1014))
        random.Random(1).shuffle(rnd)
        self.assertGreater(segment_chains(rnd), 3)

    def test_normal_disc(self):
        info = make_disc([make_title(0, 7200, segments=list(range(1, 30))),
                          make_title(1, 3700, chapters=4, segments=[50, 51]),
                          make_title(2, 600, chapters=1, segments=[60])])
        p = self.pick(info)
        self.assertEqual((p.source, [t.id for t in p.titles]), ("score", [0]))

    def test_twenty_scrambled_fakes(self):
        rng = random.Random(7)
        segs = list(range(100, 140))
        titles = []
        real_id = 13
        for i in range(21):
            s = segs[:] if i == real_id else rng.sample(segs, len(segs))
            titles.append(make_title(i, 7000 + rng.randint(-20, 20), chapters=rng.choice([0, 1, 24]), segments=s))
        p = self.pick(make_disc(titles))
        self.assertEqual((p.source, [t.id for t in p.titles]), ("score", [real_id]))

    def test_theatrical_and_extended_without_db_asks(self):
        info = alien_info()
        asked = []
        p = self.pick(info, ask=lambda cands, why: asked.append((cands, why)) or [2])
        self.assertEqual((p.source, [t.id for t in p.titles]), ("ask", [2]))
        self.assertEqual(sorted(c.title.id for c in asked[0][0]), [1, 2])
        # watch mode (nobody to ask): rip both, flag the disc
        p = self.pick(info)
        self.assertEqual((p.source, sorted(t.id for t in p.titles)), ("ambiguous", [1, 2]))
        self.assertTrue(p.flagged)

    def test_thediscdb_cuts(self):
        info, db = alien_info(), alien_db()
        p = self.pick(info, db=db, preferred_cut="theatrical")
        self.assertEqual(([t.source_file for t in p.titles], p.name, p.year), (["00800.mpls"], "Alien", 1979))
        p = self.pick(info, db=db, preferred_cut="extended")
        self.assertEqual([t.source_file for t in p.titles], ["00801.mpls"])
        p = self.pick(info, db=db, preferred_cut="all")                 # every cut, no question
        self.assertEqual((p.source, sorted(t.source_file for t in p.titles)), ("thediscdb", ["00800.mpls", "00801.mpls"]))

    def test_thediscdb_matches_by_playlist_not_title_number(self):
        info, db = alien_info(), alien_db()
        # Renumber: as if MakeMKV listed the titles differently (other version / min length)
        for t in info.titles:
            t.id += 100
        mapping = match_db_titles(info, db)
        self.assertEqual(mapping[101].item_title, "Alien 1979 Theatrical Release")
        self.assertEqual(mapping[102].item_title, "Alien Director's Cut")
        # same playlist but wrong length -> no match
        info.titles[1].attrs[9] = "1:30:00"
        self.assertNotIn(101, match_db_titles(info, db))

    def test_single_main_feature_from_db(self):
        info = make_disc([make_title(0, 7000, source="00010.mpls", segments=rng_perm(40, 1)),
                          make_title(1, 7010, source="00020.mpls", segments=rng_perm(40, 2))])
        db = DbDisc("H", "Movie", 2001, titles=parse_repo_disc({"Titles": [
            {"Index": 1, "SourceFile": "00020.mpls", "Duration": "1:56:50", "Size": 1,
             "Item": {"Title": "Movie", "Type": "MainMovie"}}]}))
        p = self.pick(info, db=db)
        self.assertEqual((p.source, [t.id for t in p.titles], p.name), ("thediscdb", [1], "Movie"))

    def test_dvd_play_all(self):
        # DVD: title 0 = play all (movie + 2 featurettes), title 1 = the movie
        info = make_disc([make_title(0, 7200 + 1500 + 1300, chapters=40, source="1"),
                          make_title(1, 7200, chapters=28, source="2"),
                          make_title(2, 1500, chapters=3, source="3"),
                          make_title(3, 1300, chapters=2, source="4")])
        self.assertEqual(find_play_all(info.titles), {0})
        p = self.pick(info, min_length=3600)
        self.assertEqual([t.id for t in p.titles], [1])
        self.assertEqual(next(c for c in p.candidates if c.title.id == 0).skip, "play all")

    def test_known_disc_and_override(self):
        with tempfile.TemporaryDirectory() as d:
            known = KnownDiscs(Path(d) / "known_discs.json")
            info = alien_info()
            p = self.pick(info, ask=lambda c, w: [2])
            remember(known, ALIEN_HASH, info.label, p, "Alien", 1979)
            # title numbers change on the next run: still found by playlist
            for t in info.titles:
                t.id += 1
            p2 = self.pick(info, known=known, content_hash=ALIEN_HASH)
            self.assertEqual((p2.source, [t.source_file for t in p2.titles], p2.name), ("known", ["00801.mpls"], "Alien"))
            p3 = self.pick(info, known=known, content_hash=ALIEN_HASH, override=[2])
            self.assertEqual((p3.source, [t.id for t in p3.titles]), ("override", [2]))
            with self.assertRaises(TitlePickError):
                self.pick(info, override=[999])

    def test_known_disc_named_only_after_its_label_is_looked_up_again(self):
        from discrip.naming import clean_label
        with tempfile.TemporaryDirectory() as d:
            known = KnownDiscs(Path(d) / "known_discs.json")
            info = alien_info()
            p = self.pick(info, ask=lambda c, w: [2])
            remember(known, ALIEN_HASH, info.label, p, clean_label(info.label), None)   # saved by v0.8.4
            p2 = self.pick(info, known=known, content_hash=ALIEN_HASH)
            self.assertEqual((p2.source, p2.name), ("known", ""))      # the titles are kept, the name isn't

    def test_label_names(self):
        from discrip.titlepick import is_label_name
        self.assertTrue(is_label_name("Jd Mtm Euro", "JD_MTM_EURO"))   # saved before EURO counted as a region
        self.assertTrue(is_label_name("Jd Mtm", "JD_MTM_EURO"))
        self.assertTrue(is_label_name("The Matrix", "THE_MATRIX_DISC1"))
        self.assertFalse(is_label_name("Jeff Dunham: Minding the Monsters", "JD_MTM_EURO"))
        self.assertFalse(is_label_name("", "JD_MTM_EURO"))


def rng_perm(n, seed):
    s = list(range(n))
    random.Random(seed).shuffle(s)
    return s


if __name__ == "__main__":
    unittest.main()


class NoCommentaryTests(unittest.TestCase):
    """keep_commentary = false: MakeMKV doesn't rip director's-comments audio at all (One Piece:
    a commentary covering only episode 1 broke the timestamps of episode 7 cut from the play-all)."""

    STREAMS = [
        ("Video", "", "", "V_MPEG2", "Mpeg2", 0, ""),
        ("Audio", "eng", "English", "A_AC3", "DD", 0, "5.1"),
        ("Audio", "eng", "English", "A_AC3", "DD", 0, "2.0"),
        ("Audio", "eng", "English", "A_AC3", "DD", 1, "2.0"),          # director's comments
        ("Subtitles", "eng", "English", "S_VOBSUB", "", 0, ""),
    ]

    def test_rule_leaves_commentary_out(self):
        import tests.stubs.fake_makemkvcon as fake
        rule = build_selection(LanguagesConfig(keep_commentary=False))
        self.assertIn("-sel:(audio&special)", rule)
        self.assertEqual(validate_selection(rule), [])
        self.assertEqual(fake.apply_rule(rule, self.STREAMS, "dan"), [True, True, True, False, True])

    def test_default_keeps_commentary(self):
        import tests.stubs.fake_makemkvcon as fake
        rule = build_selection(LanguagesConfig())
        self.assertNotIn("special", rule)
        self.assertEqual(fake.apply_rule(rule, self.STREAMS, "dan"), [True] * 5)

    def test_prediction_says_why(self):
        from discrip.robot import Stream, Title
        title = Title(0)
        for i, (typ, lang, lname, cid, cshort, flags, layout) in enumerate(self.STREAMS):
            s = Stream(i, {1: typ, 3: lang, 5: cid, 6: cshort})
            if flags:
                s.attrs[22] = str(flags)
            title.streams.append(s)
        decisions = predict_tracks(title, LanguagesConfig(keep_commentary=False))
        self.assertEqual([d.keep for d in decisions], [True, True, True, False, True])
        self.assertEqual(decisions[3].reason, "commentary (keep_commentary = false)")


class LostTitlesTests(unittest.TestCase):
    """Titles MakeMKV found but didn't hand over because the drive couldn't read part of the disc."""

    def info(self, read_error=True):
        lines = ['MSG:3028,0,3,"Title #1 was added (1 cell(s), 0:00:21)","x","1"']
        lines += [f'MSG:3028,0,3,"Title #{n} was added (12 cell(s), 0:20:40)","x","{n}"' for n in range(2, 6)]
        if read_error:
            lines.append('MSG:2003,0,3,"Error \'Scsi error - MEDIUM ERROR:L-EC UNCORRECTABLE ERROR\' occurred '
                         'while reading \'/VIDEO_TS/VTS_01_1.VOB\' at offset \'1048576\'","x","y"')
        lines += ["TCOUNT:3", 'TINFO:0,9,0,"0:00:21"', 'TINFO:1,9,0,"0:20:40"', 'TINFO:2,9,0,"0:20:41"']
        return parse_info(lines)

    def test_lost_after_a_read_error(self):
        self.assertEqual(makemkv.lost_titles(self.info()), [1240, 1240])

    def test_nothing_lost_without_read_errors(self):
        self.assertEqual(makemkv.lost_titles(self.info(read_error=False)), [])
