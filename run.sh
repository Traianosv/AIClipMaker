#!/bin/bash
# Starts the API (port 8000) and the web UI (port 3000). Ctrl+C stops both.
# ./run.sh dev  runs the UI in development mode (live reload while you edit the code).
cd "$(dirname "$0")"
trap 'kill 0' EXIT
.venv/bin/python -m uvicorn app.main:app --app-dir backend --port 8000 &
if [ "$1" != "dev" ] && pnpm --dir frontend build; then      # a few seconds, then every page loads faster
  pnpm --dir frontend start &
else
  pnpm --dir frontend dev &
fi
for _ in $(seq 60); do curl -s -o /dev/null localhost:3000 && break; sleep 0.5; done
open http://localhost:3000
wait
