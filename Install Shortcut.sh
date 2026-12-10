#!/bin/bash
# Adds "Fuse Tools" to the app launcher (Chromebook Linux / Linux desktop).
DIR="$(cd "$(dirname "$0")" && pwd)"
APPS="$HOME/.local/share/applications"
# A link with no spaces in its path: the Chromebook app launcher can choke on spaces
LINK="$HOME/.fuse-tools"
ln -sfn "$DIR" "$LINK"
mkdir -p "$APPS"
# Make sure the start script exists (older copies of the folder don't have it)
if [ ! -f "$DIR/run_fuse_tools.sh" ]; then
cat > "$DIR/run_fuse_tools.sh" <<'RUNEOF'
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
RUNEOF
  echo "Created missing run_fuse_tools.sh"
fi
if [ ! -f "$DIR/fuse_launcher.py" ]; then
  echo "ERROR: fuse_launcher.py is not in this folder ($DIR)."
  echo "Run this from inside the Fuse Tools folder."
  exit 1
fi
if ! grep -q open_browser "$DIR/fuse_launcher.py"; then
  echo "NOTE: this copy of fuse_launcher.py is old. Replace the whole Fuse Tools"
  echo "folder with the newest zip so the browser opens automatically."
fi
chmod +x "$DIR/run_fuse_tools.sh" "$DIR/Start Fuse Tools.sh" 2>/dev/null
rm -f "$APPS/fuse-tools.desktop"
cat > "$APPS/fuse-tools.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Fuse Tools
Comment=Fuse Fabrication engineering tools
Exec=bash $LINK/run_fuse_tools.sh
Icon=$LINK/assets/fuse_icon.png
Terminal=false
StartupNotify=false
Categories=Utility;
EOF
chmod +x "$APPS/fuse-tools.desktop"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS" 2>/dev/null
echo
echo "Done. Fuse Tools is now in your app launcher (search 'Fuse Tools' or"
echo "look in the 'Linux apps' folder). Right-click its icon > Pin to shelf."
echo "It can take a few seconds to appear. Moved the folder? Run this again."
echo "If the page does not open, go to  http://localhost:8800  in Chrome."
echo "Problems are written to:  $DIR/logs/launcher.log"
echo "(The shortcut uses the link $LINK, which points to this folder.)"
