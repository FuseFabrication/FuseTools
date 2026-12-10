#!/bin/bash
cd "$(dirname "$0")"
python3 -m pip install --quiet --disable-pip-version-check numpy scipy pillow matplotlib openpyxl || { echo "Could not install add-ons"; read -p "Press Enter"; exit 1; }
python3 nest_tool.py
