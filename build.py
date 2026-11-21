"""Build DiscRip with PyInstaller, then put config.example.toml + README.md next to it.

    python build.py

Needs:  pip install pyinstaller   (and PySide6 for the GUI exe)
"""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    dist, work = ROOT / "dist", ROOT / "build"
    rc = subprocess.call([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                          "--distpath", str(dist), "--workpath", str(work), str(ROOT / "packaging" / "discrip.spec")])
    if rc != 0:
        return rc
    target = dist / "discrip" if sys.platform == "win32" else dist
    for name in ("config.example.toml", "README.md"):
        if (ROOT / name).is_file():
            shutil.copy2(ROOT / name, target / name)
    print(f"\nBuilt into {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
