@echo off
REM Starts the XauBot phone panel. Run it on the Windows machine where MT5 is installed.
cd /d "%~dp0"
if not exist .venv (
  python -m venv .venv || (echo Python 3.10+ is required: https://www.python.org/downloads/ & pause & exit /b 1)
  .venv\Scripts\pip install -q -r requirements.txt
)
if not exist .env (
  copy .env.example .env >nul
  echo Created panel\.env - open it, set PANEL_PASSWORD and MT5_TERMINAL_DIR, then run start_panel.bat again.
  notepad .env
  exit /b 1
)
.venv\Scripts\python app.py %*
if errorlevel 1 pause
