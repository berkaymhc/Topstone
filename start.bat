@echo off
title Hearthstone Deck Tracker (Native Overlay)
cd /d "d:\Hearthstone\deck-tracker"
"C:\Users\berka\AppData\Local\Programs\Python\Python311\python.exe" -u main.py
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo Bir hata olustu. Cikmak icin bir tusa basin...
    pause

