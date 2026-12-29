#!/bin/sh
# Mac and Linux: sets up on first run, then starts the app.
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
export OPEN_BROWSER=1
exec .venv/bin/python run.py
