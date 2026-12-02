@echo off
title JBSBank GeoATM
cd /d "%~dp0"
set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY where python >nul 2>nul && set PY=python
if not defined PY (
  echo Python 3.10 or newer is required. Install it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^), then run this file again.
  pause & exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo First run: setting up GeoATM ^(about 1 minute, needs internet^)...
  %PY% -m venv .venv || (echo Could not create the Python environment. & pause & exit /b 1)
  ".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
  ".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt || (echo Could not install the required packages. Check the internet connection and run this file again. & pause & exit /b 1)
)
echo Starting GeoATM at http://localhost:8000  ^(close this window to stop it^)
start "" http://localhost:8000
".venv\Scripts\python.exe" app\server.py 8000
pause
