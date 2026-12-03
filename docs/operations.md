# Operations

## What runs

| Process | Command | Needs | Does |
|---|---|---|---|
| **worker** | `opp run` | the data volume; the ML extra and a GPU are optional | fetches every source on its timer, processes new records every 15 minutes, trains weekly, backs up nightly |
| **API** | `opp serve` | the data volume | serves the feed; writes only labels and pushed items |

They share one SQLite database in WAL mode, so the API can read while the worker writes. Run exactly one worker.

To run it as a service on a [hostd](hostd.md) machine, with the GPU, use `deploy/hostd/install.sh` (native) or
`deploy/hostd/install-container.sh` (images): see [Hosting on hostd](hostd.md). The images are built by `deploy/container/build.sh`
from the project's `Dockerfile` (targets `core` and `ml`); `deploy/container/compose.yaml` runs them with any compose tool.

## Docker Compose

```bash
cp .env.example .env                                       # your contact address and any secrets
docker compose up -d                                       # worker with GPU + API on 127.0.0.1:8080
docker compose -f compose.yaml -f compose.cpu.yaml up -d   # no GPU, no NVIDIA toolkit: the rules-only worker image
docker compose --profile solver up -d                      # also FlareSolverr
docker compose --profile watch up -d                       # also changedetection.io
```

| Service | Image target | Notes |
|---|---|---|
| `worker` | `ml` (torch for CUDA 12.6) | `opp run`; mounts `config`, `plugins` and `sources` read-only; `TZ` sets the job schedule's time zone; models are cached in the `models` volume (`HF_HOME`) |
| `api` | `core` (no torch) | `opp serve`; published on **`127.0.0.1:8080` only** |
| `flaresolverr` | upstream image | profile `solver`; reachable from the worker at `http://flaresolverr:8191/v1`; not published |
| `changedetection` | upstream image | profile `watch`; see [page watches](#page-watches-and-pushing-items) |

Volumes: `data` (the database, backups), `models`, `cd-data`. Because `config/`, `plugins/` and `sources/` are mounted, **editing
a config file or a plugin needs no rebuild**: restart the worker (`docker compose restart worker`). Rebuild
(`docker compose build`) only when the engine (`opp/`) or the dependencies change.

!!! warning "The shipped config expects FlareSolverr"
    `pipeline.yaml` points `solver:` at `http://flaresolverr:8191/v1` and enables the SIROP search, which needs it. Without
    `--profile solver` that source fails every run and is flagged in `/health` after three. Start the profile, or remove the
    `sirop_search` entry.

### The GPU (GTX 1050 Ti)

- A Pascal card (compute capability 6.1, 4 GB) is enough for all the models at once in fp32. Pascal has no tensor cores and
  slow fp16, so everything runs in fp32.
- PyTorch's CUDA 12.8+ wheels dropped this card; the cu126 wheels support it, and **2.14 is the last PyTorch with cu126**.
  `constraints.txt` pins `torch<2.15`, so installing the ML extra can never pull in a newer one.
- The host needs the NVIDIA driver from branch R580 (the last for Pascal) and the NVIDIA Container Toolkit.
- `device: auto` falls back to CPU, so the GPU is a speed-up, not a requirement. `/health` reports the device in use.
  Replacing the card means changing one build argument (`TORCH_INDEX`).

### Access

The API binds to `127.0.0.1`. Reach it from other devices over Tailscale or WireGuard rather than opening a port. A private
feed also means you never republish listings, which some job-board APIs forbid.

With feeds defined and `auth: tokens` (the default), every call but `/health` needs a bearer token, and a feed's token sees only
that feed ([Access](feeds.md#access)). That separates readers who share one installation; it is not protection against the
internet, so keep the port off it.

Tokens are issued from the command line and printed once; only a hash is stored:

```bash
docker compose exec api opp feed token quant-internships     # a feed's token
docker compose exec api opp feed token --admin               # the operator's: every feed, and /ingest
```

`./config` is mounted read-only in the containers, so create and edit feed and profile files on the host
(`opp feed new ...` there, or by hand); the worker picks them up on its next run.

## The viewer

`viewer/index.html` is a standalone page (no build, no libraries, no internet needed) that shows what the engine fetched: every
source with its fields and how often each is filled, its stored records, and every item with its full detail and each source's
original record.

1. Start the API (`opp serve`).
2. Allow the page to read it, once, in `pipeline.yaml`: `cors_origins: ["null"]` (a page opened from disk has the origin `null`),
   then restart the API. This lets web pages **read**; writing from a web page is never allowed.
3. Open the file in a browser. The address box at the top points it at another server. Paste a feed's token in the token box
   (it is kept in that browser only); with more than one feed a picker appears. **Feed** shows the chosen feed's items with
   their verdicts and scores, **Corpus** shows every item with no feed's opinion, **Sources** shows what each source provides.
   `#sources/greenhouse`, `#items/<id>` and `#corpus/<id>` in the address deep-link.

The page shows text scraped from the web, so it builds the page with text only (a test forbids anything else) and talks to
nothing but your API.

## FlareSolverr: Cloudflare-protected pages

SIROP's search sits behind a Cloudflare challenge. [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) is a proxy that
opens the page in a real browser, waits out the challenge and returns the HTML. It is **opt-in per source** (`via: solver`, or a
source that declares `requires_solver`) and used by no other source.

- Start it (`--profile solver`) and set `solver:` (or `$OPP_SOLVER`, e.g. `http://localhost:8191/v1` for a local run).
- It is slow (seconds per page, about two minutes for the whole SIROP run) and breaks whenever Cloudflare changes its checks. It
  cannot solve CAPTCHAs. Keep it to a few pages a day.
- Stateful sites are read in one browser session (`PageLoader.session()`), which is destroyed afterwards even on errors.
- Only use it where the site's `robots.txt` allows it; SIROP allows search use.

If a solver source starts failing, `/health` flags it after three empty or failed runs and everything else keeps working.

## Page watches and pushing items

For pages with no API or feed (a firm's student page, a competition page), run [changedetection.io](https://github.com/dgtlmoon/changedetection.io)
(`--profile watch`) and have it send a JSON webhook to `POST /ingest` when a page changes; the body must match the
[ingest schema](api.md#post-ingest). A script can do the same:

```bash
curl -X POST http://127.0.0.1:8080/ingest -H 'content-type: application/json' \
     -d '{"url": "https://example.org/program", "title": "Some Program", "source": "watch:example"}'
```

Pushed items are stored as native records of the [push connector](reference/connectors/push.md) and appear in the feed after the
next processing run (at most 15 minutes).

## Health and monitoring

`GET /health` (no token needed) returns, per source, the last success, the last count and error and whether it is **flagged**
(three runs in a row returned nothing or failed), plus each job's last run, the live scorer, the device and the number of
items. Each feed's own run is recorded as the job `feed:<name>` (see `opp feeds` and `GET /feeds` for what each shows). It answers
**HTTP 503** when the process job has not succeeded for 6 hours, so any uptime checker can watch it.

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/health      # 200 healthy, 503 stale
```

`opp sources` shows the same per source with its stored records. The worker logs one line per source run, per processing run
(`dropped N items: {...}`, `verdicts: {...}`) and per backup; `-v` adds every HTTP request. Budget about 30 minutes a week of
upkeep: drop sources that produced no positive labels in 60 days, and glance at `opp check` after a config change.

## Backups and restore

The nightly job writes `data/backups/opp-<date>.db` (a consistent copy made with `VACUUM INTO`) and keeps the newest 14. Copy one
off the machine now and then. `opp backup` makes one on demand.

To restore: stop the worker and API, replace `data/opp.db` with the backup (delete `opp.db-wal` and `opp.db-shm` next to it),
start them again. Only the **raw log and your labels** are irreplaceable: items, records-per-posting and vectors are rebuilt by
`opp process --all` and the next collect.

## Upgrading and migrations

The database is versioned (`PRAGMA user_version`, currently 3) and migrated automatically when it is opened, inside a
transaction. Migration 2 introduced native records and 3 re-keyed them; both cleared derived data (items, sightings) and left
labels, vectors and the raw log in place, so after an upgrade that says so, run `opp collect` for your sources and
`opp process --all`. A schema-version bump in a source (its `schema_version`) is recorded with every record.

Day to day:

| You changed | Run |
|---|---|
| the eligibility profile, a mapping, `profile.md`, `taxonomy.yaml` | `opp process --all` (rebuilds every item from the raw log, fetches nothing) |
| a source's parameters | `opp check`, then restart the worker |
| the engine or a plugin's code | restart the worker and API (rebuild the image if `opp/` or dependencies changed) |
| nothing, but you want fresh data now | `opp collect <source>` then `opp process` |

Renaming a pipeline.yaml entry's `name:` orphans the records stored under the old name; keep the old name (as the shipped config
does for `recurring` and `github_json`).

## Being a good citizen

Every request goes through one client: a User-Agent carrying your contact address, timeouts, retries with backoff (honouring
`Retry-After`), at least one second between requests to the same host. Each source's interval respects its published limits
(see its reference page). Items always link to the original posting, never republish listings, and credit sources that ask to
be credited (`terms` in the manifest). No source needs a headless browser by default; the solver is opt-in. Do not point
the engine at sites that forbid it or add LinkedIn or Indeed scraping: it is against their terms and gets blocked.

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `opp check` fails for one board | The board name changed or the company left the ATS. Check `boards-api.greenhouse.io/v1/boards/<name>/jobs` in a browser; remove or rename the entry. |
| A source is flagged in `/health` | Three empty or failed runs. `opp collect <name>` shows the error. For HTML sources the site probably changed layout or started blocking. |
| `check` reports `undeclared fields: ...` | The site added a field. Add it to the source's `schema.py` with a description, then `opp docs`. Nothing is lost meanwhile: unknown fields are stored. |
| An item is missing | `curl '/items?q=...&everything=true'`: it may be dismissed or expired. Otherwise the worker log line `dropped N items: {...}` says why items were dropped; lower `drop_no_sponsorship`, widen `levels` or `countries`, then `opp process --all`. |
| An item is `needs_visa` and shouldn't be | Open `/items/<id>`: `eligibility.reasons` says why. Usually `work_countries` does not list the country. |
| `/health` says `stale` (503) | The process job has not succeeded for 6 hours: the worker is not running, or processing fails. Check the worker log. |
| Everything is on the CPU | `/health` shows `device: cpu` when the GPU or the ML extra is missing; that is expected and harmless. |
| Browser cannot read the API | Add the page's origin to `cors_origins` and restart the API. |
| `config error: unknown source 'x'` | A typo in `use:`, or a plugin folder failed to load. `opp plugins` lists what loaded; the worker log shows import errors. |
| SIROP fails every run | FlareSolverr is not running or `solver:` is wrong, or Cloudflare changed its challenge. |
| After renaming a source the old data vanished | Records are stored under the entry's `name:`. Restore the old name. |

The original design document, with the reasoning behind each decision, is `docs/history/original-plan.md` (historical; parts of it are out of date).
