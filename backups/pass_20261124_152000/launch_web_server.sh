#!/usr/bin/env bash
# CNC Vector Studio - Localhost Automation Server & Web Panel Launcher
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Cleanly free port 8765 if already bound by an existing process
EXISTING_PID=$(lsof -ti :8765 2>/dev/null || true)
if [ -n "$EXISTING_PID" ]; then
  echo "Freeing existing server on port 8765 (PID: $EXISTING_PID)..."
  kill -9 $EXISTING_PID 2>/dev/null || true
  sleep 0.5
fi

echo "Starting CNC Vector Studio Localhost Automation Server on 127.0.0.1:8765..."
exec "${DIR}/.venv/bin/python" -m cnc_vector_studio.automation.cli --port 8765 "$@"

