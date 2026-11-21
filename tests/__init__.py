import atexit
import logging
import os
import shutil
import tempfile
from pathlib import Path

# Keep expected warnings (e.g. "API unavailable") out of the test output.
_log = logging.getLogger("discrip")
_log.addHandler(logging.NullHandler())
_log.propagate = False

# Safety net: no test may ever touch the real MakeMKV settings (~/.MakeMKV/settings.conf or the
# Windows registry), even if its config forgets [makemkv] settings_file.
from discrip import mkvsettings  # noqa: E402

_tmp = Path(tempfile.mkdtemp(prefix="discrip-tests-"))
atexit.register(shutil.rmtree, _tmp, ignore_errors=True)
mkvsettings.default_settings_file = lambda: _tmp / ".MakeMKV" / "settings.conf"
mkvsettings.IS_WINDOWS = False

# Nor the presets made in this PC's HandBrake window: blank preset_file finds nothing unless a test says so.
os.environ["DISCRIP_HANDBRAKE_PRESETS"] = ""
