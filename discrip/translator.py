"""The translator on this PC: TranslateGemma (Google's free language model), run by Ollama from one folder of its own.
Set up this PC downloads it. Nothing is sent anywhere, it needs no key, and deleting the folder removes it: subtitles
are then translated by Google again.

It needs most of the graphics card, so it and HandBrake take turns (GPU)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from discrip import proc
from discrip.logsetup import log

NAME = "DiscRip translator"            # its folder
MODEL = "translategemma:12b"
RELEASE = "https://github.com/ollama/ollama/releases/download/v0.40.26/"
FILES = (                              # Ollama itself, and what it needs for an AMD card
    ("ollama-windows-amd64.zip", 1_812_044_673, "29af00634c3e9122d0c48bc4973b96b5a1fd62ce359b0a25043c36c522bfc891"),
    ("ollama-windows-amd64-rocm.zip", 344_537_155, "8a02edbdb748f02c37d19e489bc9d2f014ef67a8461f40952a4076be0599ade6"),
)
ROOM = 16e9                            # free space needed while it is set up (about 11 GB stays)
AT_ONCE = 20                           # subtitles in one request
BEFORE = 8                             # earlier lines sent along, so it knows what is talked about
NAMES = {"eng": ("English", "en"), "dan": ("Danish", "da")}


class Unable(Exception):
    """The translator on this PC can't do it (now): someone else has to translate."""


class Stopped(Exception):
    """DiscRip closes: nobody translates now. It is done the next time."""


# --------------------------------------------------------------------------- where it is

def program(folder: Path) -> Path | None:
    for pattern in ("ollama.exe", "*/ollama.exe") if os.name == "nt" else ("ollama", "*/ollama"):
        for exe in sorted(folder.glob(pattern)):
            if exe.is_file():
                return exe
    return None


def ready(folder: Path) -> bool:
    name, tag = MODEL.split(":")
    return program(folder) is not None and (
        folder / "models" / "manifests" / "registry.ollama.ai" / "library" / name / tag).is_file()


def find(cfg) -> Path | None:
    """The folder with the translator: the one in Settings, else one beside DiscRip or the rips (or further up)."""
    places = [Path(cfg.translate.folder)] if cfg.translate.folder else []
    for start in (getattr(cfg.paths, "rip_dir", "") or "", Path(__file__).resolve().parent):
        if str(start):
            places += [p / NAME for p in Path(start).parents]
    for p in places:
        try:
            if ready(p):
                return p
        except OSError:
            continue
    return None


def new_folder(cfg) -> Path:
    """Where Set up this PC suggests putting it: on the drive the rips are on."""
    if cfg.translate.folder:
        return Path(cfg.translate.folder)
    rips = str(getattr(cfg.paths, "rip_dir", "") or "")
    return (Path(rips).parent if rips else Path.home()) / NAME


# --------------------------------------------------------------------------- the graphics card, one at a time

class _Turns:
    """HandBrake and the translator never use the graphics card at the same time: a translation starts when the encode
    in hand is done, and the next encode when the translation is done."""

    def __init__(self):
        self._changed = threading.Condition()
        self._encoding = False
        self._translations = 0              # waiting or running

    def start_encode(self) -> bool:
        with self._changed:
            if self._translations:
                return False
            self._encoding = True
            return True

    def end_encode(self) -> None:
        with self._changed:
            self._encoding = False
            self._changed.notify_all()

    @contextlib.contextmanager
    def translation(self, say):
        with self._changed:
            self._translations += 1
        try:
            with self._changed:
                if self._encoding:
                    say("Waiting for the encode to finish, then the subtitles are translated…")
                while self._encoding:
                    self._changed.wait(5)
            yield
        finally:
            with self._changed:
                self._translations -= 1
                self._changed.notify_all()


GPU = _Turns()


# --------------------------------------------------------------------------- running it

class _Server:
    """Ollama, running from the folder only while there is something to translate."""

    def __init__(self, folder: Path):
        exe = program(folder)
        if exe is None:
            raise Unable("the translator isn't in its folder")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.url = f"127.0.0.1:{s.getsockname()[1]}"
        home = folder / "home"
        home.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "OLLAMA_HOST": self.url, "OLLAMA_MODELS": str(folder / "models"), "USERPROFILE": str(home),
               "HOME": str(home), "OLLAMA_NUM_PARALLEL": "1", "OLLAMA_NO_CLOUD": "1",
               # without these three it keeps 8 GB of the PC's memory
               "LLAMA_ARG_CACHE_RAM": "0", "LLAMA_ARG_CTX_CHECKPOINTS": "0", "LLAMA_ARG_LOAD_MODE": "none"}
        try:
            self.process = proc.background([str(exe), "serve"], env)
        except OSError as exc:
            raise Unable(f"the translator couldn't start: {exc}") from exc
        self._open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open       # never through a proxy

    def __enter__(self):
        for _ in range(60):
            with contextlib.suppress(OSError):
                self.ask("version", timeout=5)
                return self
            if self.process.poll() is not None:
                break
            time.sleep(0.5)
        self.__exit__()
        if self.ended():
            raise Stopped("DiscRip was closed while the subtitles were translated")
        raise Unable("the translator didn't start")

    def __exit__(self, *_):
        proc.end_background(self.process)

    def ended(self) -> bool:
        """Was it DiscRip itself that stopped it?"""
        return getattr(self.process, "closed_with_discrip", False)

    def request(self, path: str, body: dict | None = None, timeout: float = 300):
        data = None if body is None else json.dumps(body).encode()
        return self._open(urllib.request.Request(f"http://{self.url}/api/{path}", data=data,
                                                 headers={"Content-Type": "application/json"}), timeout=timeout)

    def ask(self, path: str, body: dict | None = None, timeout: float = 300) -> dict:
        with self.request(path, body, timeout) as r:
            return json.loads(r.read())

    def chat(self, prompt: str) -> str:
        got = self.ask("chat", {"model": MODEL, "stream": False, "keep_alive": "3m",
                                "messages": [{"role": "user", "content": prompt}],
                                "options": {"temperature": 0, "seed": 1, "num_ctx": 4096, "num_predict": 1500}}, 600)
        return (got.get("message") or {}).get("content", "")

    def on_the_card(self) -> bool:
        """Is the model on the graphics card? On the processor a film would take hours."""
        for m in self.ask("ps", timeout=20).get("models") or []:
            if m.get("size"):
                return m.get("size_vram", 0) >= 0.9 * m["size"]
        return True


def _prompt(src: str, dst: str, text: str, numbered: bool, before: list[str]) -> str:
    (a, ac), (b, bc) = NAMES[src], NAMES[dst]
    out = (f"You are a professional {a} ({ac}) to {b} ({bc}) translator. Your goal is to accurately convey the meaning and "
           f"nuances of the original {a} text while adhering to {b} grammar, vocabulary, and cultural sensitivities.\n")
    if numbered:
        out += (f"These are subtitles from a film. Translate natural spoken {b}. Keep the numbers: one {b} line for each "
                f"numbered {a} line, never merged or split.\n")
        if before:
            out += "Earlier lines, only for context, do not translate them:\n" + "\n".join(before) + "\n"
    return out + (f"Produce only the {b} translation, without any additional explanations or commentary. Please translate "
                  f"the following {a} text into {b}:\n\n\n{text}")


def _by_number(reply: str, count: int) -> list[str] | None:
    """The lines "1. ..." to "<count>. ..." of a reply; None when any is missing, empty or there twice."""
    got: dict[int, str] = {}
    last = 0
    for line in reply.splitlines():
        m = re.match(r"\s*(\d+)[.)](?:\s+(.*)|$)", line)
        if m and int(m[1]) == last + 1:
            last += 1
            got[last] = (m[2] or "").strip()
        elif m and int(m[1]) <= count:
            return None
        elif line.strip() and last:
            got[last] = f"{got[last]} {line.strip()}".strip()
    return [got[n] for n in range(1, count + 1)] if len(got) == count and all(got.values()) else None


def looks_wrong(text: str, done: str) -> bool:
    """A translation that can't be right: nothing there, the same words again, or far more than was said."""
    same = " ".join(text.lower().split()) == " ".join(done.lower().split())
    return not done.strip() or (same and len(re.findall(r"\b[a-zæøå]{2,}", text)) >= 3) or len(done) > 3 * len(text) + 40


def _some(server, texts: list[str], src: str, dst: str, before: list[str]) -> list[str]:
    if len(texts) > 1:
        asked = "\n".join(f"{n}. {t}" for n, t in enumerate(texts, 1))
        got = _by_number(server.chat(_prompt(src, dst, asked, True, before)), len(texts))
        if got:
            return got
        half = len(texts) // 2
        first = _some(server, texts[:half], src, dst, before)
        return first + _some(server, texts[half:], src, dst, (before + texts[:half])[-BEFORE:])
    return [" ".join(server.chat(_prompt(src, dst, texts[0], False, [])).split())]


def translate(folder: Path, texts: list[str], src: str, dst: str, progress=None, server=None) -> list[str]:
    """Every text translated, same count and order; each is looked at, and done again by itself when it can't be right.
    progress(share done, words). Unable when it can't be done here."""
    say = progress or (lambda f, text: None)
    out: list[str] = []
    again = 0
    with GPU.translation(lambda text: say(0.0, text)):
        s = None
        try:
            say(0.0, "Starting the translator on this PC…")
            with server or _Server(folder) as s:
                for at in range(0, len(texts), AT_ONCE):
                    batch = texts[at:at + AT_ONCE]
                    got = _some(s, batch, src, dst, texts[max(0, at - BEFORE):at])
                    if not at and not s.on_the_card():
                        raise Unable("the graphics card hasn't enough free memory for the translator")
                    for text, done in zip(batch, got):
                        if looks_wrong(text, done):
                            again += 1
                            other = _some(s, [text], src, dst, [])[0]
                            done = other if not looks_wrong(text, other) else done or text
                        out.append(done)
                    say(len(out) / len(texts), f"Translated {len(out)} of {len(texts)} lines")
        except (OSError, ValueError) as exc:
            if getattr(s, "ended", lambda: False)():
                raise Stopped("DiscRip was closed while the subtitles were translated") from exc
            raise Unable(f"the translator on this PC stopped: {exc}") from exc
    if again:
        log.info("%d of %d lines were translated a second time, because the first couldn't be right", again, len(texts))
    return out


# --------------------------------------------------------------------------- setting it up

def _download(url: str, to: Path, size: int, sha256: str, say, opener) -> None:
    part = to.with_name(to.name + ".part")
    seen, told, check = 0, 0.0, hashlib.sha256()
    with opener(urllib.request.Request(url, headers={"User-Agent": "DiscRip"}), timeout=60) as r, part.open("wb") as f:
        while block := r.read(1 << 20):
            f.write(block)
            check.update(block)
            seen += len(block)
            if seen / size - told >= 0.1:
                told = seen / size
                say(f"Translator: the program, {told:.0%} of {size / 1e9:.1f} GB")
    if check.hexdigest() != sha256:
        part.unlink(missing_ok=True)
        raise OSError(f"{to.name} didn't arrive as it should")
    os.replace(part, to)


def install(folder: Path, say, opener=urllib.request.urlopen, server=None) -> tuple[bool, str]:
    """Download the translator into `folder`. (worked, a line saying what happened)"""
    from discrip.pcsetup import NEWEST
    folder = Path(folder)
    try:
        if ready(folder):
            return True, f"Translator: the one in {folder} {NEWEST}"
        folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(folder).free < ROOM:
            return False, f"Translator: {folder} needs {ROOM / 1e9:.0f} GB of free space"
        if program(folder) is None:
            new = folder / "ollama.new"
            shutil.rmtree(new, ignore_errors=True)
            for name, size, sha256 in FILES:
                zipped = folder / name
                _download(RELEASE + name, zipped, size, sha256, say, opener)
                with zipfile.ZipFile(zipped) as z:
                    z.extractall(new)
                zipped.unlink()
            os.replace(new, folder / "ollama")          # only whole: a half unpacked one is never used
        say("Translator: the language model (8 GB)…")
        with server or _Server(folder) as s:
            told, wrong = 0.0, ""
            with s.request("pull", {"model": MODEL, "stream": True}, 600) as r:
                for line in r:
                    got = json.loads(line)
                    wrong = got.get("error") or wrong
                    if got.get("total", 0) > 1e9 and got.get("completed", 0) / got["total"] - told >= 0.1:
                        told = got["completed"] / got["total"]
                        say(f"Translator: the language model, {told:.0%} of {got['total'] / 1e9:.0f} GB")
            if wrong:
                raise OSError(wrong)
        if not ready(folder):
            raise OSError("the language model isn't there")
    except (OSError, ValueError, Unable, zipfile.BadZipFile) as exc:
        return False, f"Translator: {exc}. Press Start to try again."
    return True, f"Translator: installed in {folder}"
