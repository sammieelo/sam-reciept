@echo off
rem Windows: sets up on first run, then starts the app.
cd /d "%~dp0"
if not exist .venv py -3 -m venv .venv
.venv\Scripts\pip install -q -r requirements.txt
.venv\Scripts\python run.py
pause
