@echo off
rem Windows: sets up on first run, then starts the app and opens the browser.
cd /d "%~dp0"
if not exist .venv py -3 -m venv .venv
.venv\Scripts\pip install -q --disable-pip-version-check -r requirements.txt
set OPEN_BROWSER=1
.venv\Scripts\python run.py
pause
