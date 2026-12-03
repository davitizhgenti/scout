#!/bin/sh
# Container entrypoint: on the first start, fill an empty config folder with the project's defaults, then run the command.
# Files already there are never touched, so edits survive upgrades; a read-only config mount is left alone.
set -e
CONFIG_DIR="$(dirname "${OPP_CONFIG:-/config/pipeline.yaml}")"
DEFAULTS="${OPP_DEFAULT_CONFIG:-/opt/opportunity/config-default}"
if [ ! -e "$CONFIG_DIR/pipeline.yaml" ] && [ -w "$CONFIG_DIR" ]; then
  echo "opportunity: seeding $CONFIG_DIR with the default configuration" >&2
  cp -rn "$DEFAULTS/." "$CONFIG_DIR/"
fi
exec "$@"
