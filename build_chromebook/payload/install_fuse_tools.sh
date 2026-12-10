#!/bin/bash
# Installs Fuse Tools for this user (no admin needed) and adds it to the app menu.
SRC="$(cd "$(dirname "$0")" && pwd)"
DST="$HOME/.local/share/FuseTools"
if [ "$SRC" != "$DST" ]; then
  echo "Installing Fuse Tools to $DST ..."
  mkdir -p "$DST" && cp -r "$SRC"/. "$DST"/ || { echo "The copy failed."; exit 1; }
fi
chmod +x "$DST/FuseTools"
mkdir -p "$HOME/.local/share/applications"
cat > "$HOME/.local/share/applications/fuse-tools.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Fuse Tools
Comment=Fuse Fabrication engineering tools
Exec="$DST/FuseTools"
Path=$DST
Icon=$DST/assets/fuse_icon.png
Terminal=false
Categories=Utility;
DESK
chmod +x "$HOME/.local/share/applications/fuse-tools.desktop"
echo
echo "Done. Open the Linux apps in the launcher and click 'Fuse Tools'."
