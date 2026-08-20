#!/usr/bin/env bash
# Install ADB (platform-tools) next to this project — Ubuntu/Linux.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
dest="$root/platform-tools"

if [ -x "$dest/adb" ]; then
    echo "adb already present: $dest/adb"
    exit 0
fi

url="https://dl.google.com/android/repository/platform-tools-latest-linux.zip"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

echo "Downloading ADB platform-tools (Linux)..."
curl -fSL --retry 3 -o "$tmp/platform-tools.zip" "$url"

mkdir -p "$dest"
if command -v unzip >/dev/null 2>&1; then
    unzip -q "$tmp/platform-tools.zip" -d "$tmp"
    rm -rf "$dest"
    mv "$tmp/platform-tools" "$dest"
else
    python3 - "$tmp/platform-tools.zip" "$dest" <<'PY'
import sys, zipfile, pathlib
z, dest = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
dest.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(z) as zf:
    for n in zf.namelist():
        parts = pathlib.PurePosixPath(n).parts
        if len(parts) > 1 and pathlib.Path(*parts[1:]).name:
            base = pathlib.Path(*parts[1:])
            base.parent.mkdir(parents=True, exist_ok=True)
            (dest / base).write_bytes(zf.read(n))
PY
fi

chmod +x "$dest/adb" 2>/dev/null || true
"$dest/adb" version
