#!/bin/zsh
# Double-click to host a game on your home Wi-Fi. Close this window to stop.
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up (about a minute)…"
  python3 -m venv --symlinks .venv && .venv/bin/pip -q install -r requirements.txt || { echo "Setup failed."; read; exit 1; }
fi
PORT=${PORT:-8100}
if lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Something is already running on port $PORT. Opening it."
  open "http://localhost:$PORT"; exit 0
fi
(sleep 2; open "http://localhost:$PORT") &
echo "Avalon is running. Phones on the same Wi-Fi can scan the code on the page."
exec caffeinate -i .venv/bin/python -m uvicorn server.app:app --host 0.0.0.0 --port $PORT --no-access-log
