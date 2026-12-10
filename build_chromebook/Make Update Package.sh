#!/bin/bash
# Usage:  bash "Make Update Package.sh" [scripts|full]     (default: scripts)
#   scripts = tool scripts and settings only (small - the usual update)
#   full    = the whole program (after a rebuild or a new library)
cd "$(dirname "$0")" || exit 1
python3 build_linux.py update "${1:-scripts}"
