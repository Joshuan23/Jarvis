#!/usr/bin/env bash
# One-command start for macOS / Linux.
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi
if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env — open it and paste your ANTHROPIC_API_KEY, then run ./start.sh again."
  exit 1
fi
exec .venv/bin/python -m jarvis "$@"
