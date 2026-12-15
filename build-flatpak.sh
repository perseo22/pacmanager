#!/bin/bash
# Build PAC Manager Flatpak using Docker
# Run from repository root: ./build-flatpak.sh

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGE_NAME="pac-manager-flatpak-builder"
CONTAINER_NAME="pac-manager-flatpak-build-$(date +%s)"

echo "=== Building Flatpak builder image ==="
docker build -f "${REPO_ROOT}/Dockerfile.flatpak" -t "${IMAGE_NAME}" "${REPO_ROOT}"

echo "=== Running Flatpak build ==="
docker run --rm \
    --name "${CONTAINER_NAME}" \
    --privileged \
    -v "${REPO_ROOT}:/src" \
    "${IMAGE_NAME}"

echo "=== Build complete ==="
echo "Check for bundle at: ${REPO_ROOT}/build-dir/"
ls -la "${REPO_ROOT}/build-dir/" 2>/dev/null || echo "No build-dir found (check container output)"