#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
mode="${1:---start}"
if [ ! -f .venv/installed-8ffbfb46a4 ]; then
  .venv/bin/python -m pip install -r requirements.txt
  touch .venv/installed-8ffbfb46a4
fi
case "$mode" in
  --start|--run|--check|--setup|--login|--more|--add)
    if [ ! -f .venv/chromium-1.66.0 ]; then
      .venv/bin/python -m playwright install --with-deps chromium
      touch .venv/chromium-1.66.0
    fi
    ;;
esac
exec .venv/bin/python -B -u -X utf8 member_radar.py "$mode"
