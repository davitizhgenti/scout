#!/usr/bin/env bash
# Update the installed engine: pull the checkout, refresh the dependencies, restart the apps. Your data is untouched.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="$(cd "$HERE/../.." && pwd)"
cd "$HOME_DIR"
if [ -d .git ]; then git pull --ff-only; else echo "not a git checkout: copy the new files in yourself, then run this again" >&2; fi
.venv/bin/pip install --quiet -e ".[ml]" -c constraints.txt 2>/dev/null || .venv/bin/pip install --quiet -e .
if .venv/bin/opp check >/dev/null 2>&1; then echo "config ok"; else echo "opp check reported a problem: run it by hand before restarting" >&2; exit 1; fi
for app in opportunity-web opportunity-worker; do hostctl restart "$app"; done
echo "updated and restarted"
