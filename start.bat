@echo off
setlocal
cd /d "%~dp0"
if not exist .venv (
  echo First-time setup: creating .venv ...
  py -3 -m venv .venv || (echo Please install Python 3.11 or later & pause & exit /b 1)
)
echo Checking libraries ...
.venv\Scripts\python -m pip install -q --disable-pip-version-check -r requirements.txt || (echo Library install failed & pause & exit /b 1)
if not exist .env (
  copy .env.example .env >nul
  echo Write LLM_API_KEY in .env, save it, then run start.bat again.
  notepad .env
  exit /b 0
)
.venv\Scripts\python app.py
pause
