#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
if [ ! -f .venv/installed-2793806f67 ]; then
  .venv/bin/python -m pip install -r requirements.txt
  .venv/bin/python -m playwright install --with-deps chromium
  touch .venv/installed-2793806f67
fi
exec .venv/bin/python -B -u -X utf8 member_radar.py "${1:---start}"
