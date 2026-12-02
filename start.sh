#!/usr/bin/env bash
# JBSBank GeoATM - macOS / Linux launcher
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up GeoATM (about 1 minute, needs internet)..."
  python3 -m venv .venv && .venv/bin/python -m pip install --quiet --upgrade pip && .venv/bin/python -m pip install --quiet -r requirements.txt || { echo "Setup failed: install Python 3.10+ and check the internet connection."; exit 1; }
fi
echo "Starting GeoATM at http://localhost:8000 (Ctrl+C to stop)"
( sleep 2; (command -v open >/dev/null && open http://localhost:8000) || (command -v xdg-open >/dev/null && xdg-open http://localhost:8000) ) &
.venv/bin/python app/server.py 8000
