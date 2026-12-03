#!/usr/bin/env bash
# Remove the apps from hostd. Your database, the models and the checkout stay; delete them yourself if you want them gone.
set -euo pipefail
APPS_DIR="${HOSTD_APPS:-$HOME/.config/hostd/apps}"
for app in opportunity-screen opportunity-worker opportunity-web opportunity-solver; do
  hostctl stop "$app" 2>/dev/null || true
  file="${APPS_DIR:?}/${app:?}.toml"
  if [ -f "$file" ]; then rm -f -- "$file"; echo "removed $app"; fi
done
echo "kept: ${OPP_DATA:-$HOME/.local/share/opportunity} (database, backups), ${OPP_MODELS:-$HOME/.cache/opportunity-models} (models)"
