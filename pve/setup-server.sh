#!/bin/bash
# Run inside the new server VM: install what ./provision needs.
set -euo pipefail
sudo apt-get update
sudo apt-get install -y --no-install-recommends ca-certificates curl docker-buildx \
  docker-cli docker-compose docker.io git libarchive-tools
sudo usermod -aG docker "$USER"
echo "Done. Log out and back in, then continue with the README."
