@echo off
rem Double-click to open Kitchen. The first time, it sets everything up for you.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo First time: setting up Kitchen. This takes a few minutes.
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" -KeepAwake
  if errorlevel 1 (
    echo.
    echo Setup stopped. Read the message above, fix it, and double-click this file again.
    pause
    exit /b 1
  )
)
start "Kitchen (leave this window open)" /min ".venv\Scripts\python.exe" -m kitchen ui --open
