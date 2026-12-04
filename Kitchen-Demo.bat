@echo off
rem Double-click to look around Kitchen with sample data. Needs Python 3.11 or newer, nothing else.
cd /d "%~dp0"
python -m kitchen ui --demo --open
if errorlevel 1 (
  echo.
  echo That didn't start. Install Python 3.11 or newer from python.org (tick "Add python.exe to PATH") and try again.
  pause
)
