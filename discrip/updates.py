"""Is there a newer MakeMKV, HandBrake or MKVToolNix? Compares the installed versions with the
latest ones on the makers' own sites."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from discrip import proc
from discrip.logsetup import log

CHECK_EVERY_DAYS = 7
STATE_FILE = "update-check.json"

SOURCES = {
    "MakeMKV": ("https://www.makemkv.com/download/", r"MakeMKV v?(\d+\.\d+\.\d+)", "https://www.makemkv.com/download/"),
    "HandBrake": ("https://api.github.com/repos/HandBrake/HandBrake/releases/latest", None,
                  "https://handbrake.fr/downloads2.php"),
    "MKVToolNix": ("https://mkvtoolnix.download/latest-release.xml", r"<version>\s*v?(\d+(?:\.\d+)+)\s*</version>",
                   "https://mkvtoolnix.download/downloads.html"),
}
INSTALLED = {                      # tool attribute, arguments, version pattern in its output
    "MakeMKV": ("makemkvcon", ["-r", "info", "disc:9999"], r"MakeMKV v(\d+\.\d+\.\d+)"),  # its banner
    "HandBrake": ("handbrake", ["--version"], r"HandBrake (\d+\.\d+\.\d+)"),
    "MKVToolNix": ("mkvmerge", ["--version"], r"mkvmerge v(\d+(?:\.\d+)+)"),
}


@dataclass
class ToolVersion:
    name: str
    installed: str = ""
    latest: str = ""
    url: str = ""
    error: str = ""

    @property
    def newer(self) -> bool:
        return bool(self.installed and self.latest and vtuple(self.latest) > vtuple(self.installed))

    def line(self) -> str:
        if self.error:
            return f"{self.name}: could not check ({self.error})"
        if self.newer:
            return f"{self.name}: {self.latest} is out (you have {self.installed}) — {self.url}"
        if not self.installed:
            return f"{self.name}: not found here (latest is {self.latest or '?'})"
        return f"{self.name}: {self.installed} is the latest"


def vtuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v))


def _fetch(url: str) -> bytes:
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "DiscRip update check"})
    with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed https URLs
        return r.read()


def latest_version(name: str, fetch: Callable[[str], bytes] | None = None) -> str:
    url, pattern, _ = SOURCES[name]
    data = (fetch or _fetch)(url)
    if pattern is None:                        # GitHub release: "tag_name": "1.9.2"
        tag = json.loads(data).get("tag_name", "")
        return ".".join(map(str, vtuple(tag)))
    found = re.findall(pattern, data.decode("utf-8", "replace"))
    if not found:
        raise ValueError("no version on the page")
    return max(found, key=vtuple)


def installed_version(name: str, tools) -> str:
    attr, args, pattern = INSTALLED[name]
    tool = getattr(tools, attr, None) if tools is not None else None
    if tool is None:
        return ""
    try:
        r = proc.capture(tool.cmd(*args))
    except OSError:
        return ""
    m = re.search(pattern, (r.stdout or "") + (r.stderr or ""))
    return m.group(1) if m else ""


def check(tools, fetch: Callable[[str], bytes] | None = None) -> list[ToolVersion]:
    out = []
    for name in SOURCES:
        tv = ToolVersion(name, installed_version(name, tools), url=SOURCES[name][2])
        try:
            tv.latest = latest_version(name, fetch)
        except Exception as exc:  # noqa: BLE001 - one site being down must not stop the others
            tv.error = str(exc)[:120] or type(exc).__name__
        out.append(tv)
    return out


def due(state_dir: Path, now: float | None = None) -> bool:
    """True when the last automatic check is more than CHECK_EVERY_DAYS old."""
    try:
        last = json.loads((Path(state_dir) / STATE_FILE).read_text(encoding="utf-8")).get("when", 0)
    except (OSError, ValueError):
        last = 0
    return (now or time.time()) - last > CHECK_EVERY_DAYS * 86400


def mark_checked(state_dir: Path, results: list[ToolVersion], now: float | None = None) -> None:
    p = Path(state_dir) / STATE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"when": now or time.time(),
                             "results": {r.name: [r.installed, r.latest] for r in results}}), encoding="utf-8")


def report(results: list[ToolVersion]) -> str:
    text = "\n".join(r.line() for r in results)
    for r in results:
        (log.warning if r.newer else log.info)("Update check: %s", r.line())
    return text
