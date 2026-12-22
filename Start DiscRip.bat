@echo off
rem Double-click to open DiscRip. This black window closes by itself.
title DiscRip
cd /d "%~dp0"

python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if errorlevel 1 (
    echo DiscRip needs Python 3.11 or newer, and it wasn't found on this PC.
    echo Get it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
    pause
    exit /b 1
)

python -c "import importlib.util as u, sys; sys.exit(u.find_spec('PySide6') is None)" >nul 2>nul
if errorlevel 1 (
    echo DiscRip needs PySide6, which draws its window. It is installed once and takes a few minutes.
    echo Press a key to install it, or close this window to stop.
    pause >nul
    python -m pip install PySide6
    if errorlevel 1 (
        echo.
        echo PySide6 couldn't be installed. The lines above say why.
        pause
        exit /b 1
    )
)

start "" pythonw -m discrip gui
