#!/bin/bash
# Builds the Fuse Tools program for Chromebook (Linux mode). Needs internet once, to fetch libraries.
cd "$(dirname "$0")" || exit 1
if ! python3 -c "import venv, tkinter" 2>/dev/null; then
  echo "One-time setup needed. Run this, then run this script again:"
  echo "  sudo apt update && sudo apt install -y python3 python3-venv python3-pip python3-tk"
  exit 1
fi
python3 -m venv .buildenv || exit 1
.buildenv/bin/python build_linux.py build
