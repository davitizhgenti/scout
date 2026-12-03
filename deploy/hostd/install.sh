#!/usr/bin/env bash
# Install the Opportunity Engine as hostd apps. Run it as the user hostd runs as, from a checkout of the project:
#
#     deploy/hostd/install.sh --contact you@example.org
#
# It builds a virtual environment in the checkout (with PyTorch for CUDA 12.6, the last build that supports a
# GTX 1050 Ti), keeps the database in ~/.local/share/opportunity, writes the app files into hostd's apps folder,
# stores your contact address as the hostd secret opp-contact, and starts the apps. Safe to run again.
set -euo pipefail

usage() {
  cat <<'USAGE'
usage: install.sh --contact ADDRESS [options]

  --contact ADDRESS   sent in the User-Agent of every request, so a site can reach you (required the first time)
  --port N            the page and API port (default 8480)
  --no-solver         do not add FlareSolverr (the SIROP search then fails every run; remove that source)
  --cpu               install CPU-only PyTorch instead of the CUDA build
  --no-ml             skip the machine-learning extra entirely (rules only; much smaller)
  --no-screen         do not add the app that shows the page on the connected screen
  --no-start          write everything but do not start the apps
  --skip-python       do not build the virtual environment (for tests, or when it is already built)
  -h, --help          this text

Environment: OPP_DATA (database folder), OPP_MODELS (model cache), HOSTD_APPS (hostd's apps folder).
USAGE
}

CONTACT="${OPP_CONTACT:-}"; PORT=8480; SOLVER=1; CPU=0; ML=1; SCREEN=1; START=1; PYTHON=1
while [ $# -gt 0 ]; do
  case "$1" in
    --contact) CONTACT="${2:?--contact needs an address}"; shift 2 ;;
    --port) PORT="${2:?--port needs a number}"; shift 2 ;;
    --no-solver) SOLVER=0; shift ;;
    --cpu) CPU=1; shift ;;
    --no-ml) ML=0; shift ;;
    --no-screen) SCREEN=0; shift ;;
    --no-start) START=0; shift ;;
    --skip-python) PYTHON=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="$(cd "$HERE/../.." && pwd)"
[ -f "$HOME_DIR/pyproject.toml" ] || { echo "run this from a checkout of the project (no pyproject.toml in $HOME_DIR)" >&2; exit 1; }
DATA_DIR="${OPP_DATA:-$HOME/.local/share/opportunity}"
MODELS_DIR="${OPP_MODELS:-$HOME/.cache/opportunity-models}"
APPS_DIR="${HOSTD_APPS:-$HOME/.config/hostd/apps}"
TZ_NAME="$(cat /etc/timezone 2>/dev/null || echo UTC)"
case "$PORT" in ''|*[!0-9]*) echo "--port must be a number" >&2; exit 2 ;; esac

command -v hostctl >/dev/null || { echo "hostctl not found: run this as the user hostd runs as" >&2; exit 1; }

# 1. the contact address, kept as a hostd secret so it is not in any file
if [ -n "$CONTACT" ]; then
  printf %s "$CONTACT" | hostctl secret set opp-contact
elif [ ! -f "$HOME/.config/hostd/secrets/opp-contact" ]; then
  echo "give a contact address the first time: install.sh --contact you@example.org" >&2; exit 2
fi

# 2. the program
if [ "$PYTHON" = 1 ]; then
  command -v python3 >/dev/null || { echo "python3 is needed (3.11 or newer)" >&2; exit 1; }
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "python 3.11 or newer is needed" >&2; exit 1; }
  [ -d "$HOME_DIR/.venv" ] || python3 -m venv "$HOME_DIR/.venv"
  PIP="$HOME_DIR/.venv/bin/pip"
  "$PIP" install --quiet --upgrade pip
  if [ "$ML" = 1 ]; then
    if [ "$CPU" = 1 ]; then INDEX=https://download.pytorch.org/whl/cpu; else INDEX=https://download.pytorch.org/whl/cu126; fi
    "$PIP" install --quiet "torch<2.15" --index-url "$INDEX"
    "$PIP" install --quiet -e "$HOME_DIR[ml]" -c "$HOME_DIR/constraints.txt"
  else
    "$PIP" install --quiet -e "$HOME_DIR"
  fi
fi
mkdir -p "$DATA_DIR" "$MODELS_DIR" "$APPS_DIR"

# 3. the app files
render() {   # render TEMPLATE: fill it in and put it in hostd's apps folder
  local name out requires="" solver_env=""
  name="$(basename "$1" .toml.in)"
  out="${APPS_DIR:?}/${name:?}.toml"
  if [ "$SOLVER" = 1 ]; then requires='requires = ["opportunity-solver"]'; solver_env='OPP_SOLVER = "http://127.0.0.1:8191/v1", '; fi
  sed -e "s|@HOME_DIR@|$HOME_DIR|g" -e "s|@DATA_DIR@|$DATA_DIR|g" -e "s|@MODELS_DIR@|$MODELS_DIR|g" \
      -e "s|@PORT@|$PORT|g" -e "s|@TZ@|$TZ_NAME|g" -e "s|@REQUIRES@|$requires|g" -e "s|@SOLVER_ENV@|$solver_env|g" "$1" > "$out.new"
  if grep -q '@[A-Z_]*@' "$out.new"; then echo "unfilled placeholder in $out.new" >&2; exit 1; fi
  mv "$out.new" "$out"
  echo "wrote $out"
}
render "$HERE/apps/opportunity-web.toml.in"
render "$HERE/apps/opportunity-worker.toml.in"
if [ "$SOLVER" = 1 ]; then render "$HERE/apps/opportunity-solver.toml.in"; fi
if [ "$SCREEN" = 1 ]; then render "$HERE/apps/opportunity-screen.toml.in"; fi
sleep 2   # hostd picks up a changed app file within a second

# 4. start them
APPS="opportunity-web opportunity-worker"
if [ "$SOLVER" = 1 ]; then APPS="opportunity-solver $APPS"; fi
if [ "$START" = 1 ]; then
  for app in $APPS; do hostctl restart "$app" 2>/dev/null || hostctl start "$app"; done
fi
cat <<DONE

Installed. The page is at http://$(hostname -f 2>/dev/null || hostname):$PORT/ (and on the screen, in the Opportunities app).
Check it with:  $HERE/check.sh
Update it with: $HERE/update.sh
DONE
