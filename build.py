"""Build DiscRip with PyInstaller, then put config.example.toml, README.md and docs/GUIDE.md next to it.

    python build.py

Needs:  pip install pyinstaller   (and PySide6 for the GUI exe)

Windows: dist/windows/DiscRip/  (discrip-gui.exe = the window, discrip.exe = the command line).
         A HandBrakeCLI.exe lying in the project folder is copied in too: DiscRip looks for its
         programs next to the exe first.
Linux:   single-file builds in dist/ (discrip, discrip-gui).
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WINDOWS = sys.platform == "win32"
ICON = ROOT / "packaging" / "discrip.ico"
TOOLS_NEXT_TO_EXE = ("HandBrakeCLI.exe",)


def make_icon() -> None:
    """The disc icon DiscRip draws for its window, saved as .ico for the exe (needs PySide6)."""
    if ICON.exists():
        return
    try:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        sys.path.insert(0, str(ROOT))
        from PySide6.QtWidgets import QApplication
        from discrip.gui.mainwindow import disc_icon
        app = QApplication.instance() or QApplication([])   # noqa: F841 - Qt needs one for pixmaps
        disc_icon(256).pixmap(256, 256).save(str(ICON), "ICO")
    except Exception as exc:  # noqa: BLE001 - an exe without its icon is still fine
        print(f"(no icon: {exc})")


def main() -> int:
    dist = ROOT / "dist" / ("windows" if WINDOWS else "")
    work = ROOT / "build"
    if WINDOWS:
        make_icon()
    rc = subprocess.call([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                          "--distpath", str(dist), "--workpath", str(work), str(ROOT / "packaging" / "discrip.spec")])
    if rc != 0:
        return rc
    target = dist / "DiscRip" if WINDOWS else dist
    for name in ("config.example.toml", "README.md", "docs/GUIDE.md"):
        if (ROOT / name).is_file():
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target / name)
    if WINDOWS:
        for name in TOOLS_NEXT_TO_EXE:
            if (ROOT / name).is_file():
                shutil.copy2(ROOT / name, target / name)
                print(f"copied {name}")
    print(f"\nBuilt into {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
