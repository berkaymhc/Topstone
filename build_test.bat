@echo off
title Topstone - Test Build
cd /d "%~dp0"

echo [1/4] Closing running Topstone (if any)...
taskkill /F /IM Topstone.exe >nul 2>&1
timeout /t 1 /nobreak >nul

echo [2/4] Running regression tests...
python -m unittest discover -s tests
if errorlevel 1 (
    echo.
    echo Tests FAILED - build stopped. Copy the output above to Claude.
    pause
    exit /b 1
)

echo [3/4] Building dist\Topstone (no installer)...
python scripts\build_exe.py --no-installer
if errorlevel 1 (
    echo.
    echo Build FAILED. Copy the output above to Claude.
    pause
    exit /b 1
)

echo [4/4] Starting dist\Topstone\Topstone.exe ...
start "" "%~dp0dist\Topstone\Topstone.exe"
echo.
echo Done. Topstone is starting. Logs: %%LOCALAPPDATA%%\Topstone
pause
