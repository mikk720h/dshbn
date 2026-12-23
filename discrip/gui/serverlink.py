"""The link to your server (Jellyfin, the NAS, any page) on the main page, set in Settings."""

from __future__ import annotations

import re

from PySide6.QtCore import QUrl

_WEB = ("http", "https")


def server_url(text: str) -> QUrl | None:
    """What you typed as something to open: a web address ('http://nas:8096', or 'nas:8096' and
    '192.168.1.10' without the http), or a folder ('\\\\\\\\NAS\\\\M1', 'Z:\\\\'). None when it is neither."""
    s = (text or "").strip().strip('"')
    if not s or re.search(r"[\r\n]", s):
        return None
    if re.match(r"^(\\\\|//)[^\\/]", s) or re.match(r"^[A-Za-z]:([\\/]|$)", s) or re.match(r"^/[^/]", s):
        return QUrl.fromLocalFile(s.replace("\\", "/"))
    if "://" not in s:
        s = "http://" + s
    url = QUrl(s, QUrl.TolerantMode)
    return url if url.isValid() and url.scheme().lower() in _WEB and url.host() else None


def server_text(text: str) -> str:
    """The address as shown on the button: without the http and a slash at the end."""
    return re.sub(r"^https?://", "", (text or "").strip().strip('"'), flags=re.I).rstrip("/")
