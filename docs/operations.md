# Operations

## What runs

One process does everything: `scout serve --worker` serves the page and the API and, in a background thread, runs
the worker. Or split them:

| Command | Does |
|---|---|
| `scout fetch` | one pass: each source whose interval has passed, then processing, then training, the backup and reminders if their time has come. What is due comes from the run history, so a systemd timer or cron can call it (`scout service print systemd`). |
| `scout run` | passes of `scout fetch` forever, sleeping until the next is due; rebuilds a feed within 30 seconds of its definition changing |
| `scout serve` | the page and the API; writes only labels, profile edits and pushed items |
| `scout serve --worker` | both in one process |

They share one SQLite database in WAL mode, so the page can read while the worker writes. A lock file
(`data/fetch.lock`) keeps two passes from overlapping.

## Docker Compose

Optional: the same single process in a container.

```bash
cp .env.example .env                                              # your contact address and any secrets
docker compose up -d --build                                      # the page, the API and the worker on port 8480
docker compose --profile solver up -d --build                     # plus FlareSolverr (set SCOUT_SOLVER=http://solver:8191/v1)
docker compose -f compose.yaml -f compose.gpu.yaml up -d --build  # the machine-learning stages on an NVIDIA card
```

| Service | Image | Notes |
|---|---|---|
| `scout` | `core` target (no PyTorch) by default; `SCOUT_TARGET=ml` or `compose.gpu.yaml` for the `ml` target | `scout serve --worker` on port **8480** (`SCOUT_PORT` changes the published port); health-checked on `/healthz`; `TZ` sets the job schedule's time zone |
| `solver` | FlareSolverr, only with `--profile solver` | reachable at `http://solver:8191/v1`; never published |

Volumes: `config` (seeded from the project's defaults on the first start, then yours: edit it with
`docker compose exec scout sh`, or mount a folder over `/config` instead), `personal` (your profile and feeds, where the
page saves), `data` (the core database, every source's database in `sources/`, backups) and `models`. The image carries
`plugins/` and `sources/`; rebuild (`docker compose build`) after changing them or the engine.

### The GPU (GTX 1050 Ti)

- A Pascal card (compute capability 6.1, 4 GB) is enough for all the models at once in fp32. Pascal has no tensor cores and
  slow fp16, so everything runs in fp32.
- PyTorch's CUDA 12.8+ wheels dropped this card; the cu126 wheels support it, and **2.14 is the last PyTorch with cu126**.
  `constraints.txt` pins `torch<2.15`, so installing the ML extra can never pull in a newer one.
- The host needs the NVIDIA driver from branch R580 (the last for Pascal) and the NVIDIA Container Toolkit.
- `device: auto` falls back to CPU, so the GPU is a speed-up, not a requirement. `/health` reports the device in use.
  Replacing the card means changing one build argument (`TORCH_INDEX`).

### Access

`scout serve` binds to `127.0.0.1`. Reach it from your other devices over [Tailscale](https://tailscale.com) rather than
opening a port: `tailscale serve --bg 8480` gives it an HTTPS address (`https://<machine>.ts.net`) that only your devices
can open, and HTTPS is what lets a phone install the page as an app. Use Tailscale Funnel (public) only with
`auth: tokens`. A private page also means you never republish listings, which some job-board APIs forbid.

With feeds defined and `auth: tokens` (the default), every call but `/health` needs a bearer token, and a feed's token sees only
that feed ([Access](feeds.md#access)). That separates readers who share one installation; it is not protection against the
internet, so keep the port off it.

Tokens are issued from the command line and printed once; only a hash is stored:

```bash
scout feed token quant-internships     # a feed's token (in Docker: docker compose exec scout scout feed token ...)
scout feed token --admin               # the operator's: the page (/login?token=...), every feed, and /ingest
```

Goals and delivery are easiest to change on the page's Profile screen, which saves to `personal/`; files work too, and
the worker picks a change up within a minute.

## FlareSolverr: Cloudflare-protected pages

SIROP's search sits behind a Cloudflare challenge. [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) is a proxy that
opens the page in a real browser, waits out the challenge and returns the HTML. It is **opt-in per source** (`via: solver`, or a
source that declares `requires_solver`) and used by no other source.

- Compose starts it as the `solver` service. For a local run without compose, start the container yourself and set `solver:`
  (or `$SCOUT_SOLVER`, e.g. `http://localhost:8191/v1`).
- It is slow (seconds per page, about two minutes for the whole SIROP run) and breaks whenever Cloudflare changes its checks. It
  cannot solve CAPTCHAs. Keep it to a few pages a day.
- Stateful sites are read in one browser session (`PageLoader.session()`), which is destroyed afterwards even on errors.
- Only use it where the site's `robots.txt` allows it; SIROP allows search use.

If a solver source starts failing, `/health` flags it after three empty or failed runs and everything else keeps working.

## Page watches and pushing items

For pages with no API or feed (a firm's student page, a competition page), run a page watcher such as
[changedetection.io](https://github.com/dgtlmoon/changedetection.io) and have it send a JSON webhook to `POST /ingest` when a page changes; the body must match the
[ingest schema](api.md#post-ingest). A script can do the same:

```bash
curl -X POST http://127.0.0.1:8480/ingest -H 'content-type: application/json' \
     -d '{"url": "https://example.org/program", "title": "Some Program", "source": "watch:example"}'
```

Pushed items are stored as native records of the [push connector](reference/connectors/push.md) and appear in the feed after the
next processing run (at most 15 minutes).

## Health and monitoring

`GET /health` (no token needed) returns, per source, the last success, the last count and error and whether it is **flagged**
(three runs in a row returned nothing or failed), plus each job's last run, the live scorer, the device and the number of
items. Each feed's own run is recorded as the job `feed:<name>` (see `scout feeds` and `GET /feeds` for what each shows). It answers
**HTTP 503** when the process job has not succeeded for 6 hours, so any uptime checker can watch it.

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8480/health      # 200 healthy, 503 stale
```

`scout sources` shows the same per source with its stored records. The worker logs one line per source run, per processing run
(`dropped N items: {...}`, `verdicts: {...}`) and per backup; `-v` adds every HTTP request. Budget about 30 minutes a week of
upkeep: drop sources that produced no positive labels in 60 days, and glance at `scout check` after a config change.

## Backups and restore

The nightly job writes `data/backups/<date>/` (a consistent copy of the core database and of every source's, made with
`VACUUM INTO`) and keeps the newest 14. Copy one off the machine now and then. `scout backup` makes one on demand.

To restore: stop the worker and API, replace `data/scout.db` and `data/sources/` with the backup's (delete any `-wal` and `-shm`
files next to them), start them again. Only the **sources' databases, your labels and `personal/`** are irreplaceable:
items, feeds and vectors are rebuilt by `scout process --all`. Back up `personal/` with the rest (it is a folder of YAML).

## Upgrading and migrations

The core database is versioned (`PRAGMA user_version`) and migrated automatically when it is opened, inside a transaction.
A database from before the current baseline (version 6) is rebuilt instead: your labels, tokens and settings are kept, and
the corpus and feeds come back from the sources' databases on the next `process`. A source's database follows its `schema.py` by
itself: when the fields change, its `records` table is rebuilt from its log. A schema-version bump in a source (its
`schema_version`) is recorded with every record.

Day to day:

| You changed | Run |
|---|---|
| a mapping, a stage parameter in `pipeline.yaml` | `scout process --all` (rebuilds every item from the sources' databases, fetches nothing) |
| a source's parameters | `scout check`, then restart the worker |
| the engine or a plugin's code | restart the worker and API (rebuild the image if `scout/` or dependencies changed) |
| nothing, but you want fresh data now | `scout collect <source>` then `scout process` |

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
| `scout check` fails for one board | The board name changed or the company left the ATS. Check `boards-api.greenhouse.io/v1/boards/<name>/jobs` in a browser; remove or rename the entry. |
| A source is flagged in `/health` | Three empty or failed runs. `scout collect <name>` shows the error. For HTML sources the site probably changed layout or started blocking. |
| `check` reports `undeclared fields: ...` | The site added a field. Add it to the source's `schema.py` with a description, then `scout docs`. Nothing is lost meanwhile: unknown fields are stored. |
| An item is missing | `curl '/feeds/<feed>/items?q=...&everything=true'`: it may be dismissed or expired; `/feeds/<feed>/explain/<id>` says whether the feed dropped it. Otherwise the worker log line `dropped N items: {...}` says why items were dropped; lower `drop_no_sponsorship`, widen `levels` or `countries`, then `scout process --all`. |
| An item is `needs_visa` and shouldn't be | Open `/feeds/<feed>/items/<id>`: `eligibility.reasons` says why. Usually `work_countries` does not list the country. |
| `/health` says `stale` (503) | The process job has not succeeded for 6 hours: the worker is not running, or processing fails. Check the worker log. |
| Everything is on the CPU | `/health` shows `device: cpu` when the GPU or the ML extra is missing; that is expected and harmless. |
| `config error: unknown source 'x'` | A typo in `use:`, or a plugin folder failed to load. `scout plugins` lists what loaded; the worker log shows import errors. |
| SIROP fails every run | FlareSolverr is not running or `solver:` is wrong, or Cloudflare changed its challenge. |
| After renaming a source the old data vanished | Records are stored under the entry's `name:`. Restore the old name. |

The original design document, with the reasoning behind each decision, is `docs/history/original-plan.md` (historical; parts of it are out of date).
