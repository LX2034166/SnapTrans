@echo off
cd /d "%~dp0"
echo Starting SnapTrans (Ctrl+C to stop)...
python main.py
if errorlevel 1 pause
