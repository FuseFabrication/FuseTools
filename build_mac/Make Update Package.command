#!/bin/bash
# Makes a FuseToolsUpdate folder for a USB drive.
#   Double-click: scripts and settings only (small - the usual update; also fits Windows and Chromebook)
#   From Terminal with "full": the whole Mac program (after a rebuild; this kind of Mac only)
cd "$(dirname "$0")" || exit 1
PY=/usr/bin/python3
[ -x .buildenv/bin/python ] && PY=.buildenv/bin/python
"$PY" build_mac.py update "${1:-scripts}"
echo
read -r -p "Press Enter to close..." _
