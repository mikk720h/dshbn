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
        raise MailError("Windows could not " + ("encrypt" if protect else "decrypt") + " the e-mail password")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def password_path(state_dir: Path) -> Path:
    return Path(state_dir) / PASSWORD_FILE


def save_password(state_dir: Path, password: str) -> None:
    path = password_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = password.strip().encode("utf-8")
    data = _dpapi(raw, True) if sys.platform == "win32" else raw
    path.write_bytes(data)
    if sys.platform != "win32":
        os.chmod(path, 0o600)


def load_password(state_dir: Path) -> str:
    path = password_path(state_dir)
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


def encodes_done(cfg, jobs: list, smtp_class=smtplib.SMTP) -> bool:
    """The "everything is encoded" mail, listing what was done and what failed. Never raises."""
    if not cfg.email.enabled or not jobs:
        return False
    from discrip.jobqueue import DONE
    ok = [j for j in jobs if j.status == DONE]
    bad = [j for j in jobs if j.status != DONE]
    subject = f"DiscRip: {len(ok)} encode(s) done" + (f", {len(bad)} failed" if bad else "")
    lines = [f"✓ {j.label}\n   {j.dst}" + (f"\n   note: {j.flag}" if j.flag else "") for j in ok]
    lines += [f"✗ {j.label}\n   {j.error}" for j in bad]
    try:
        send(cfg, subject, "All encodes in the queue are finished.\n\n" + "\n".join(lines), smtp_class)
    except MailError as exc:
        log.warning("E-mail not sent: %s", exc)
        return False
    log.info("E-mail sent to %s: %s", cfg.email.address, subject)
    return True
