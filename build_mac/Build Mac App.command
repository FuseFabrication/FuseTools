#!/bin/bash
# Builds "Fuse Tools.app" on a Mac. Needs internet once, to fetch libraries.
# Double-click it in Finder (first time: right-click > Open), or run it in Terminal.
cd "$(dirname "$0")" || exit 1

# Prefer Python 3.13 (the STEP Viewer library has no build for the newest Python).
# The python.org installer is best: it includes tkinter, which RADAN SYM to DXF uses.
PY=""
for c in /Library/Frameworks/Python.framework/Versions/3.13/bin/python3.13 \
         /opt/homebrew/bin/python3.13 /usr/local/bin/python3.13 \
         /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 \
         /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 \
         "$(command -v python3.13)" "$(command -v python3.12)"; do
  if [ -n "$c" ] && [ -x "$c" ]; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Python 3.13 was not found."
  echo "Install it from https://www.python.org/downloads/macos/ (the 'macOS 64-bit universal2 installer'),"
  echo "then run this again."
  read -r -p "Press Enter to close..." _
  exit 1
fi
echo "Using $PY"
"$PY" --version

# A private environment so nothing is installed into the Mac's own Python.
if [ ! -x .buildenv/bin/python ]; then
  "$PY" -m venv .buildenv || { read -r -p "Could not make the build environment. Press Enter..." _; exit 1; }
fi
.buildenv/bin/python -m pip install --quiet --upgrade pip
.buildenv/bin/python build_mac.py build
echo
read -r -p "Press Enter to close..." _
