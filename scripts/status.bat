@echo off
rem Checks every part of Kitchen and says how to fix anything that is wrong (includes a 2-second microphone test).
cd /d "%~dp0.."
.venv\Scripts\python.exe -m kitchen doctor
pause
