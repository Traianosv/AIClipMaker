#!/bin/bash
# Starts the API (port 8000) and the web UI (port 3000). Ctrl+C stops both.
cd "$(dirname "$0")"
trap 'kill 0' EXIT
.venv/bin/python -m uvicorn app.main:app --app-dir backend --port 8000 &
pnpm --dir frontend dev &
sleep 3 && open http://localhost:3000
wait
