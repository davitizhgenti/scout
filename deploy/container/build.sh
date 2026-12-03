#!/usr/bin/env bash
# Build the two images: opportunity:web (page, API, CLI; small) and opportunity:worker (adds PyTorch and the ML extra).
#
#   deploy/container/build.sh            # the worker with CUDA 12.6 PyTorch (for a GTX 1050 Ti or any NVIDIA card)
#   deploy/container/build.sh --cpu      # the worker with CPU-only PyTorch
#   deploy/container/build.sh --no-ml    # the worker without PyTorch at all (rules only; same image as web)
#
# Uses podman if present, else docker. The image format is docker's so the health check is kept.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
CPU=0; ML=1; PREFIX="localhost/opportunity"
while [ $# -gt 0 ]; do
  case "$1" in
    --cpu) CPU=1; shift ;;
    --no-ml) ML=0; shift ;;
    --tag-prefix) PREFIX="${2:?--tag-prefix needs a name}"; shift 2 ;;
    -h|--help) sed -n '2,8p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done
if command -v podman >/dev/null; then ENGINE=(podman build --format docker); elif command -v docker >/dev/null; then ENGINE=(docker build); else echo "neither podman nor docker found" >&2; exit 1; fi
cd "$ROOT"
"${ENGINE[@]}" --target core -t "$PREFIX:web" .
if [ "$ML" = 0 ]; then
  "${ENGINE[@]}" --target core -t "$PREFIX:worker" .
elif [ "$CPU" = 1 ]; then
  "${ENGINE[@]}" --target ml -t "$PREFIX:worker" .
else
  "${ENGINE[@]}" --target ml --build-arg TORCH_INDEX=https://download.pytorch.org/whl/cu126 -t "$PREFIX:worker" .
fi
echo "built $PREFIX:web and $PREFIX:worker"
