@echo off
title Broadcast Backpack v6.3.1
echo Starting Broadcast Backpack v6.3.1...
cd /d "%~dp0"
rem Prefer the Python launcher (finds Python 3 even if it isn't on PATH),
rem fall back to plain "python".
py -3 main.py
if errorlevel 9009 python main.py
pause
