#!/usr/bin/env bash
# CNC Vector Studio - Desktop Application Launcher
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export QT_MAC_WANTS_LAYER=1

APP_BUNDLE="${DIR}/dist/CNC Vector Studio.app"
if [ "$1" == "--bundle" ] && [ -d "${APP_BUNDLE}" ]; then
    shift
    echo "Launching CNC Vector Studio native macOS application bundle..."
    exec "${APP_BUNDLE}/Contents/MacOS/CNC Vector Studio" "$@"
else
    if [ "$1" == "--dev" ]; then shift; fi
    echo "Starting CNC Vector Studio Desktop Application (.venv Python)..."
    exec "${DIR}/.venv/bin/python" -m cnc_vector_studio.app "$@"
fi

