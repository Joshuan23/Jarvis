@echo off
REM One-command start for Windows.
cd /d "%~dp0"
if not exist .venv (
  python -m venv .venv
  .venv\Scripts\pip install -q -r requirements.txt
)
if not exist .env (
  copy .env.example .env >nul
  echo Created .env - open it and paste your ANTHROPIC_API_KEY, then run start.bat again.
  pause
  exit /b 1
)
.venv\Scripts\python -m jarvis %*
