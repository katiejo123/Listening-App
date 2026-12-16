@echo off
rem Double-click to look around Kitchen with sample data. Nothing real is read or changed.
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m kitchen ui --demo --open --port 8799
) else (
  echo Kitchen isn't set up yet. Double-click Kitchen first; the sample-data view works once setup has finished.
  pause
)
