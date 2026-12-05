#!/usr/bin/env bash
# CNC Vector Studio - Localhost Automation Server & Web Panel Launcher
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Cleanly check port 8765: verify process belongs to CNC Vector Studio before killing
EXISTING_PID=$(lsof -ti :8765 2>/dev/null || true)
if [ -n "$EXISTING_PID" ]; then
  CMD=$(ps -p "$EXISTING_PID" -o command= 2>/dev/null || true)
  if echo "$CMD" | grep -q "cnc_vector_studio"; then
    echo "Stopping existing CNC Vector Studio automation server on port 8765 (PID: $EXISTING_PID)..."
    kill -TERM "$EXISTING_PID" 2>/dev/null || true
    sleep 0.5
  else
    echo "WARNING: Port 8765 is occupied by an unrelated process (PID: $EXISTING_PID): $CMD"
    echo "Refusing to terminate unrelated process."
    exit 1
  fi
fi

echo "Starting CNC Vector Studio Localhost Automation Server on 127.0.0.1:8765..."
exec "${DIR}/.venv/bin/python" -m cnc_vector_studio.automation.cli --port 8765 "$@"

