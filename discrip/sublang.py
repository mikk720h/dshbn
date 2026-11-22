"""What language a subtitle track is really in, whatever its tag says.

DVD and Blu-ray subtitles are pictures. A few minutes of every track is cut out of the rip (only
the subtitles: seconds, not a re-read of the whole file), Subtitle Edit reads the pictures as text
(OCR, with the Tesseract it brings), and the most common little words of each language ("the",
"you", "og", "det", "und", ...) say which language the text is in. Text that reads as no language
written with Latin letters (Japanese, Chinese, Korean ...) comes back as NOT_LATIN: its tag may be
right, but the text can't say which of those it is.

One Piece S1 on DVD: the track tagged Japanese reads as English.
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from discrip import proc
from discrip.logsetup import log
from discrip.tools import Tool

NOT_LATIN = "not-latin"
SAMPLE_START, SAMPLE_LENGTH = 300.0, 240.0      # 5:00-9:00: past an opening song, long enough for ~40 lines
MIN_WORDS = 25                                  # fewer words read: too little to say
MIN_SHARE = 0.18                                # share of a language's little words in the text
MARGIN = 1.6                                    # ... and this many times the next language's share

# The most common short words, chosen so that each list says little about the others.
WORDS: dict[str, set[str]] = {
    "eng": set("the you i to a and is it of that what in me this my we your be have not do are was he "
               "for on with don't i'm it's no just know can all get here there they she her him".split()),
    "dan": set("jeg du det er og at en ikke på har til med vi han hun der som så de hvad mig dig kan "
               "skal vil nu her hvor ham hende også men var af noget nogen nej efter".split()),
    "nor": set("jeg du det er og at en ikke på har til med vi han hun der som så de hva meg deg kan "
               "skal vil nå her hvor ham henne også men var av noe noen nei etter".split()),
    "swe": set("jag du det är och att en inte på har till med vi han hon som så de vad mig dig kan "
               "ska vill nu här var honom henne också men av något någon nej efter".split()),
    "ger": set("ich du das ist und nicht die der zu ein es sie wir was mit den mir dich mich ja auf "
               "hier wie so aber er haben bin".split()),
    "fre": set("je tu le la les de et est pas que un une il vous nous ce qui en ne mais pour moi toi "
               "c'est j'ai suis ça bien oui".split()),
    "spa": set("que de no la el es y en lo un una por me se los qué mi te con para está esto pero "
               "eso yo sí tu bien".split()),
    "ita": set("che di non è la il e un una per mi ti si lo sono ho cosa questo ma bene sì io tu "
               "con hai no".split()),
    "dut": set("ik je het is de een en niet dat van wat we hij zij er op met zijn maar mij jij wel "
               "hier ja nee".split()),
    "fin": set("on ja ei se en sinä minä hän me te mitä kun että mutta nyt tämä oli olen olet jos "
               "niin vain".split()),
}


_DISTINCT = {lang: common - set().union(*(w for other, w in WORDS.items() if other != lang))
             for lang, common in WORDS.items()}


@dataclass
class Guess:
    lang: str | None        # ISO 639-2 code, NOT_LATIN, or None (too little text to say)
    words: int              # words read
    share: float = 0.0      # share of that language's little words

    @property
    def sure(self) -> bool:
        return self.lang is not None


def guess_language(text: str) -> Guess:
    """The language of some subtitle text (as read by OCR, so with misread letters)."""
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", text.lower())
    if len(words) < MIN_WORDS:
        return Guess(None, len(words))
    shares = sorted(((sum(w in common for w in words) / len(words), lang) for lang, common in WORDS.items()),
                    reverse=True)
    (best, lang), (second, _) = shares[0], shares[1]
    if best < 0.05:
        return Guess(NOT_LATIN, len(words), best)     # read, but none of these: not Latin letters
    if best < MIN_SHARE:
        return Guess(None, len(words), best)
    if best >= second * MARGIN:
        return Guess(lang, len(words), best)
    # close relatives (Danish / Norwegian): only the words the others don't have count
    close = [lg for share, lg in shares if share * MARGIN >= best]
    own = {lg: sum(w in _DISTINCT[lg] for w in words) for lg in close}
    ranked = sorted(own.items(), key=lambda kv: kv[1], reverse=True)
    (top, hits), (_, next_hits) = ranked[0], ranked[1]
    if hits >= 3 and hits >= 2 * next_hits:
        return Guess(top, len(words), best)
    return Guess(None, len(words), best)


def _srt_text(path: Path) -> str:
    lines = []
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if not line or line.isdigit() or "-->" in line:
            continue
        lines.append(re.sub(r"<[^>]+>|\{[^}]*\}", "", line))
    return "\n".join(lines)


OCR_TIMEOUT = 180      # seconds per track: Subtitle Edit never holds up a rip for longer


def _ocr(subtitleedit: Tool, files: list[Path], out: Path) -> None:
    import subprocess
    for f in files:
        try:
            proc.capture(subtitleedit.cmd("/convert", f, "srt", "/ocrengine:tesseract", f"/outputfolder:{out}",
                                          "/overwrite"), timeout=OCR_TIMEOUT)
        except subprocess.TimeoutExpired:
            log.warning("Subtitle Edit took more than %d s to read %s: skipped", OCR_TIMEOUT, f.name)


_EXT = {"VOBSUB": ".sub", "HDMVPGS": ".sup", "PGS": ".sup", "SUBRIP": ".srt", "SUBRIP/SRT": ".srt"}


def check_tracks(mkvmerge: Tool, subtitleedit: Tool | None, src: Path, tracks: list[tuple[int, str]],
                 duration: float | None = None, only: set[int] | None = None) -> dict[int, Guess]:
    """{mkvmerge track id: Guess} for the subtitle tracks of src. tracks: every subtitle track of
    src in file order, [(track id, mkvmerge codec)]; only: the ids to read (None = all). Empty
    when it can't be done (no Subtitle Edit, nothing read)."""
    if subtitleedit is None or not tracks or (only is not None and not only):
        return {}
    start = SAMPLE_START
    if duration and duration < start + SAMPLE_LENGTH:
        start = max(0.0, duration / 3)                  # a short title: a third in
    from discrip.playlist import _ts
    from discrip.tracknames import mkvtoolnix_tool
    result: dict[int, Guess] = {}
    with tempfile.TemporaryDirectory(prefix="discrip-sublang-") as tmp:
        tmp = Path(tmp)
        clip = tmp / "clip.mkv"
        log.info("Reading a sample of %d subtitle track(s) of %s with Subtitle Edit, to check their languages",
                 len(only) if only is not None else len(tracks), src.name)
        r = proc.capture(mkvmerge.cmd("-o", clip, "-D", "-A", "--no-chapters", "--split",
                                      f"parts:{_ts(start)}-{_ts(start + SAMPLE_LENGTH)}", src))
        clips = sorted(tmp.glob("clip*.mkv"))
        if r.returncode >= 2:
            log.info("Could not cut a subtitle sample out of %s: %s", src.name, (r.stdout or "").strip()[-200:])
            return {}
        if not clips:
            log.info("No subtitles in the sample of %s (%s on): nothing to read", src.name, _ts(start)[:8])
            return {}
        # the clip keeps only subtitle tracks, in the same order: its ids are 0, 1, 2 ...
        files: dict[int, Path] = {}
        specs = []
        for n, (tid, codec) in enumerate(tracks):
            if only is not None and tid not in only:
                continue
            ext = _EXT.get(codec.upper().replace(" ", ""), ".sup")
            files[tid] = tmp / f"t{tid}{ext}"
            specs.append(f"{n}:{files[tid]}")
        proc.capture(mkvtoolnix_tool(mkvmerge, "mkvextract").cmd(clips[0], "tracks", *specs))
        pictures = [f for f in files.values() if f.suffix != ".srt" and f.exists()]
        if pictures:
            out = tmp / "text"
            out.mkdir()
            _ocr(subtitleedit, pictures, out)
        for tid, f in files.items():
            srt = f if f.suffix == ".srt" else tmp / "text" / (f.stem + ".srt")
            if srt.exists():
                result[tid] = guess_language(_srt_text(srt))
    for tid, g in result.items():
        log.info("  subtitle track %d reads as %s (%d words)", tid,
                 {None: "too little to say", NOT_LATIN: "not Latin letters (Japanese, Chinese ...)"}
                 .get(g.lang, g.lang), g.words)
    return result
