#!/bin/bash
# Build PAC Manager Flatpak using Docker with flatpak-builder inside SDK
# Run from repository root: ./build-flatpak-v2.sh

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=== Building Flatpak using SDK directly ==="

# Use the SDK directly to run flatpak-builder with proper environment
docker run --rm \
    --name pac-manager-flatpak-build \
    --privileged \
    -v "${REPO_ROOT}:/src" \
    -v /var/tmp:/var/tmp \
    -w /src \
    flatpak run --command=bash --filesystem=host org.gnome.Sdk//51 -c "
        cd /src
        flatpak-builder --force-clean --install --user --allow-missing-runtimes \
            build-dir flatpak/org.pacmanager.PACManager.yml
    "