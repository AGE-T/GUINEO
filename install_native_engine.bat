@echo off
REM Adds the fast native speech engine to GUINEO (NVIDIA GPU, 9.3 GB download).
REM An interrupted download continues when this is run again.
cd /d "%~dp0"
if not exist "venv\Scripts\python.exe" (
    echo Start GUINEO once with launch.bat first.
    pause
    exit /b 1
)
"venv\Scripts\python.exe" "tools\install_native_engine.py" %*
pause
