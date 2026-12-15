#!/bin/bash
# Manual Flatpak build without flatpak-builder
# Avoids bwrap sandbox conflicts with Docker

set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=== Step 1: Build app inside GNOME SDK container ==="
docker run --rm --privileged -v "${REPO_ROOT}:/src" -w /src pac-manager-flatpak-build bash -c "
    rm -rf build
    meson setup build --prefix=/app
    meson compile -C build
    meson install -C build --destdir /tmp/flatpak-build
"

echo "=== Step 2: Initialize Flatpak build directory ==="
flatpak build-init /tmp/flatpak-build-dir org.pacmanager.PACManager org.gnome.Platform org.gnome.Sdk 51

echo "=== Step 3: Import built files ==="
flatpak build-import /tmp/flatpak-build-dir --directory /tmp/flatpak-build

echo "=== Step 4: Finish build (apply finish-args) ==="
flatpak build-finish /tmp/flatpak-build-dir \
    --share=network \
    --socket=wayland \
    --socket=fallback-x11 \
    --socket=ssh-auth \
    --filesystem=home \
    --talk-name=org.freedesktop.secrets \
    --talk-name=org.freedesktop.Notifications \
    --talk-name=org.freedesktop.Flatpak \
    --device=dri \
    --socket=cups \
    --socket=pulseaudio \
    --filesystem=xdg-run/ssh-agent \
    --filesystem=/tmp \
    --filesystem=/etc/ssh:ro \
    --env=PYTHONPATH=/app/lib/python3.12/site-packages \
    --command=pac \
    --dbus-name=org.pacmanager.PACManager

echo "=== Step 4: Export and bundle ==="
flatpak build-export /tmp/flatpak-repo /tmp/flatpak-build-dir
flatpak build-bundle /tmp/flatpak-repo /tmp/pac-manager-5.0.0.flatpak org.pacmanager.PACManager

echo "=== Build complete ==="
ls -la /tmp/pac-manager-5.0.0.flatpak