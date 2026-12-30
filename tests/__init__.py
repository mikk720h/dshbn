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

# Never this PC's real DiscRip folder (sessions, queue, known discs): every test gets a throw-away one
# unless it sets DISCRIP_HOME itself.
os.environ["DISCRIP_HOME"] = str(_tmp / "discrip-home")

# Nor the presets made in this PC's HandBrake window: blank preset_file finds nothing unless a test says so.
os.environ["DISCRIP_HANDBRAKE_PRESETS"] = ""

# The fake discs' titles are 30-40 GB, but a fake rip writes a few bytes: every drive has room enough in a
# test (a CI runner has about 25 GB free), unless the test sets the free space itself.
import shutil  # noqa: E402

_real_disk_usage = shutil.disk_usage


def _roomy_disk_usage(path):
    usage = _real_disk_usage(path)
    return type(usage)(usage.total, usage.used, max(usage.free, 2 ** 40))


shutil.disk_usage = _roomy_disk_usage

# Never shut this PC down from a test: every shutdown/cancel command is only recorded here.
from discrip import power  # noqa: E402

POWER_CALLS: list = []
power._run = lambda cmd: (POWER_CALLS.append(list(cmd)), True)[1]

# Nor keep it awake for real; and never ask the internet about tool updates from a test.
AWAKE_CALLS: list = []
power._set_state = AWAKE_CALLS.append

from discrip import updates  # noqa: E402


def _no_network(url):
    raise OSError("no network in tests")


updates._fetch = _no_network
import os

os.environ.setdefault("DISCRIP_OFFLINE", "1")      # the tests never download IMDb's data files

# The fake MakeMKV changes discs without Windows hearing of it: Watch checks the drive on its timer in tests.
os.environ["DISCRIP_DISC_EVENTS"] = "0"

# Nor look for (or install) a newer DiscRip in this checkout.
from discrip import selfupdate  # noqa: E402

selfupdate.source_dir = lambda: None
