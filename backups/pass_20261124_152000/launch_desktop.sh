#!/usr/bin/env bash
# CNC Vector Studio - Desktop Application Launcher
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export QT_MAC_WANTS_LAYER=1
echo "Starting CNC Vector Studio Desktop Application (Full-Screen Clean CAD)..."
exec "${DIR}/.venv/bin/python" -m cnc_vector_studio.ui.main_window "$@"

