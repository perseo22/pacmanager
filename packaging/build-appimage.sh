#!/usr/bin/env bash
# Build a PAC Manager AppImage.
# Requires: meson, ninja, appimagetool, and the system Python/GTK4 runtime
# (python3, python3-gi, gtk4, libadwaita, vte4, python3-yaml, python3-cryptography).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="${1:-$ROOT/dist}"
BUILD_DIR="${BUILD_DIR:-$ROOT/build-appimage}"
APPDIR="$(mktemp -d /tmp/pac-manager-appdir.XXXXXX)"
trap 'rm -rf "$APPDIR"' EXIT

cd "$ROOT"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' src/pac_manager/__init__.py)"
ARCH="${ARCH:-$(uname -m)}"

rm -rf "$BUILD_DIR"
meson setup "$BUILD_DIR" \
  --prefix=/usr \
  --buildtype=release \
  -Dpython.bytecompile=0 \
  -Dman_page=true
meson compile -C "$BUILD_DIR"
meson install -C "$BUILD_DIR" --destdir "$APPDIR"

# AppRun: locate the bundled Python package and data, then start the app.
cat > "$APPDIR/AppRun" <<'APPRUN'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
SITE="$(find "$HERE/usr/lib" -maxdepth 3 -type d -name site-packages | head -n 1)"
export PYTHONPATH="${SITE}${PYTHONPATH:+:${PYTHONPATH}}"
export PAC_MANAGER_DATA_DIR="${HERE}/usr/share"
export PAC_MANAGER_LOCALE_DIR="${HERE}/usr/share/locale"
export XDG_DATA_DIRS="${HERE}/usr/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
exec python3 -m pac_manager "$@"
APPRUN
chmod +x "$APPDIR/AppRun"

cp data/org.pacmanager.PACManager.desktop "$APPDIR/"
cp data/icons/hicolor/256x256/apps/org.pacmanager.PACManager.png "$APPDIR/"
cp data/icons/hicolor/scalable/apps/org.pacmanager.PACManager.svg "$APPDIR/"

chmod 755 "$APPDIR"
chmod -R a+rX "$APPDIR"

mkdir -p "$OUT_DIR"
VERSION="$VERSION" ARCH="$ARCH" appimagetool --no-appstream \
  "$APPDIR" "$OUT_DIR/pac-manager-$VERSION-$ARCH.AppImage"
