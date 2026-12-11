#!/usr/bin/env bash
# Run the project's compose.yaml as one hostd app. Run it as the user hostd runs as, from a checkout of the project:
#
#     deploy/hostd/install.sh --contact you@example.org --gpu
#
# It builds the image, writes the compose project hostd runs (compose.yaml, plus the GPU and hostd's status page if
# chosen) and one app file into hostd's apps folder, and starts the app. Nothing else on the machine changes. It needs
# hostd's `compose` add-on (sudo hostd-setup add compose). Safe to run again: that is how you update.
set -euo pipefail

usage() {
  cat <<'USAGE'
usage: install.sh --contact ADDRESS [--port N] [--ml | --gpu] [--no-status] [--no-build] [--no-start]

  --contact ADDRESS   sent in the User-Agent of every request (needed the first time); kept as the hostd secret scout-contact
  --port N            the page and API port (default 8480)
  --ml                include the machine-learning stages (PyTorch on the CPU; a much larger image)
  --gpu               the machine-learning stages on the NVIDIA card (needs NVIDIA's CDI spec; see compose.gpu.yaml)
  --no-status         leave out the status page hostd's menu shows (deploy/hostd/status)
  --no-build          use the images already built
  --no-start          write the files but do not start the app
Environment: HOSTD_APPS (hostd's apps folder).
USAGE
}

CONTACT=""; PORT=8480; ML=0; GPU=0; STATUS=1; BUILD=1; START=1
while [ $# -gt 0 ]; do
  case "$1" in
    --contact) CONTACT="${2:?--contact needs an address}"; shift 2 ;;
    --port) PORT="${2:?--port needs a number}"; shift 2 ;;
    --ml) ML=1; shift ;;
    --gpu) GPU=1; ML=1; shift ;;
    --no-status) STATUS=0; shift ;;
    --no-build) BUILD=0; shift ;;
    --no-start) START=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done
case "$PORT" in ''|*[!0-9]*) echo "--port must be a number" >&2; exit 2 ;; esac

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
APPS="${HOSTD_APPS:-$HOME/.config/hostd/apps}"
command -v hostctl >/dev/null || { echo "hostctl not found: run this as the user hostd runs as" >&2; exit 1; }

SECRETS="$HOME/.config/hostd/secrets"
if [ -n "$CONTACT" ]; then
  printf %s "$CONTACT" | hostctl secret set scout-contact
elif [ ! -f "$SECRETS/scout-contact" ]; then
  echo "give a contact address the first time: install.sh --contact you@example.org" >&2; exit 2
fi
if [ "$GPU" = 1 ] && [ ! -e /etc/cdi/nvidia.yaml ] && [ ! -e /var/run/cdi/nvidia.yaml ]; then
  echo "warning: no CDI spec for the NVIDIA card; until an admin runs 'sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml'" >&2
  echo "scout cannot use the card." >&2
fi

if [ "$ML" = 1 ]; then TARGET=ml; else TARGET=core; fi
if [ "$GPU" = 1 ]; then INDEX=https://download.pytorch.org/whl/cu126; else INDEX=https://download.pytorch.org/whl/cpu; fi
if [ "$BUILD" = 1 ]; then
  podman build --format docker --target "$TARGET" --build-arg "TORCH_INDEX=$INDEX" -t localhost/scout "$ROOT"
  if [ "$STATUS" = 1 ]; then podman build --format docker -t localhost/scout:hostd "$HERE/status"; fi
fi

# hostd runs one compose file: the project's, with its build context made absolute and the chosen extras added.
mkdir -p "$APPS/scout"
compose="$APPS/scout/compose.yaml"
sed -e "s|context: \.|context: $ROOT|" -e "s|\${SCOUT_TARGET:-core}|$TARGET|" "$ROOT/compose.yaml" > "$compose.new"
if [ "$GPU" = 1 ]; then
  sed -i -e '/^      - models:\/models$/a\    devices:\n      - nvidia.com/gpu=all' "$compose.new"
fi
if [ "$STATUS" = 1 ]; then
  sed -i -e "/^services:/r $HERE/status/service.yaml" "$compose.new"
  status='status    = { url = "http://127.0.0.1:8481/status" }'
else
  status=''
fi
mv "$compose.new" "$compose"
sed -e "s|@PORT@|$PORT|g" -e "s|@TZ@|$(cat /etc/timezone 2>/dev/null || echo UTC)|g" -e "s|@STATUS@|$status|" \
  "$HERE/app.toml.in" > "$APPS/scout.toml.new"
mv "$APPS/scout.toml.new" "$APPS/scout.toml"
echo "wrote $APPS/scout.toml and $compose"

if [ "$START" = 1 ]; then
  sleep 2                                   # hostd picks up a changed app file within a second
  hostctl restart scout 2>/dev/null || hostctl start scout
  echo "the page: http://$(hostname):$PORT/ once the containers are up"
fi
