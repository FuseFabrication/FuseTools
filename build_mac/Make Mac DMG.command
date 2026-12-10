#!/bin/bash
# Packs the built "Fuse Tools.app" into a .dmg (dist/FuseTools-<version>-mac.dmg).
cd "$(dirname "$0")" || exit 1
PY=/usr/bin/python3
[ -x .buildenv/bin/python ] && PY=.buildenv/bin/python
"$PY" build_mac.py dmg
echo
read -r -p "Press Enter to close..." _
