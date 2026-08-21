@echo off
title Broadcast Backpack v6.2.0
echo Starting Broadcast Backpack v6.2.0...
cd /d "%~dp0"
python main.py
pause
@echo off
title Broadcast Backpack
cd /d "%~dp0"
python main.py
if errorlevel 1 pause
