@echo off
rem Windows: makes a new owner login and signs you in. Your records are not touched.
cd /d "%~dp0"
if not exist .venv (
  echo Double-click start in this folder first, then try again.
  pause
  exit /b
)
.venv\Scripts\python manage.py owner-login
pause
