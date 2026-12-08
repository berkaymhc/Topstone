@echo off
title Topstone — Hearthstone Deck Tracker
cd /d "%~dp0"
python -u main.py
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo An error occurred. Press any key to exit...
    pause
)
