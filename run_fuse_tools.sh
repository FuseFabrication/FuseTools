#!/bin/bash
# Used by the app-launcher shortcut. Runs the launcher and keeps its messages
# in logs/launcher.log so problems can be seen even without a Terminal.
cd "$(dirname "$0")" || exit 1
# ChromeOS link opener lives here and is often missing from PATH when started from an icon
export PATH="$PATH:/opt/google/cros-containers/bin"
mkdir -p logs
{
  echo "=== $(date) ==="
  command -v python3 || echo "python3 NOT FOUND - run: sudo apt install python3 python3-pip python3-tk"
  python3 --version
} >> logs/launcher.log 2>&1
exec env PYTHONUNBUFFERED=1 python3 fuse_launcher.py >> logs/launcher.log 2>&1
