#!/bin/bash
# macOS / Linux launcher for PlayItNews — thin wrapper around launcher.py.
# Starts: main.py (Telegram bot) + webapp.py (dashboard) + optional cloudflared
#         tunnel + optional local telegram-bot-api server.
#
#   ./start.sh                 # all of the above
#   ./start.sh --no-tunnel     # any launcher.py flag is passed through
cd "$(dirname "$0")" || exit 1

VENV=".venv/bin/python"
if [ ! -x "$VENV" ]; then
  echo ".venv not found. Create it: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 1
fi

export PYTHONIOENCODING=utf-8 PYTHONUTF8=1
exec "$VENV" -u launcher.py "$@"
