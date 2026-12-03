#!/usr/bin/env bash
# Is the installation healthy? Run it as the hostd user. Exit status 1 when something needs attention.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="$(cd "$HERE/../.." && pwd)"
APPS_DIR="${HOSTD_APPS:-$HOME/.config/hostd/apps}"
PORT="${PORT:-$(sed -n 's/.*--port \([0-9]*\).*/\1/p' "$APPS_DIR/opportunity-web.toml" 2>/dev/null | head -1)}"; PORT="${PORT:-8480}"
BAD=0
ok()   { printf '  ok    %s\n' "$1"; }
warn() { printf '  WARN  %s\n' "$1"; }
bad()  { printf '  FAIL  %s\n' "$1"; BAD=1; }

echo "the machine"
if command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1; then
  ok "GPU: $(nvidia-smi --query-gpu=name,driver_version --format=csv,noheader | head -1)"
else
  warn "no NVIDIA driver answered: the worker will run on the CPU"
fi
if [ -x "$HOME_DIR/.venv/bin/python" ]; then
  out="$("$HOME_DIR/.venv/bin/python" -c 'import torch; print(torch.cuda.is_available(), torch.version.cuda)' 2>/dev/null)" || out=""
  case "$out" in
    "True "*) ok "PyTorch sees the GPU (CUDA ${out#True })" ;;
    "False "*) warn "PyTorch is installed but cannot use the GPU: embeddings run on the CPU" ;;
    *) warn "PyTorch is not installed (rules only)" ;;
  esac
else
  bad "no virtual environment in $HOME_DIR/.venv: run install.sh"
fi

echo "hostd"
if ! command -v hostctl >/dev/null; then bad "hostctl not found"; exit 1; fi
for app in opportunity-web opportunity-worker; do
  if hostctl ps 2>/dev/null | grep -q "$app"; then ok "$app is running"; else bad "$app is not running (hostctl start $app)"; fi
done

echo "the service on port $PORT"
get() {   # get URL: prints the status code, then the body
  python3 - "$1" <<'PY'
import sys, urllib.request, urllib.error
try:
    r = urllib.request.urlopen(sys.argv[1], timeout=10)
    print(r.status); sys.stdout.write(r.read(4000000).decode())
except urllib.error.HTTPError as e:
    print(e.code); sys.stdout.write(e.read().decode())
except Exception as e:
    print(0); print(e)
PY
}
if [ "$(get "http://127.0.0.1:$PORT/healthz" | head -1)" = 200 ]; then ok "alive (/healthz)"; else bad "http://127.0.0.1:$PORT/healthz does not answer"; fi
if [ "$(get "http://127.0.0.1:$PORT/" | head -1)" = 200 ]; then ok "the page is served at /"; else bad "the page is not served"; fi
health="$(get "http://127.0.0.1:$PORT/health" | tail -n +2)"
python3 - "$health" <<'PY' || BAD=1
import json, sys
try:
    h = json.loads(sys.argv[1])
except Exception:
    print("  FAIL  /health did not answer"); sys.exit(1)
state = "current" if h["status"] == "ok" else "stale (no finished run in 6 hours; it may still be on its first run)"
print(f"  {'ok  ' if h['status'] == 'ok' else 'WARN'}  processing is {state}; {h['items']} opportunities; device {h['device']}")
flagged = [n for n, s in h["sources"].items() if s["flagged"]]
if flagged:
    print("  WARN  sources that keep returning nothing: " + ", ".join(flagged))
print(f"  {'ok  ' if h['feeds'] else 'WARN'}  {len(h['feeds'])} interests defined" + ("" if h["feeds"] else " (create one in the page, Interests tab)"))
PY
if [ "$BAD" = 0 ]; then echo "all good"; else echo "something needs attention"; exit 1; fi
