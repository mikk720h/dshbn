@echo off
rem Double-click to open DiscRip. This black window closes by itself.
title DiscRip
cd /d "%~dp0"

rem The Python this file installs when the PC has none (python.org's own installer, for this user only).
set "PY_VERSION=3.14.11"
set "PY_DIR=%LocalAppData%\Programs\Python\Python314"
set "PY_SETUP=%TEMP%\discrip-python-%PY_VERSION%.exe"
set "JUST_INSTALLED="

call :check_python
if not errorlevel 1 goto have_python
rem Installed, but Windows doesn't find it by name (the Microsoft Store's placeholder answers instead, or
rem it isn't on the PATH): use one Windows has on its list, if possible one that has PySide6 already.
set "PY_FOUND="
set "WANT_PYSIDE=1"
call :find_python
set "WANT_PYSIDE="
if not defined PY_FOUND call :find_python
if defined PY_FOUND goto have_python

echo DiscRip needs Python 3.11 or newer, the free program it runs on, and this PC doesn't have it yet.
echo.
echo Press a key and DiscRip installs it for you, together with what draws its window.
echo It takes a few minutes and is only done once. Close this window to stop.
pause >nul
echo.
echo 1 of 3: Downloading Python %PY_VERSION% from python.org...
curl.exe -fL --retry 3 --progress-bar -o "%PY_SETUP%" "https://www.python.org/ftp/python/%PY_VERSION%/python-%PY_VERSION%-amd64.exe"
if errorlevel 1 goto no_download
call :check_signature
if errorlevel 1 goto bad_download
echo 2 of 3: Installing Python. A small window shows how far it is...
start "" /wait "%PY_SETUP%" /passive InstallAllUsers=0 PrependPath=1 Include_launcher=0 Include_test=0
del "%PY_SETUP%" >nul 2>nul
set "PATH=%PY_DIR%;%PY_DIR%\Scripts;%PATH%"
call :check_python
if errorlevel 1 goto no_python
set "JUST_INSTALLED=1"

:have_python
python -c "import importlib.util as u, sys; sys.exit(u.find_spec('PySide6') is None)" >nul 2>nul
if not errorlevel 1 goto open
if defined JUST_INSTALLED (
    echo 3 of 3: Installing PySide6, which draws DiscRip's window...
) else (
    echo DiscRip needs PySide6, which draws its window. It is installed once and takes a few minutes.
    echo Press a key to install it, or close this window to stop.
    pause >nul
)
python -m pip install PySide6
if errorlevel 1 goto no_pyside

:open
start "" pythonw -m discrip gui
exit /b 0

:check_python
python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
exit /b %errorlevel%

:find_python
for %%K in (HKCU HKLM) do for /f "tokens=2,*" %%A in ('reg query %%K\Software\Python\PythonCore /s /v ExecutablePath 2^>nul') do if "%%A"=="REG_SZ" if not defined PY_FOUND call :try_python "%%B"
exit /b 0

:try_python
if not exist "%~dp1pythonw.exe" exit /b 0
"%~1" -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if errorlevel 1 exit /b 0
if not defined WANT_PYSIDE goto use_python
"%~1" -c "import importlib.util as u, sys; sys.exit(u.find_spec('PySide6') is None)" >nul 2>nul
if errorlevel 1 exit /b 0
:use_python
set "PY_FOUND=1"
set "PATH=%~dp1;%~dp1Scripts;%PATH%"
exit /b 0

:check_signature
rem Only run the download if it is signed by the people who make Python.
setlocal
set "PSModulePath="
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$s = Get-AuthenticodeSignature -LiteralPath $env:PY_SETUP; if ($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -like '*O=Python Software Foundation,*') { exit 0 } else { exit 1 }"
exit /b %errorlevel%

:no_download
del "%PY_SETUP%" >nul 2>nul
echo.
echo Python couldn't be downloaded. Check the internet connection, then open DiscRip again.
goto stopped

:bad_download
del "%PY_SETUP%" >nul 2>nul
echo.
echo The downloaded file isn't a genuine Python installer, so it was deleted and nothing was installed.
echo Open DiscRip again to try once more.
goto stopped

:no_python
echo.
echo Python wasn't installed. Open DiscRip again to try once more.
goto stopped

:no_pyside
echo.
echo PySide6 couldn't be installed. The lines above say why.

:stopped
pause
exit /b 1
