# Scout as an image. Two targets from one source, both running the page, the API and the worker in one process:
#
#   core  rules only, no PyTorch (about 300 MB).
#   ml    everything in core plus PyTorch and the machine-learning extra (embeddings, GLiNER, SetFit).
#
# Build:  podman build --target core -t localhost/scout .
#         podman build --target ml --build-arg TORCH_INDEX=https://download.pytorch.org/whl/cu126 -t localhost/scout .
# (cu126 is the last PyTorch build that supports a GTX 1050 Ti; use the default CPU index when there is no NVIDIA card.)
#
# State lives in four folders you mount: /config (pipeline.yaml, feeds, profiles; seeded on the first start), /personal
# (your own profile and feeds, where the page saves), /data (the databases and backups) and /models (downloaded models).
# The program runs as the unprivileged user `scout`.

FROM python:3.12-slim AS base
WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SCOUT_CONFIG=/config/pipeline.yaml \
    SCOUT_DATA=/data \
    HF_HOME=/models
RUN useradd --system --uid 10001 --create-home --home-dir /home/scout scout \
 && mkdir -p /config /personal /data /models && chown scout:scout /config /personal /data /models
COPY pyproject.toml README.md constraints.txt ./
COPY scout ./scout
COPY plugins ./plugins
COPY sources ./sources
COPY config ./config
RUN pip install .
# Plugins (connectors, stages, formats) and sources are folders loaded by path: mount your own over these and a change
# needs no rebuild. The default configuration is copied into an empty /config on the first start.
COPY plugins /plugins
COPY sources /sources
COPY config /opt/scout/config-default
COPY deploy/entrypoint.sh /usr/local/bin/scout-entrypoint
ENTRYPOINT ["scout-entrypoint"]

FROM base AS core
USER scout
EXPOSE 8480
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8480/healthz', timeout=4).status == 200 else 1)"
CMD ["scout", "serve", "--host", "0.0.0.0", "--port", "8480", "--worker"]

FROM base AS ml-build
ARG TORCH_INDEX=https://download.pytorch.org/whl/cpu
RUN pip install "torch<2.15" --index-url "$TORCH_INDEX" \
 && pip install ".[ml]" -c constraints.txt

FROM ml-build AS ml
USER scout
EXPOSE 8480
CMD ["scout", "serve", "--host", "0.0.0.0", "--port", "8480", "--worker"]
