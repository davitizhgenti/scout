#!/usr/bin/env bash
# Install the Opportunity Engine as ONE hostd compose app built from container images. Run it as the user hostd runs as,
# from a checkout of the project:
#
#     deploy/hostd/install-container.sh --contact you@example.org --gpu
#
# The alternative to install.sh: nothing is installed on the host except the images and two files in hostd's apps folder,
# and removing it leaves the machine as it was. It needs hostd's `compose` add-on (podman-compose).
set -euo pipefail

usage() {
  cat <<'USAGE'
usage: install-container.sh --contact ADDRESS [options]

  --contact ADDRESS   sent in the User-Agent of every request (required the first time); stored as the hostd secret opp-contact
  --port N            the page and API port (default 8480)
  --gpu               give the worker the NVIDIA card (needs the NVIDIA container toolkit's CDI spec; see docs/hostd.md)
  --cpu               build the worker with CPU-only PyTorch (the default without --gpu)
  --no-ml             a worker without PyTorch (rules only; much smaller)
  --no-build          do not build the images (they already exist)
  --no-status         leave out the status page hostd's menu shows (what the engine is doing; deploy/hostd/status)
  --no-start          write the files but do not start the app
  -h, --help          this text

Environment: HOSTD_APPS (hostd's apps folder).
USAGE
}

CONTACT=""; PORT=8480; GPU=0; CPU=0; ML=1; BUILD=1; START=1; STATUS=1
while [ $# -gt 0 ]; do
  case "$1" in
    --contact) CONTACT="${2:?--contact needs an address}"; shift 2 ;;
    --port) PORT="${2:?--port needs a number}"; shift 2 ;;
    --gpu) GPU=1; shift ;;
    --cpu) CPU=1; shift ;;
    --no-ml) ML=0; shift ;;
    --no-build) BUILD=0; shift ;;
    --no-status) STATUS=0; shift ;;
    --no-start) START=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done
case "$PORT" in ''|*[!0-9]*) echo "--port must be a number" >&2; exit 2 ;; esac
if [ "$GPU" = 1 ] && [ "$CPU" = 1 ]; then echo "--gpu and --cpu contradict each other" >&2; exit 2; fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
APPS_DIR="${HOSTD_APPS:-$HOME/.config/hostd/apps}"
TZ_NAME="$(cat /etc/timezone 2>/dev/null || echo UTC)"
command -v hostctl >/dev/null || { echo "hostctl not found: run this as the user hostd runs as" >&2; exit 1; }

if [ -n "$CONTACT" ]; then
  printf %s "$CONTACT" | hostctl secret set opp-contact
elif [ ! -f "$HOME/.config/hostd/secrets/opp-contact" ]; then
  echo "give a contact address the first time: install-container.sh --contact you@example.org" >&2; exit 2
fi

if [ "$GPU" = 1 ] && [ ! -e /etc/cdi/nvidia.yaml ] && [ ! -e /var/run/cdi/nvidia.yaml ]; then
  echo "warning: no CDI spec for the NVIDIA card (/etc/cdi/nvidia.yaml). Rootless containers cannot use the GPU until an admin runs:" >&2
  echo "    sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml     (from the nvidia-container-toolkit package)" >&2
  echo "the worker will still start and fall back to the CPU." >&2
fi

if [ "$BUILD" = 1 ]; then
  flags=()
  if [ "$ML" = 0 ]; then flags+=(--no-ml); elif [ "$GPU" = 0 ]; then flags+=(--cpu); fi
  "$ROOT/deploy/container/build.sh" "${flags[@]}"
  if [ "$STATUS" = 1 ]; then
    if command -v podman >/dev/null; then ENGINE=(podman build --format docker); else ENGINE=(docker build); fi
    (cd "$ROOT" && "${ENGINE[@]}" -t localhost/opportunity:hostd deploy/hostd/status)
  fi
fi

mkdir -p "$APPS_DIR/opportunity"
if [ "$GPU" = 1 ]; then gpu_lines='devices:\n      - nvidia.com/gpu=all'; else gpu_lines='# no GPU: the worker uses the CPU'; fi
sed -e "s|# @GPU@|$gpu_lines|" "$ROOT/deploy/container/compose.yaml" > "$APPS_DIR/opportunity/compose.yaml.new"
if [ "$STATUS" = 1 ]; then   # the status page is one more service of the project, after `services:`
  sed -i -e "/^services:/r $HERE/status/service.yaml" "$APPS_DIR/opportunity/compose.yaml.new"
fi
mv "$APPS_DIR/opportunity/compose.yaml.new" "$APPS_DIR/opportunity/compose.yaml"
if [ "$STATUS" = 1 ]; then status_line='status    = { url = "http://127.0.0.1:8481/status" }'; else status_line=''; fi
sed -e "s|@PORT@|$PORT|g" -e "s|@TZ@|$TZ_NAME|g" -e "s|@STATUS@|$status_line|" "$HERE/apps/opportunity.toml.in" > "$APPS_DIR/opportunity.toml.new"
if grep -q '@[A-Z_]*@' "$APPS_DIR/opportunity.toml.new"; then echo "unfilled placeholder in the app file" >&2; exit 1; fi
mv "$APPS_DIR/opportunity.toml.new" "$APPS_DIR/opportunity.toml"
echo "wrote $APPS_DIR/opportunity.toml and $APPS_DIR/opportunity/compose.yaml"
sleep 2   # hostd picks up a changed app file within a second

if [ "$START" = 1 ]; then hostctl restart opportunity 2>/dev/null || hostctl start opportunity; fi
cat <<DONE

Installed. The page is at http://$(hostname -f 2>/dev/null || hostname):$PORT/ once the containers are up (the first start downloads FlareSolverr).
Stop and remove: hostctl stop opportunity; rm "$APPS_DIR/opportunity.toml"; rm -r "$APPS_DIR/opportunity"   (the volumes keep your data)
DONE
