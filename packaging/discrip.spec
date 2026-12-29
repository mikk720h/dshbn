# PyInstaller spec for DiscRip.  Build with:  python build.py   (or: pyinstaller packaging/discrip.spec)
#   Windows: one-folder build  dist/windows/DiscRip/  (discrip.exe [+ discrip-gui.exe]) - starts faster
#            and gets fewer antivirus false positives than a one-file exe
#   Linux:   single-file builds dist/discrip [+ dist/discrip-gui]
# The GUI exe is added automatically when PySide6 is installed and discrip/gui exists.
import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(SPECPATH).parent
WINDOWS = sys.platform == "win32"
HAVE_GUI = (ROOT / "discrip" / "gui").is_dir() and importlib.util.find_spec("PySide6") is not None
ICON = ROOT / "packaging" / "discrip.ico"          # made by build.py
icon = [str(ICON)] if ICON.exists() else None

datas = [(str(ROOT / "config.example.toml"), "."), (str(ROOT / "docs" / "GUIDE.md"), "docs")]   # Help → Guide
if (ROOT / "discrip" / "presets").is_dir():         # the HandBrake presets "Set up this PC" loads
    datas.append((str(ROOT / "discrip" / "presets"), "discrip/presets"))
datas.append((str(ROOT / "discrip" / "media"), "discrip/media"))    # the done sound
# Only the Qt parts the GUI uses; keeps the build far smaller than "all of PySide6". QtMultimedia stays:
# the XXX warning's countdown is drawn and recorded with it (it needs Qt6Network.dll too).
gui_excludes = ["PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.Qt3DCore", "PySide6.QtQuick",
                "PySide6.QtQml", "PySide6.QtCharts", "PySide6.QtDataVisualization",
                "PySide6.QtPdf", "PySide6.QtSql", "PySide6.QtBluetooth", "PySide6.QtPositioning"]


# Qt files DiscRip never uses (it draws plain widgets, needs no OpenGL, QML, PDF or Qt's HTTPS;
# its own HTTPS goes through Python's ssl, whose libcrypto/libssl stay). About 60 MB less.
# Qt6Network.dll and QtNetwork.pyd stay: QtMultimedia needs the one, and the check that only one DiscRip
# is open (QLocalServer, gui/app.py) the other.
UNUSED = ("opengl32sw.dll", "qt6quick", "qt6qml", "qt6pdf", "qt6opengl",
          "qt6virtualkeyboard", "qdirect2d", "plugins/tls/", "plugins/networkinformation/",
          "plugins/platforminputcontexts/", "plugins/generic/", "qtiff", "qwebp", "qicns", "qtga", "qwbmp",
          "qjpeg", "qpdf", "libcrypto-3-x64", "libssl-3-x64", "pyside6/translations/")


def unused(path):
    p = path.replace("\\", "/").lower()
    return any(u in p for u in UNUSED)


def analysis(script, gui):
    a = Analysis([str(ROOT / "packaging" / script)], pathex=[str(ROOT)], datas=datas,
                 excludes=(gui_excludes if gui else ["PySide6", "tkinter"]), noarchive=False)
    a.binaries = [b for b in a.binaries if not unused(b[0])]
    a.datas = [d for d in a.datas if not unused(d[0])]
    return a


targets = [("discrip", "discrip_cli.py", False)]
if HAVE_GUI:
    targets.append(("discrip-gui", "discrip_gui.py", True))

built = []
for name, script, gui in targets:
    a = analysis(script, gui)
    pyz = PYZ(a.pure)
    if WINDOWS:
        exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, console=not gui, upx=False, icon=icon)
        built.append((exe, a))
    else:
        EXE(pyz, a.scripts, a.binaries, a.datas, [], name=name, console=not gui, upx=False,
            runtime_tmpdir=None)

if WINDOWS:
    parts = []
    for exe, a in built:
        parts += [exe, a.binaries, a.datas]
    COLLECT(*parts, name="DiscRip", upx=False)
