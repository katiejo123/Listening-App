@echo off
rem Double-click when guests are over. Stops listening for 1 hour, then resumes by itself.
cd /d "%~dp0.."
.venv\Scripts\python.exe -m kitchen pause --minutes 60
pause
