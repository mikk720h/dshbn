# PyInstaller spec for DiscRip.  Build with:  python build.py   (or: pyinstaller packaging/discrip.spec)
#   Windows: one-folder build  dist/discrip/  (discrip.exe [+ discrip-gui.exe]) - fewer antivirus false positives
#   Linux:   single-file builds dist/discrip [+ dist/discrip-gui]
# The GUI exe is added automatically when PySide6 is installed and discrip/gui exists.
import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(SPECPATH).parent
WINDOWS = sys.platform == "win32"
HAVE_GUI = (ROOT / "discrip" / "gui").is_dir() and importlib.util.find_spec("PySide6") is not None

datas = [(str(ROOT / "config.example.toml"), ".")]
# Only the Qt parts the GUI uses; keeps the build far smaller than "all of PySide6".
gui_excludes = ["PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.Qt3DCore", "PySide6.QtQuick",
                "PySide6.QtQml", "PySide6.QtMultimedia", "PySide6.QtCharts", "PySide6.QtDataVisualization",
                "PySide6.QtPdf", "PySide6.QtSql", "PySide6.QtBluetooth", "PySide6.QtPositioning"]


def analysis(script, gui):
    return Analysis([str(ROOT / "packaging" / script)], pathex=[str(ROOT)], datas=datas,
                    excludes=(gui_excludes if gui else ["PySide6", "tkinter"]), noarchive=False)


targets = [("discrip", "discrip_cli.py", False)]
if HAVE_GUI:
    targets.append(("discrip-gui", "discrip_gui.py", True))

built = []
for name, script, gui in targets:
    a = analysis(script, gui)
    pyz = PYZ(a.pure)
    if WINDOWS:
        exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, console=not gui, upx=False)
        built.append((exe, a))
    else:
        EXE(pyz, a.scripts, a.binaries, a.datas, [], name=name, console=not gui, upx=False,
            runtime_tmpdir=None)

if WINDOWS:
    parts = []
    for exe, a in built:
        parts += [exe, a.binaries, a.datas]
    COLLECT(*parts, name="discrip", upx=False)
