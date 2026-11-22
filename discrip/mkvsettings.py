"""Temporarily giving MakeMKV our track-selection rule, then putting the user's settings back.

Two ways:
  * settings: edit app_DefaultSelectionString / app_PreferredLanguage in MakeMKV's own settings
    (~/.MakeMKV/settings.conf on Linux/macOS, HKCU\\Software\\MakeMKV on Windows). Only those
    keys are touched, their old values are saved to a backup file first, and they are restored
    afterwards - also on Ctrl+C, and on the next start if discrip was killed.
  * profile: write a copy of MakeMKV's default conversion profile with our rule as
    defaultSelection and pass it with --profile=<file>. Global settings are left alone.
"""

from __future__ import annotations

import atexit
import json
import os
import platform
import re
import shutil
import tarfile
import threading
from pathlib import Path

from discrip.logsetup import log
from discrip.tools import Tool

KEY_SELECTION = "app_DefaultSelectionString"
KEY_LANGUAGE = "app_PreferredLanguage"
KEY_READ_RETRIES = "io_ErrorRetryCount"     # MakeMKV: Preferences > IO > Read retry count
BACKUP_NAME = "makemkv-settings-backup.json"
IS_WINDOWS = platform.system() == "Windows"


# --------------------------------------------------------------------------- backends

class ConfFileSettings:
    """MakeMKV's settings.conf: lines of  key = "value"."""

    LINE_RE = re.compile(r'^\s*([A-Za-z0-9_\-.]+)\s*=\s*"(.*)"\s*$')

    def __init__(self, path: Path):
        self.path = Path(path)

    @property
    def location(self) -> str:
        return str(self.path)

    def _lines(self) -> list[str]:
        try:
            return self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []

    def read(self, keys) -> dict[str, str | None]:
        values: dict[str, str | None] = {k: None for k in keys}
        for line in self._lines():
            m = self.LINE_RE.match(line)
            if m and m.group(1) in values:
                values[m.group(1)] = m.group(2).replace('\\"', '"').replace("\\\\", "\\")
        return values

    def write(self, values: dict[str, str | None]) -> None:
        """Set (or, for None, remove) keys; every other line is kept exactly as it was."""
        lines = self._lines()
        pending = dict(values)
        out: list[str] = []
        for line in lines:
            m = self.LINE_RE.match(line)
            if m and m.group(1) in values:
                key = m.group(1)
                if key not in pending:          # duplicate line for a key we already wrote
                    continue
                val = pending.pop(key)
                if val is not None:
                    out.append(f'{key} = "{_escape(val)}"')
                continue
            out.append(line)
        for key, val in pending.items():
            if val is not None:
                out.append(f'{key} = "{_escape(val)}"')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".discrip-tmp")
        tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)


def _escape(val: str) -> str:
    return val.replace("\\", "\\\\").replace('"', '\\"')


class RegistrySettings:
    """HKEY_CURRENT_USER\\Software\\MakeMKV (Windows). Values are REG_SZ with the same names."""

    SUBKEY = r"Software\MakeMKV"

    def __init__(self):
        import winreg  # noqa: F401  (fails early on non-Windows)
        self.winreg = winreg

    @property
    def location(self) -> str:
        return "HKEY_CURRENT_USER\\" + self.SUBKEY

    def read(self, keys) -> dict[str, str | None]:
        wr = self.winreg
        values: dict[str, str | None] = {k: None for k in keys}
        try:
            with wr.OpenKey(wr.HKEY_CURRENT_USER, self.SUBKEY) as h:
                for k in keys:
                    try:
                        values[k] = str(wr.QueryValueEx(h, k)[0])
                    except FileNotFoundError:
                        pass
        except FileNotFoundError:
            pass
        return values

    def write(self, values: dict[str, str | None]) -> None:
        wr = self.winreg
        with wr.CreateKeyEx(wr.HKEY_CURRENT_USER, self.SUBKEY, 0, wr.KEY_SET_VALUE) as h:
            for k, v in values.items():
                if v is None:
                    try:
                        wr.DeleteValue(h, k)
                    except FileNotFoundError:
                        pass
                else:
                    wr.SetValueEx(h, k, 0, wr.REG_SZ, v)


def default_settings_file() -> Path:
    return Path.home() / ".MakeMKV" / "settings.conf"


def settings_backend(settings_file: str = ""):
    if settings_file:
        return ConfFileSettings(Path(settings_file).expanduser())
    if IS_WINDOWS:
        return RegistrySettings()
    return ConfFileSettings(default_settings_file())


# --------------------------------------------------------------------------- override with restore

class SettingsOverride:
    """Context manager: apply our values, restore the user's afterwards.

    The old values are written to <state_dir>/makemkv-settings-backup.json *before* anything is
    changed, so a hard kill can be repaired by `recover_pending()` on the next start.
    """

    _lock = threading.Lock()

    def __init__(self, backend, values: dict[str, str], state_dir: Path, restore: bool = True):
        self.backend = backend
        self.values = values
        self.state_dir = Path(state_dir)
        self.restore = restore
        self.saved: dict[str, str | None] | None = None
        self._registered = False

    @property
    def backup_path(self) -> Path:
        return self.state_dir / BACKUP_NAME

    def __enter__(self):
        with self._lock:
            recover_pending(self.state_dir, self.backend)
            self.saved = self.backend.read(self.values.keys())
            self.state_dir.mkdir(parents=True, exist_ok=True)
            if self.restore:
                self.backup_path.write_text(json.dumps({
                    "location": self.backend.location,
                    "values": self.saved,
                }, indent=2), encoding="utf-8")
                if isinstance(self.backend, ConfFileSettings) and self.backend.path.is_file():
                    shutil.copy2(self.backend.path, self.state_dir / "settings.conf.before-discrip")
                atexit.register(self.restore_now)
                self._registered = True
            self.backend.write(dict(self.values))
            for k, v in self.values.items():
                log.debug("MakeMKV setting %s = %s (was %r)", k, v, self.saved.get(k))
        return self

    def restore_now(self) -> None:
        with self._lock:
            if not self.restore or self.saved is None:
                return
            try:
                self.backend.write(self.saved)
                self.backup_path.unlink(missing_ok=True)
                log.debug("restored MakeMKV settings in %s", self.backend.location)
            except OSError as exc:
                log.error("Could not restore MakeMKV settings in %s: %s (backup kept in %s)",
                          self.backend.location, exc, self.backup_path)
                return
            self.saved = None
            if self._registered:
                atexit.unregister(self.restore_now)
                self._registered = False

    def __exit__(self, *exc):
        self.restore_now()
        return False


def recover_pending(state_dir: Path, backend) -> bool:
    """If a previous run was killed mid-rip, put the user's MakeMKV settings back."""
    path = Path(state_dir) / BACKUP_NAME
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        values = data["values"]
    except (OSError, ValueError, KeyError) as exc:
        log.warning("Ignoring unreadable MakeMKV settings backup %s: %s", path, exc)
        return False
    if data.get("location") != backend.location:
        log.warning("Settings backup %s is for %s, not %s; leaving it alone.", path, data.get("location"), backend.location)
        return False
    backend.write(values)
    path.unlink(missing_ok=True)
    log.warning("Restored MakeMKV settings left over from an interrupted run (%s).", backend.location)
    return True


# --------------------------------------------------------------------------- profile method

def find_default_profile(makemkvcon: Tool) -> str | None:
    """Return the XML text of MakeMKV's bundled default.mmcp.xml, if we can find it."""
    exe_dir = Path(makemkvcon.argv[0]).resolve().parent
    dirs = [exe_dir, exe_dir.parent / "share" / "MakeMKV", Path("/usr/share/MakeMKV"),
            Path("/usr/local/share/MakeMKV"), Path("/opt/makemkv/share/MakeMKV")]
    for d in dirs:
        xml = d / "default.mmcp.xml"
        if xml.is_file():
            return xml.read_text(encoding="utf-8")
        tar = d / "appdata.tar"
        if tar.is_file():
            try:
                with tarfile.open(tar) as tf:
                    member = tf.extractfile("default.mmcp.xml")
                    if member:
                        return member.read().decode("utf-8")
            except (tarfile.TarError, KeyError, OSError):
                continue
    return None


def make_profile(default_xml: str, rule: str) -> str:
    """Replace every defaultSelection with our literal rule."""
    rule_attr = rule.replace("&", "&amp;").replace('"', "&quot;")
    xml, n = re.subn(r'defaultSelection="[^"]*"', f'defaultSelection="{rule_attr}"', default_xml)
    if n == 0:
        raise ValueError("default profile has no defaultSelection attributes")
    xml = re.sub(r'app_DefaultSelectionString="[^"]*"', f'app_DefaultSelectionString="{rule_attr}"', xml)
    xml = re.sub(r"<name[^>]*>.*?</name>", "<name>discrip</name>", xml, count=1, flags=re.S)
    return xml


def profile_supported(makemkvcon: Tool, profile_path: Path) -> bool:
    """makemkvcon prints 'unrecognized option' for switches it doesn't know."""
    from discrip import proc
    try:
        res = proc.capture(makemkvcon.cmd(f"--profile={profile_path}"), timeout=60)
    except (OSError, Exception) as exc:  # noqa: BLE001 - any failure means "don't use it"
        log.debug("profile support check failed: %s", exc)
        return False
    return "unrecognized option" not in (res.stdout + res.stderr)
