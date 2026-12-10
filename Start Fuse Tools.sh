#!/bin/bash
# Fuse Tools launcher for Chromebook (Linux) / Mac.
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 was not found. Run:  sudo apt install python3 python3-pip python3-tk"
  exit 1
fi
python3 fuse_launcher.py
