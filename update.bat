@echo off
REM ============================================================
REM  GUINEO - Safe Update (P3.46.2)
REM ------------------------------------------------------------
REM  1. Close GUINEO.
REM  2. Put the downloaded release ZIP (GUINEO_<version>_current.zip)
REM     AND its checksum file (GUINEO_<version>_current.zip.sha256)
REM     into this folder.
REM  3. Double-click update.bat.
REM
REM  The update is done by tools\guineo_update.py (Python standard
REM  library only). This script only starts it, from a copy in %TEMP%,
REM  so no file that is being replaced is running.
REM
REM  It verifies the SHA-256 checksum, installs the complete release
REM  (code and assets), removes files the release no longer ships,
REM  keeps a verified backup in _update_backups\ and restores it
REM  automatically if anything goes wrong.
REM
REM  Your data is never touched: settings, voices, projects, outputs,
REM  presets, logs, the model (models\) and the venv.
REM ============================================================

setlocal
set "APP_ROOT=%~dp0"
set "APP_ROOT=%APP_ROOT:~0,-1%"
cd /d "%APP_ROOT%"

if not exist "%APP_ROOT%\tools\guineo_update.py" (
    echo [GUINEO] tools\guineo_update.py is missing. This update.bat
    echo [GUINEO] needs the P3.46.2 or newer install. To move from an
    echo [GUINEO] older version, extract the new ZIP over this folder
    echo [GUINEO] once; your data folders are not in the ZIP.
    pause
    exit /b 1
)

REM --- Pick a Python: the app venv first, then Python 3.11 ---
set "PYEXE="
if exist "%APP_ROOT%\venv\Scripts\python.exe" set "PYEXE=%APP_ROOT%\venv\Scripts\python.exe"
if not defined PYEXE if exist "%APP_ROOT%\python\python.exe" set "PYEXE=%APP_ROOT%\python\python.exe"
if not defined PYEXE (
    py -3.11 --version >nul 2>nul && set "PYEXE=py -3.11"
)
if not defined PYEXE (
    where python >nul 2>nul && set "PYEXE=python"
)
if not defined PYEXE (
    echo [GUINEO] Python was not found. Run launch.bat once first.
    pause
    exit /b 1
)

REM --- Run the updater from a temporary copy ---
set "UPD=%TEMP%\guineo_update_%RANDOM%%RANDOM%.py"
copy /y "%APP_ROOT%\tools\guineo_update.py" "%UPD%" >nul
if errorlevel 1 (
    echo [GUINEO] Could not copy the updater to %TEMP%.
    pause
    exit /b 1
)

REM The whole block below is parsed BEFORE it runs, so cmd never reads
REM this file again after the updater has replaced it (audit H2).
REM The temporary copy deletes itself (--remove-self); "exit /b" returns
REM the updater's own exit code.
(
    if "%PYEXE%"=="py -3.11" (
        py -3.11 -I "%UPD%" --app-root "%APP_ROOT%" --pause --remove-self
    ) else (
        "%PYEXE%" -I "%UPD%" --app-root "%APP_ROOT%" --pause --remove-self
    )
    exit /b
)
