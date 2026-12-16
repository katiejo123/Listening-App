@echo off
rem Double-click to open Kitchen. The first time, it sets everything up for you (or finishes a setup that stopped).
cd /d "%~dp0"
if not exist ".venv\kitchen-ready" (
  echo Setting up Kitchen. This takes a few minutes the first time.
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" -KeepAwake
  if errorlevel 1 (
    echo.
    echo Setup stopped. Read the message above, fix it, and double-click Kitchen again.
    pause
    exit /b 1
  )
)
start "" ".venv\Scripts\pythonw.exe" -m kitchen ui --open
