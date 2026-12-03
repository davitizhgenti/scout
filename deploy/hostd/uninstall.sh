#!/usr/bin/env bash
# Remove the hostd app. The volumes (your configuration, every database, the models) and the images stay; remove them
# yourself with `podman volume rm` and `podman rmi` if you want them gone.
set -euo pipefail
APPS="${HOSTD_APPS:-$HOME/.config/hostd/apps}"
hostctl stop opportunity 2>/dev/null || true
rm -f -- "$APPS/opportunity.toml"
rm -rf -- "${APPS:?}/opportunity"
echo "removed the opportunity app; kept its volumes and images"
