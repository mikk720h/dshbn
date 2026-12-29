"""An e-mail when the encodes are done (e.g. Gmail sending to itself).

The password (for Gmail: an *app password*, myaccount.google.com/apppasswords) is typed into
Settings by you and stored encrypted for your Windows user (DPAPI) in mail-password.bin, never in
config.toml. Elsewhere it is stored in a file only you can read.
"""

from __future__ import annotations

import os
import smtplib
import ssl
import sys
import time
from email.message import EmailMessage
from pathlib import Path

from discrip.logsetup import log

PASSWORD_FILE = "mail-password.bin"


class MailError(Exception):
    pass


# --------------------------------------------------------------------------- password store

def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    src, out = Blob(len(data), buf), Blob()
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(src), None if not protect else "DiscRip", None, None, None, 0x1, ctypes.byref(out))
    if not ok:
        raise MailError("Windows could not " + ("encrypt" if protect else "decrypt") + " the password")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def password_path(state_dir: Path, file: str = PASSWORD_FILE) -> Path:
    return Path(state_dir) / file


def save_password(state_dir: Path, password: str, file: str = PASSWORD_FILE) -> None:
    path = password_path(state_dir, file)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = password.strip().encode("utf-8")
    data = _dpapi(raw, True) if sys.platform == "win32" else raw
    path.write_bytes(data)
    if sys.platform != "win32":
        os.chmod(path, 0o600)


def load_password(state_dir: Path, file: str = PASSWORD_FILE) -> str:
    path = password_path(state_dir, file)
    if not path.is_file():
        return ""
    data = path.read_bytes()
    return (_dpapi(data, False) if sys.platform == "win32" else data).decode("utf-8")


def forget_password(state_dir: Path) -> None:
    password_path(state_dir).unlink(missing_ok=True)


# --------------------------------------------------------------------------- sending

def send(cfg, subject: str, body: str, smtp_class=smtplib.SMTP) -> None:
    """Send one message from cfg.email.address to itself. Raises MailError."""
    em = cfg.email
    if not em.address:
        raise MailError("no e-mail address in Settings")
    password = load_password(cfg.state_dir)
    if not password:
        raise MailError("no e-mail password saved (Settings > Behaviour)")
    msg = EmailMessage()
    msg["From"] = msg["To"] = em.address
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        with smtp_class(em.smtp_host, em.smtp_port, timeout=30) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(em.address, password)
            smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        raise MailError("the mail server refused the login: check the address and the app password") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"could not send the e-mail: {exc}") from exc


def _minutes(seconds: float | None) -> str:
    if not seconds or seconds < 0:
        return ""
    m = round(seconds / 60)
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


def _gb(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e8 else f"{n / 1e6:.0f} MB"


def _when(stamp: str) -> float | None:
    try:
        return time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))
    except (TypeError, ValueError):
        return None


def _file_facts(mkvmerge, path: Path) -> tuple[float | None, str, str]:
    """(length in seconds, audio, subtitles) of a finished file, from mkvmerge -J ('' when unknown)."""
    if mkvmerge is None:
        return None, "", ""
    import json
    from discrip import proc
    from discrip.tracknames import LANGUAGES
    try:
        info = json.loads(proc.capture(mkvmerge.cmd("-J", path)).stdout)
    except (OSError, ValueError):
        return None, "", ""
    ns = (info.get("container", {}).get("properties", {}) or {}).get("duration")

    def names(kind):
        out = []
        for t in info.get("tracks", []):
            if t.get("type") != kind:
                continue
            p = t.get("properties", {})
            lang = p.get("language", "und")
            text = p.get("track_name") or LANGUAGES.get(lang, lang)
            if kind == "subtitles" and p.get("forced_track"):
                text += " (forced)"
            out.append(text)
        return ", ".join(out)
    return (ns / 1e9 if ns else None), names("audio"), names("subtitles")


def summary(jobs: list, mkvmerge=None, waiting: list | None = None) -> tuple[str, str]:
    """(subject, body) of the "encodes done" e-mail: every finished file with where it is, how big
    and long it is, its audio and subtitles and how long the encode took; what failed and why;
    and what still waits."""
    from discrip.jobqueue import DONE
    ok = [j for j in jobs if j.status == DONE]
    bad = [j for j in jobs if j.status != DONE]
    names = [j.label or Path(j.dst).stem for j in ok]
    if len(names) <= 3:
        what = ", ".join(names) or "nothing"
    else:
        what = f"{', '.join(names[:2])} and {len(names) - 2} more"
    subject = f"DiscRip: {what} done" + (f", {len(bad)} failed" if bad else "")

    lines, total_size, total_time = [], 0, 0.0
    for j in ok:
        dst = Path(j.dst)
        size = dst.stat().st_size if dst.is_file() else 0
        total_size += size
        length, audio, subs = _file_facts(mkvmerge, dst) if dst.is_file() else (None, "", "")
        length = length or j.expected_duration
        took = (_when(j.finished) - _when(j.started)) if _when(j.finished) and _when(j.started) else None
        total_time += took or 0
        facts = " · ".join(x for x in (_gb(size) if size else "", _minutes(length) and f"{_minutes(length)} long",
                                       took and f"encoded in {_minutes(took) or 'under a minute'}"
                                       + f" (done {j.finished[11:16]})") if x)
        lines.append(f"✓ {j.label or dst.stem}")
        lines.append(f"    {dst}")
        if facts:
            lines.append(f"    {facts}")
        if audio:
            lines.append(f"    Audio: {audio}")
        if subs:
            lines.append(f"    Subtitles: {subs}")
        if j.flag:
            lines.append(f"    Check: {j.flag}")
        if j.review:
            lines.append("    The name is a guess: confirm it under Series > Review")
        lines.append("")
    for j in bad:
        lines.append(f"✗ {j.label or Path(j.dst).stem} FAILED")
        lines.append(f"    {j.error or 'no reason given'}")
        if j.src and Path(j.src).is_file():
            lines.append(f"    The rip is kept: {j.src} (Retry in DiscRip's queue)")
        lines.append("")
    head = f"{len(ok)} encode(s) done"
    if bad:
        head += f", {len(bad)} failed"
    extra = " · ".join(x for x in (_gb(total_size) if total_size else "",
                                   _minutes(total_time) and f"{_minutes(total_time)} of encoding") if x)
    body = [head + (f" ({extra})" if extra else "") + ".", ""] + lines
    if waiting:
        body.append("Still waiting:")
        body += [f"  • {j.label or Path(j.dst).stem}" + (" (name waits for review)" if j.review else "")
                 for j in waiting]
    return subject, "\n".join(body).rstrip() + "\n"


def encodes_done(cfg, jobs: list, smtp_class=smtplib.SMTP, mkvmerge=None, waiting: list | None = None) -> bool:
    """The "everything is encoded" mail, telling what was done (see summary). Never raises."""
    if not cfg.email.enabled or not jobs:
        return False
    subject, body = summary(jobs, mkvmerge, waiting)
    try:
        send(cfg, subject, body, smtp_class)
    except MailError as exc:
        log.warning("E-mail not sent: %s", exc)
        return False
    log.info("E-mail sent to %s: %s", cfg.email.address, subject)
    return True
