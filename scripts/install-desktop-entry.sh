#!/usr/bin/env bash
set -euo pipefail

# Install (or remove with --uninstall) the XDG desktop launcher and icon
# so YTMusic Connect (Winamp GUI) appears in the Linux applications menu.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_ID="ytmusic-gui"

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
APPS_DIR="$DATA_HOME/applications"
ICON_DIR="$DATA_HOME/icons/hicolor/scalable/apps"
DESKTOP_FILE="$APPS_DIR/$APP_ID.desktop"
ICON_FILE="$ICON_DIR/$APP_ID.svg"
ICON_SRC="$SCRIPT_DIR/$APP_ID.svg"

if [[ "${1:-}" == "--uninstall" ]]; then
    rm -f "$DESKTOP_FILE" "$ICON_FILE"
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS_DIR" || true
    command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -f -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
    echo "Removed desktop entry ($DESKTOP_FILE) and icon ($ICON_FILE)."
    exit 0
fi

EXEC_PATH="$REPO_DIR/.venv/bin/$APP_ID"
if [[ ! -x "$EXEC_PATH" ]]; then
    if command -v "$APP_ID" >/dev/null 2>&1; then
        EXEC_PATH="$(command -v "$APP_ID")"
    else
        echo "Error: $EXEC_PATH not found. Install the project into .venv first." >&2
        exit 1
    fi
fi

mkdir -p "$APPS_DIR" "$ICON_DIR"
cp "$ICON_SRC" "$ICON_FILE"

cat >"$DESKTOP_FILE" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=YTMusic Connect
GenericName=YouTube Music Remote
Comment=Winamp-style desktop remote for Android YouTube Music over ADB
Exec=$EXEC_PATH
Icon=$APP_ID
Terminal=false
Categories=AudioVideo;Audio;Player;Music;
Keywords=music;youtube;ytmusic;ytmusic-connect;winamp;android;adb;remote;
StartupNotify=true
StartupWMClass=$APP_ID
EOF

chmod 644 "$DESKTOP_FILE" "$ICON_FILE"

if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$DESKTOP_FILE"
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR"
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
fi

echo "Installed desktop launcher: $DESKTOP_FILE"
echo "Installed application icon: $ICON_FILE"
