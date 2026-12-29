"""The translator on this PC: started, asked, looked at line by line, stopped, and set up."""

import hashlib
import io
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from discrip import subtranslate, translator
from discrip.config import TranslateConfig

OLLAMA = '''#!%s
import json, os, re
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def say(self, *got):
        self.send_response(200); self.end_headers()
        for g in got: self.wfile.write((json.dumps(g) + "\\n").encode())
    def do_GET(self):
        self.say({"models": [{"size": 100, "size_vram": 100}]} if self.path.endswith("ps") else {"version": "1"})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("pull"):
            name, tag = body["model"].split(":")
            f = Path(os.environ["OLLAMA_MODELS"], "manifests", "registry.ollama.ai", "library", name, tag)
            f.parent.mkdir(parents=True); f.write_text("x")
            return self.say({"total": 8e9, "completed": 4e9}, {"status": "success"})
        text = body["messages"][0]["content"].split("\\n\\n\\n")[1]
        self.say({"message": {"content": re.sub(r"(?m)^(\\d+\\. )?", r"\\1da:", text)}})
host, port = os.environ["OLLAMA_HOST"].split(":")
HTTPServer((host, int(port)), H).serve_forever()
''' % sys.executable


def config():
    return SimpleNamespace(translate=TranslateConfig(), paths=SimpleNamespace(rip_dir=""))


class Fake:
    """A server that answers with `answer(prompt's text)`."""

    def __init__(self, answer, on_card=True):
        self.answer, self.on_card, self.asked = answer, on_card, []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def chat(self, prompt):
        self.asked.append(prompt)
        return self.answer(prompt.split("\n\n\n")[1])

    def on_the_card(self):
        return self.on_card


def danish(text):
    return "\n".join(line.split(". ", 1)[0] + ". da " + line.split(". ", 1)[1] if line[:1].isdigit() else "da " + line
                     for line in text.splitlines())


class TranslateTests(unittest.TestCase):
    def test_batches_with_what_was_said_before(self):
        s = Fake(danish)
        lines = [f"line {n}" for n in range(45)]
        self.assertEqual(translator.translate(Path("x"), lines, "eng", "dan", server=s), [f"da {x}" for x in lines])
        self.assertEqual(len(s.asked), 3)
        self.assertIn("line 12\nline 13", s.asked[1].split("\n\n\n")[0])
        self.assertNotIn("line 11\n", s.asked[1].split("\n\n\n")[0])

    def test_a_lost_line_never_moves_the_others(self):
        def loses(text):
            got = danish(text).splitlines()
            return "\n".join(got[:-1] if len(got) > 3 else got)
        lines = [f"line {n}" for n in range(20)]
        self.assertEqual(translator.translate(Path("x"), lines, "eng", "dan", server=Fake(loses)), [f"da {x}" for x in lines])

    def test_a_line_left_in_english_is_done_again(self):
        def lazy(text):
            return text if text.startswith("1.") else danish(text)
        got = translator.translate(Path("x"), ["Where are you going?", "Lola!"], "eng", "dan", server=Fake(lazy))
        self.assertEqual(got, ["da Where are you going?", "Lola!"])       # a name may stay as it is
        self.assertIsNone(translator._by_number("1. a\n3. c\n2. b", 3))
        self.assertEqual(translator._by_number("Here:\n1. a\nb\n2. 10. maj", 2), ["a b", "10. maj"])

    def test_google_when_it_cant(self):
        cfg = config()
        cfg.translate.engine = "local"
        cues = [subtranslate.Cue("a", "b", "Hello there")]
        google = mock.Mock(return_value=b'[[["Hej"]]]')
        with mock.patch.object(translator, "find", return_value=None):
            self.assertEqual(subtranslate.translate_by_settings(cfg, cues, "eng", "dan", google)[0].text, "Hej")
        with mock.patch.object(translator, "find", return_value=Path("x")), \
                mock.patch.object(translator, "_Server", return_value=Fake(danish, on_card=False)):
            self.assertEqual(subtranslate.translate_by_settings(cfg, cues, "eng", "dan", google)[0].text, "Hej")
        google.reset_mock()
        with mock.patch.object(translator, "find", return_value=Path("x")), \
                mock.patch.object(translator, "_Server", return_value=Fake(danish)):
            self.assertEqual(subtranslate.translate_by_settings(cfg, cues, "eng", "dan", google)[0].text, "da Hello there")
        google.assert_not_called()

    def test_no_is_nej(self):
        self.assertEqual([subtranslate._short(t) for t in ("No! No! No!", "No, no.", "No.", "No way.")],
                         ["Nej! Nej! Nej!", "Nej, nej.", "Nej.", ""])


class TurnTests(unittest.TestCase):
    def test_encodes_and_translations_take_turns(self):
        gpu, order = translator._Turns(), []
        self.assertTrue(gpu.start_encode())

        def work():
            with gpu.translation(order.append):
                order.append("translating")
        t = threading.Thread(target=work)
        t.start()
        while not order:
            time.sleep(0.01)
        self.assertFalse(gpu.start_encode())                  # the translation is next
        self.assertNotIn("translating", order)
        gpu.end_encode()
        t.join(10)
        self.assertEqual(order[-1], "translating")
        self.assertTrue(gpu.start_encode())


@unittest.skipIf(os.name == "nt", "the stand-in for Ollama is a script")
class ServerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / translator.NAME

    def set_up(self, spoil=False):
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("ollama", OLLAMA)
        data, said, real = z.getvalue(), [], zipfile.ZipFile.extractall

        def unpack(z, to):
            real(z, to)
            (to / "ollama").chmod(0o755)
        sha = "0" if spoil else hashlib.sha256(data).hexdigest()
        with mock.patch.object(translator, "FILES", (("o.zip", len(data), sha),)), mock.patch.object(translator, "ROOM", 0), \
                mock.patch.object(zipfile.ZipFile, "extractall", unpack):
            return translator.install(self.dir, said.append, lambda *_a, **_k: io.BytesIO(data)), said

    def test_set_up_translate_and_nothing_left_running(self):
        (ok, line), said = self.set_up()
        self.assertTrue(ok, line)
        self.assertTrue(any("50% of 8 GB" in s for s in said), said)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["home", "models", "ollama"])
        self.assertIn("already the newest", self.set_up()[0][1])
        cfg = config()
        cfg.paths.rip_dir = self.dir.parent / "rips" / "x"
        self.assertEqual(translator.find(cfg), self.dir)               # found beside the rips
        started, real = [], translator.proc.background
        with mock.patch.object(translator.proc, "background", lambda *a: started.append(real(*a)) or started[-1]):
            self.assertEqual(translator.translate(self.dir, ["Hi there", "Bye now"], "eng", "dan"), ["da:Hi there", "da:Bye now"])
        self.assertIsNotNone(started[0].poll())

    def test_closing_discrip_doesnt_send_it_to_google(self):
        self.set_up()
        cfg = config()
        cfg.translate.engine, cfg.translate.folder = "local", str(self.dir)
        real, google = translator._Server.chat, mock.Mock()

        def closes(server, prompt):
            translator.proc.kill_all()
            return real(server, prompt)
        with mock.patch.object(translator._Server, "chat", closes), self.assertRaises(translator.Stopped):
            subtranslate.translate_by_settings(cfg, [subtranslate.Cue("a", "b", "Hello there")], "eng", "dan", google)
        google.assert_not_called()
        self.assertTrue(translator.GPU.start_encode())
        translator.GPU.end_encode()

    def test_a_spoilt_download_is_never_used(self):
        (ok, line), _ = self.set_up(spoil=True)
        self.assertFalse(ok)
        self.assertIn("didn't arrive", line)
        self.assertFalse(translator.ready(self.dir))
        self.assertEqual(list(self.dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
