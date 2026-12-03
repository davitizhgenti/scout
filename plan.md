
# Opportunity Engine — Plan

A self-hosted engine that finds opportunities for one person: quant internships, trading and programming competitions, scholarships, exchanges, research programs, summer schools and remote jobs. It ranks them and serves them through **one local feed API**.

- No chatbots, no LLMs.
- Small local ML models (embeddings, a few-shot classifier, an entity extractor, a logistic-regression ranker) only where they beat rules.
- No UI, no push notifications.

Target: Docker on a home server with a GTX 1050 Ti. Status: plan, October 2026.

---

## 1. Principles

1. **One feed.** Data leaves the engine through one endpoint, `/feed`. Calendars, feed readers, scripts and anything built later are clients of it. The engine never pushes.
2. **A tiny core that knows nothing specific.** No website, model or output format lives in the core.
3. **Three plugin kinds.** A *Source* brings items in, a *Stage* transforms them, a *Format* renders the feed.
4. **One file per plugin, one config entry to enable it.** Deleting the entry removes the plugin completely.
5. **Plugins never call each other.** They share only the `Item` schema and the store.
6. **Stages read fields, not other stages.** Removing a stage degrades results instead of breaking the run. Without `embed`, dedup uses SimHash only and ranking uses BM25.
7. **Collecting and processing are separate jobs.** Sources append raw records; processing handles whatever is new. Re-ranking everything after a model change is one command.
8. **ML is an extra, not a dependency.** `opp` runs on rules alone; `opp[ml]` adds the models.
9. **Rules decide what is eligible, models decide the order.** Hard filters and the recurring-deadline calendar are never overridden by a model.
10. **Fail small.** A plugin that crashes is logged and skipped; the run continues.

**Non-goals:** LLMs, chat interfaces, a web UI, push notifications, open-ended web crawling, multiple users.

---

## 2. Architecture

```
┌─ worker · opp run ───────────────────────────────────────────┐
│ schedule  sources ─► raw                                     │
│ process   raw ─► normalize ─► embed ─► dedup ─► extract      │
│           ─► classify ─► eligibility ─► rank ─► items        │
│ train     labels ─► rank.fit · classify.fit                  │
└──────────────────────────────────────────────────────────────┘
                               │
                SQLite (WAL) on the /data volume
                               │
┌─ api · opp serve ────────────────────────────────────────────┐
│ GET  /feed              ranked items · json · atom · ics     │
│ GET  /feed/{id}         item, sightings, score breakdown     │
│ POST /feed/{id}/label   feedback ─► labels                   │
│ POST /ingest            outside items ─► raw                 │
│ GET  /health            sources, jobs, models, device        │
└──────────────────────────────────────────────────────────────┘
        │ pull                                 ▲ push
  calendar · feed reader · curl        changedetection.io
```

Two containers share one SQLite database.

- **worker** runs the scheduler, the sources, the processing pipeline and the training job. It is the only container with the GPU and the ML libraries.
- **api** is a small CPU-only service that serves the feed and records feedback. It only ever writes labels and ingested raw items.

---

## 3. Core

| Module           | Responsibility                                                                                      | Size (est.) |
| ---------------- | --------------------------------------------------------------------------------------------------- | ----------- |
| `item.py`      | The `Item` schema and its stable ID                                                               | ~60 lines   |
| `registry.py`  | `@source`, `@stage`, `@format` decorators; entry-point discovery for external plugin packages | ~50         |
| `store.py`     | SQLite access, FTS5 search, migrations                                                              | ~200        |
| `pipeline.py`  | Reads `pipeline.yaml`, validates each plugin's params, runs sources and stages                    | ~120        |
| `scheduler.py` | APScheduler jobs: one per source, plus `process`, `train`, `backup`                           | ~60         |
| `api.py`       | The feed API (FastAPI)                                                                              | ~150        |
| `cli.py`       | `opp run · serve · collect · process · train · check`                                        | ~80         |

About 700 lines in total. FastAPI is used because plugin params are already pydantic models, and it documents the API at `/docs` for free.

### The Item

```python
@dataclass
class Item:
    id: str                       # sha1 of the canonical URL
    url: str
    title: str
    source: str                   # e.g. "greenhouse:optiverus"
    org: str | None = None
    kind: str | None = None       # job | internship | competition | scholarship |
                                  # exchange | summer_school | research | event
    description: str = ""
    location: str | None = None
    country: str | None = None    # ISO code
    remote: bool | None = None
    deadline: date | None = None
    starts: date | None = None
    level: list[str] = field(default_factory=list)    # bachelor | master | phd | any
    eligibility: dict = field(default_factory=dict)   # citizenship, year_min, ...
    tags: list[str] = field(default_factory=list)
    score: float | None = None
    why: dict = field(default_factory=dict)           # score components and features
    explore: bool = False
    status: str = "new"           # new | saved | applied | dismissed
    first_seen: datetime | None = None
    last_seen: datetime | None = None
```

---

## 4. Plugins

> **Revised again (November 2026): engine, plugins, sources.** `opp/` is only the engine.
> Reusable parts live in `plugins/connectors|stages|formats/<name>/`; `sources/` holds concrete
> providers only, each a thin layer over a connector's Reader. Every plugin folder has the same
> shape (`plugin.yaml`, `plugin.py`, tests, generated README), one contract test covers every
> kind, and an import-boundary test keeps dependencies pointing inward. See README "Architecture".
>
> **Revised (November 2026): source folders.** Each source is now a self-contained folder
> `sources/<name>/` (manifest `source.yaml`, native `Record` schema in `schema.py`, the `Feed` in
> `source.py`, recorded fixtures, tests, a generated README) loaded by path from `plugins_dir`. A
> `Feed` yields *native records*; `to_item()` maps each one to the `Item`. The raw log stores the
> native record and `source_records` keeps the latest one per posting, so `opp process --all`
> re-applies a changed mapping without fetching, and the API can return what each source actually
> sent. One contract test checks every folder. Stages and formats keep the one-file model below.

### Contracts

```python
class Source:
    Params: type[BaseModel]
    def fetch(self, ctx) -> Iterable[Item]: ...

class Stage:
    Params: type[BaseModel]
    def run(self, items: list[Item], ctx) -> list[Item]: ...
    def fit(self, ctx) -> None: ...          # optional, for stages that learn

class Format:
    media_type: str
    def render(self, items: list[Item]) -> str: ...
```

A filter is a stage that returns fewer items, an enricher fills fields, and the ranker sets `score`. Any stage with `fit()` is retrained by the weekly `train` job.

`ctx` is the only thing a plugin receives from the core:

- `ctx.http`: a shared HTTP client with a contact User-Agent, timeouts, retries and a per-host delay
- `ctx.store`: read access to existing items (for dedup) and labels (for training)
- `ctx.device`: `cuda` or `cpu`
- `ctx.log`

### Example: a complete source plugin

```python
GH = "https://boards-api.greenhouse.io/v1/boards"

@source("greenhouse")
class Greenhouse(Source):
    class Params(BaseModel):
        boards: list[str]

    def __init__(self, params: Params):
        self.params = params

    def fetch(self, ctx):
        for board in self.params.boards:
            jobs = ctx.http.get(f"{GH}/{board}/jobs", params={"content": "true"}).json()["jobs"]
            for job in jobs:
                yield Item.new(url=job["absolute_url"], title=job["title"],
                               source=f"greenhouse:{board}", org=board, kind="job",
                               location=job["location"]["name"],
                               description=job.get("content", ""))
```

External packages can add plugins by declaring an `opp.plugins` entry point; the registry discovers them at start-up.

---

## 5. The feed API

Base URL: `http://127.0.0.1:8080`

| Method | Path                 | Purpose                                                                                   |
| ------ | -------------------- | ----------------------------------------------------------------------------------------- |
| GET    | `/feed`            | Ranked items. JSON by default; `?format=atom` or `?format=ics` through Format plugins |
| GET    | `/feed/{id}`       | One item with every sighting and its full score breakdown                                 |
| POST   | `/feed/{id}/label` | Feedback: `up`, `down`, `saved`, `applied`, `dismissed`                         |
| POST   | `/ingest`          | Push raw items in from outside (page watchers, scripts, manual adds)                      |
| GET    | `/health`          | Per-source last success and item counts, job status, live model, device                   |
| GET    | `/items/{id}`      | Everything about one item, each sighting with its source's native record (`/feed/{id}` alias) |
| GET    | `/items`           | Paged list with `source=`, `tag=`, `everything=` filters and `sort=newest`               |
| GET    | `/sources`, `/sources/{name}` | Every source; one source's manifest, record JSON Schema, field fill rates, health |
| GET    | `/sources/{name}/records` | The latest native records, paged and searchable                                    |
| GET    | `/schema`          | The Item schema, every vocabulary and every source's record schema                      |

### `/feed` query parameters

| Param          | Example                              | Meaning                                  |
| -------------- | ------------------------------------ | ---------------------------------------- |
| `kind`       | `kind=internship&kind=competition` | Filter by kind (repeatable)              |
| `min_score`  | `0.6`                              | Score threshold                          |
| `due_within` | `30`                               | Deadline within N days                   |
| `since`      | `2026-10-24T00:00:00Z`             | Only items first seen after this time    |
| `status`     | `saved`                            | Default: everything except `dismissed` |
| `q`          | `market making`                    | Full-text search (SQLite FTS5)           |
| `sort`       | `deadline`                         | `score` (default) or `deadline`      |
| `limit`      | `50`                               | Default 50, max 500                      |
| `format`     | `ics`                              | `json` (built in), `atom`, `ics`   |

Expired items are left out unless `status` is given.

### Response

```json
{
  "generated_at": "2026-10-24T12:00:00Z",
  "count": 1,
  "items": [{
    "id": "3f2a9c",
    "title": "Quantitative Trader Intern 2027",
    "org": "flowtraders",
    "kind": "internship",
    "url": "https://job-boards.greenhouse.io/flowtraders/jobs/...",
    "deadline": null,
    "location": "Amsterdam",
    "remote": false,
    "tags": ["quant", "trading"],
    "score": 0.73,
    "why": {"relevance": 0.31, "taxonomy": 0.22, "urgency": 0.02, "kind": 0.08, "trust": 0.10},
    "explore": false,
    "sources": ["greenhouse:flowtraders"],
    "status": "new",
    "first_seen": "2026-10-24T06:37:00Z"
  }]
}
```

`why` explains every score, so the ranking is never a black box.

### Using it

```bash
# What's new since this morning
curl 'localhost:8080/feed?since=2026-10-24T06:00:00Z'

# Internships and competitions closing within 30 days
curl 'localhost:8080/feed?kind=internship&kind=competition&due_within=30'

# Record that you applied
curl -X POST localhost:8080/feed/3f2a9c/label \
     -H 'content-type: application/json' -d '{"label": "applied"}'

# Calendar subscription URL
#   http://<server>:8080/feed?format=ics&min_score=0.5
```

### Clients

Everything outside the engine is a client of the feed.

- **Calendar:** subscribe to `?format=ics`. Each item with a deadline becomes an all-day event on that date. Apps that fetch on the device (Apple Calendar, Thunderbird, ICSx⁵ on Android) can reach a private server. Google Calendar fetches subscriptions from Google's servers, so it can't.
- **Feed reader:** subscribe to `?format=atom`. Entries link to the original posting, which also satisfies the job boards' link-back terms.
- **Terminal:** `curl ... | jq`.
- **Email digest, if wanted later:** a 20-line script on cron that reads `/feed` and sends mail. It stays outside the engine.

---

## 6. Configuration

Everything about the running system lives in `config/`:

| File                   | Purpose                                                                                         |
| ---------------------- | ----------------------------------------------------------------------------------------------- |
| `pipeline.yaml`      | Which sources, stages, formats and jobs run, with their params                                  |
| `profile.md`         | CV bullets, goals, and descriptions of opportunities you want. Relevance is measured against it |
| `taxonomy.yaml`      | Weighted quant keywords and organisation priors                                                 |
| `recurring.yaml`     | Known annual deadlines (ESOP, SSRF, ...)                                                        |
| `kind_examples.yaml` | 10–20 example titles per kind, used to train the classifier                                    |

Secrets (IMAP app password, Kaggle token, CLIST key) live in `.env`.

### `pipeline.yaml`

This is the end-state config; each build phase adds its entries.

```yaml
device: auto                       # auto | cuda | cpu
profile: config/profile.md

sources:
  - use: greenhouse
    every: 6h
    boards: [janestreet, optiverus, imc, jumptrading, flowtraders, drweng,
             drwuniversityjobs, wehrtyou, fiveringsllc, xtxmarketstechnologies]
  - use: json_api
    name: himalayas
    every: 12h
    url: https://himalayas.app/jobs/api/search?q=quant
    items: jobs
    map: {title: title, org: companyName, url: applicationLink, description: description}
  - use: json_api
    name: remotive
    every: 12h                     # Remotive asks for at most 4 requests a day
    url: https://remotive.com/api/remote-jobs
    items: jobs
    map: {title: title, org: company_name, url: url, description: description}
  - use: json_api
    name: arbeitnow
    every: 12h
    url: https://www.arbeitnow.com/api/job-board-api
    items: data
    map: {title: title, org: company_name, url: url, description: description}
  - use: codeforces
    every: 24h
  - use: recurring
    file: config/recurring.yaml
  - use: imap
    every: 1h
    folder: opps

stages:
  - use: normalize
  - use: embed
    model: sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
  - use: dedup
    simhash_bits: 3
    cosine: 0.92                   # only used when vectors exist
  - use: extract
    model: urchade/gliner_multi-v2.1   # regex + dateparser run first
  - use: classify
    examples: config/kind_examples.yaml
  - use: eligibility
    citizenship: EU                # set yours
    levels: [bachelor, any]
    countries: [NL, CH, DE, GB, BG, AT, FR, IE, DK, SE, BE, LU]
    allow_remote: true
  - use: rank
    taxonomy: config/taxonomy.yaml
    model: auto                    # rules until a learned model is promoted
    explore: 3

formats: [atom, ics]

jobs:
  process: 15m
  train: "sun 03:00"
  backup: "04:00"
```

The `json_api` field mappings are starting points. Confirm each with `opp collect <name> --dry-run` before relying on it.

### `taxonomy.yaml`

```yaml
tiers:
  A:   # weight 3
    [quantitative trader, quant research, quantitative developer, trading intern,
     market making, derivatives, stochastic, options, insight day, spring week,
     trading academy, datathon, prosperity, estimathon]
  B:   # weight 2
    [data science, machine learning, probability, statistics, econometrics, "c++",
     time series, optimization, kaggle, codeforces, icpc, olympiad]
  C:   # weight 1
    [python, sql, finance, economics, research assistant, summer school, fellowship]
  negative:   # weight -3
    [sales, account executive, senior, staff, principal, "10+ years"]

orgs:   # +2 prior
  [Jane Street, Optiver, IMC, Jump Trading, Flow Traders, DRW, Hudson River Trading,
   Five Rings, XTX Markets, Citadel, SIG, ETH Zurich, EPFL, University of Zurich,
   Oxford, Cambridge, Imperial, LSE, Bocconi, TUM, Tilburg, Erasmus Rotterdam,
   University of Amsterdam, CERN, Max Planck]
```

---

## 7. Storage

One SQLite file in WAL mode on the `/data` volume.

```text
raw        (id, source, feed, schema_version, fetched_at, payload JSON, processed)
                                                                 append-only log of NATIVE records
source_records (item_source, key, url, feed, record JSON, ...)   latest native record per posting
items      (id, url, title, org, kind, description, location, country, remote,
            deadline, starts, level JSON, eligibility JSON, tags JSON, simhash,
            score, why JSON, explore, status, first_seen, last_seen)
sightings  (item_id, source, url, seen_at)                       one row per source that reported it
labels     (item_id, label, at)                                  append-only feedback
vectors    (item_id, model, vec BLOB)                            each item embedded once per model
runs       (job, started, finished, ok, count, error)            source and job health
items_fts  FTS5 over title, org, description                     search and BM25
```

`raw` is the log; `items` can always be rebuilt from it with `opp process --all`. At a few thousand items, comparing vectors by brute force in NumPy takes milliseconds, so there is no vector database.

---

## 8. Sources

### Phases 1–2

| Plugin               | Covers                                                                                         | Access                                                                                          | Notes                                                                                                                                                                |
| -------------------- | ---------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `greenhouse`       | Jane Street, Optiver, IMC, Jump, Flow Traders, DRW, HRT, Five Rings, XTX                       | Public Job Board API, no key                                                                    | No date filter, so `first_seen` is tracked locally. IMC may be on the EU host (`boards-api.eu.greenhouse.io`); `opp check` tries both                          |
| `lever`, `ashby` | Firms on those systems                                                                         | `api.lever.co/v0/postings/{slug}?mode=json`, `api.ashbyhq.com/posting-api/job-board/{slug}` | Same shape as `greenhouse`; add when a target firm uses them                                                                                                       |
| `json_api`         | Himalayas, Remotive, Arbeitnow, Jobicy, RemoteOK                                               | Public JSON APIs                                                                                | Config only. Remotive: at most 4 requests a day, jobs delayed 24h, link back and credit Remotive. RemoteOK: link back and credit. The feed always links to originals |
| `codeforces`       | Upcoming contests, including firm-sponsored rounds                                             | `codeforces.com/api/contest.list`, keep `phase == "BEFORE"`                                 | Official API                                                                                                                                                         |
| `recurring`        | ETH, EPFL, CERN and other annual programs                                                      | `config/recurring.yaml`                                                                       | Hand-maintained; the backbone for scholarships and research programs                                                                                                 |
| `imap`             | University mailing lists, career-centre newsletters, saved-search alerts (DAAD, Mastersportal) | IMAP via `imap_tools`, one dedicated folder, read-only                                        | Newsletters are split into items at headings and list items; each item's links become its URL                                                                        |
| `github_json`      | SimplifyJobs internship list                                                                   | Raw `listings.json` from the repo, filtered to the "Quantitative Finance" category            | Switch to the Summer 2027 repo when it appears                                                                                                                       |
| `kaggle`           | Competitions                                                                                   | Kaggle API with a token                                                                         |                                                                                                                                                                      |
| `clist`            | ~10 contest sites at once (AtCoder, CodeChef, LeetCode, ICPC, ...)                             | CLIST.by API with a free key                                                                    | Replaces one plugin per site                                                                                                                                         |

### Later

| Plugin                           | Covers                                                                | Notes                                                                          |
| -------------------------------- | --------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| `rss`                          | WordPress opportunity aggregators                                     | Low precision; low trust in `rank`                                           |
| `devpost`                      | Hackathons                                                            | Undocumented endpoint, may break; wrap defensively                             |
| `/ingest` + changedetection.io | Citadel and SIG student pages, IMC Prosperity, ETH/EPFL program pages | For pages with no API or feed                                                  |
| `jobspy`                       | LinkedIn, Indeed                                                      | Scraping, against those sites' terms and rate-limited. Weekly at most, if ever |

Nothing in the default setup needs a headless browser. Job boards' anti-bot defences are what killed JobFunnel (archived December 2025).

---

## 9. Stages

In pipeline order.

**normalize.** Canonical URL (lowercase host, strip tracking params and fragments), clean text from HTML, parse dates, map locations to country codes and a `remote` flag. Rules only.

**embed** *(ML, optional).* Encodes title, org and the start of the description with a sentence-transformer. The multilingual MiniLM handles Dutch, German and Bulgarian newsletters; `all-MiniLM-L6-v2` is the English-only alternative. Vectors are cached in `vectors`, so each item is embedded once.

**dedup.** The same call often appears on the official page, two aggregators and in your inbox.

1. Same canonical URL → same item.
2. SimHash (64-bit) over normalised title + org, Hamming distance ≤ 3 → same item.
3. If vectors exist: cosine ≥ 0.92 with an existing item from the same org or with a close deadline → same item.

A merge keeps the earliest `first_seen`, adds a `sightings` row, prefers fields from the official domain and fills gaps from the others.

**extract.** Fills `deadline`, `starts`, `level` and `eligibility`.

1. Structured fields from the source, when present.
2. Regex around trigger words ("deadline", "apply by", "applications close", "until") plus `dateparser`, preferring future dates.
3. *(ML, optional)* GLiNER with labels such as "application deadline", "start date", "degree level", "nationality requirement". It runs only on items still missing a deadline, which keeps it cheap.

**classify.** Sets `kind`.

1. A source hint when it is unambiguous (Codeforces → competition).
2. *(ML, optional)* SetFit: a few-shot fine-tune of the embedding model on `kind_examples.yaml`. It handles titles like "Trading Academy" or "Prosperity" that keyword rules misfile.
3. Fallback: keyword rules on the title.

**eligibility.** Hard rules that drop items:

- deadline already passed
- level mismatch (PhD-only, postdoc, senior roles)
- citizenship or work-authorisation requirements you don't meet ("US citizens only", "security clearance")
- onsite outside the allowed countries, unless remote is allowed
- year-of-study minimums you don't meet

Items from `recurring` are only ever dropped for being expired.

**rank.** See section 10.

---

## 10. Ranking and learning

### Rules score (from day one)

```text
score = 0.35 · relevance   BM25 against profile.md; with embed, cosine to profile and liked items
      + 0.25 · taxonomy    weighted keyword hits from taxonomy.yaml, capped
      + 0.20 · urgency     1.0 ≤7 days · 0.7 ≤14 · 0.4 ≤30 · 0.2 ≤90 · 0.1 unknown
      + 0.10 · kind        scholarship 1.0 · research 0.9 · competition 0.8 · internship 0.8
                           · job 0.6 · event 0.5
      + 0.10 · trust       official domain or ATS 1.0 · aggregator 0.4 · +0.1 per extra sighting
```

Every component and the raw features behind it are stored in `why` from the first run, so the learned model has training data as soon as labels exist.

### Feedback before any model

Each `up` or `down` nudges the weights of that item's taxonomy terms and org by ±0.1, clipped to [−1, 1]. `up` items are also added to the relevance profile. This personalises the rules score in the first weeks.

### Learned score

- **Labels.** `applied`, `saved` and `up` are positives (weights 3, 2, 1). `down` and `dismissed` are negatives (weights 1, 0.5). Items with no feedback are not used.
- **Features.** Relevance, highest similarity to liked items, mean similarity to disliked items, taxonomy hits per tier, org prior, kind, source trust, number of sightings, days to deadline, remote and country flags.
- **Model.** Logistic regression (scikit-learn); its coefficients show what drives the ranking. Move to LightGBM at around 500 labels, if it passes the same test.
- **Promotion.** At 100+ labels with at least 20 of each class, the learned model runs in shadow next to the rules. The weekly `train` job compares both on the most recent 4 weeks of labels (time split, never random). It promotes the learned model only if its precision in the top 15 beats the rules by at least 0.05. `/health` shows which scorer is live and the numbers behind the decision.

### Exploration

`explore: 3` reserves three feed places for items the ranker is least sure about: probability near 0.5 once a model exists, mid-range rule scores before that. They are flagged `"explore": true`. Labelling them teaches the model fastest, and it stops the feed narrowing to one type of opportunity.

---

## 11. Deployment

### `compose.yaml`

```yaml
services:
  worker:
    build:
      context: .
      target: ml
      args:
        TORCH_INDEX: https://download.pytorch.org/whl/cu126
    command: opp run
    env_file: .env
    environment:
      TZ: Europe/Sofia
      HF_HOME: /models
    volumes:
      - data:/data
      - models:/models
      - ./config:/config:ro
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: 1
              capabilities: [gpu]
    restart: unless-stopped

  api:
    build:
      context: .
      target: core
    command: opp serve
    environment:
      TZ: Europe/Sofia
    volumes:
      - data:/data
      - ./config:/config:ro
    ports:
      - "127.0.0.1:8080:8080"
    restart: unless-stopped

  changedetection:                 # optional: docker compose --profile watch up
    image: ghcr.io/dgtlmoon/changedetection.io
    profiles: [watch]
    volumes:
      - cd-data:/datastore
    restart: unless-stopped

volumes:
  data:
  models:
  cd-data:
```

### `Dockerfile`

```dockerfile
FROM python:3.12-slim AS core
WORKDIR /app
COPY . .
RUN pip install --no-cache-dir .

FROM core AS ml
ARG TORCH_INDEX=https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir "torch<2.15" --index-url "$TORCH_INDEX" \
 && pip install --no-cache-dir ".[ml]" -c constraints.txt
```

`constraints.txt` pins `torch<2.15`, so installing the ML libraries can never pull in a newer torch. The `api` image never contains torch.

### GPU (GTX 1050 Ti)

- Pascal, compute capability 6.1, 4 GB. Enough for all three models at once in fp32. Pascal has no tensor cores and slow fp16, so fp32 it is.
- PyTorch's CUDA 12.8+ wheels no longer support this card; the cu126 wheels do. PyTorch 2.15 stops publishing cu126, so **2.14 is the last version for this card**.
- Host needs the NVIDIA driver from branch R580 (the last branch for Pascal) and the NVIDIA Container Toolkit.
- `device: auto` falls back to CPU, so the GPU is a speedup, not a requirement. Replacing the card means changing one build argument.

### Access

The API binds to `127.0.0.1`. Reach it from other devices over Tailscale or WireGuard rather than opening a port. A private feed also means you never republish listings, which some job-board APIs forbid.

---

## 12. Repository layout

```text
opportunity-engine/
├── opp/
│   ├── core/       item.py  registry.py  manifest.py  feed.py  plugin.py  store.py  pipeline.py
│   │               scheduler.py  api.py  details.py  docs.py  vocab.py  scaffold.py  http.py  text.py
│   ├── testing.py  the testing kit shared by every test
│   └── cli.py
├── plugins/
│   ├── connectors/ json_api  rss  html_list  mailbox  curated_file  push
│   ├── stages/     normalize  embed  dedup  extract  classify  eligibility  rank
│   └── formats/    atom  ics
├── sources/        greenhouse  lever  ashby  himalayas  codeforces  clist  eurodesk
│                   simplify_internships  sirop_search  sirop_feed
│   (every folder:  plugin.yaml  plugin.py  [schema.py  fixtures/]  tests/  README.md)
├── docs/           schema.md, generated by `opp docs`
├── config/         pipeline.yaml  profile.md  taxonomy.yaml  recurring.yaml  kind_examples.yaml
├── tests/          engine tests and the source contract test
├── Dockerfile
├── compose.yaml
├── pyproject.toml
├── constraints.txt
└── .env.example
```

### CLI

| Command                              | Does                                                                           |
| ------------------------------------ | ------------------------------------------------------------------------------ |
| `opp run`                          | Start the worker (scheduler and jobs)                                          |
| `opp serve`                        | Start the API                                                                  |
| `opp collect <source> [--dry-run]` | Run one source now; `--dry-run` prints normalised items without storing them |
| `opp process [--all]`              | Process new raw records; `--all` rebuilds every item from the log            |
| `opp train`                        | Run every `fit()` now and report the promotion decision                      |
| `opp check`                        | Validate the config, confirm every source returns records, report schema drift  |
| `opp sources`                      | List sources and connectors: connector, configured instances, records, needs     |
| `opp plugins`                      | List connectors (and their users), stages (reads/writes), formats                |
| `opp docs [--check]`               | Regenerate source READMEs and `docs/schema.md`; `--check` fails when stale       |
| `opp new-source <name> [--connector]` | Scaffold a source on json_api, rss or html_list that passes its contract     |
| `opp new-plugin <kind> <name>`     | Scaffold a stage, format or connector folder that passes its contract           |

### Dependencies

- **core:** httpx, pydantic, pyyaml, apscheduler 3.x, fastapi, uvicorn, feedparser, dateparser, selectolax, imap-tools, rank-bm25, numpy
- **ml (extra):** torch < 2.15, sentence-transformers, setfit, gliner, scikit-learn
- **later:** lightgbm

Atom and ICS are written with the standard library; both are plain-text formats.

---

## 13. Build phases

| Phase                | When                                  | Build                                                                                                                                                                                                                                                                                               | Done when                                                                                                                                    |
| -------------------- | ------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| 0. Seed              | Now, ~1 hour                          | `recurring.yaml`, `profile.md`, `taxonomy.yaml`, `kind_examples.yaml`                                                                                                                                                                                                                       | ESOP and SSRF are in `recurring.yaml` with official URLs                                                                                   |
| 1. Skeleton          | Weekend 1                             | Core, CLI, store, API (`/feed` as JSON and ICS, `/feed/{id}/label`, `/health`). Sources: `greenhouse`, `json_api`, `codeforces`, `recurring`. Stages: `normalize`, `dedup` (URL + SimHash), `extract` (regex), `eligibility`, `rank` (rules, exploration). CPU-only compose | `docker compose up`, then `curl /feed` returns ranked items from at least 5 sources, and `opp check` passes for every Greenhouse board |
| 2. Inbox and breadth | Weekend 2                             | `imap`, `github_json`, `kaggle`, `clist`; `atom`; `/ingest`; backups; adaptive polling                                                                                                                                                                                                  | A university newsletter in the `opps` folder appears as separate items with deadlines                                                      |
| 3. Models            | Weekend 3                             | `ml` image on the GPU; `embed`, cosine dedup, GLiNER in `extract`, SetFit in `classify`                                                                                                                                                                                                     | `/health` shows `device: cuda`, and everything still runs with the GPU removed                                                           |
| 4. Learning          | After ~100 labels (3–5 weeks of use) | Learned ranker in shadow, promotion gate                                                                                                                                                                                                                                                            | The learned model is promoted on top-15 precision, or the rules stay with the numbers showing why                                            |
| 5. Watches           | When needed                           | changedetection.io profile; watches for Citadel and SIG student pages, IMC Prosperity, ETH/EPFL program pages                                                                                                                                                                                       | A watched page change arrives as a feed item                                                                                                 |

---

## 14. Operations

- **Health.** Every job writes to `runs`. A source that returns nothing three runs in a row is flagged in `/health`. `/health` returns 503 if the process job hasn't succeeded in 6 hours, so any outside uptime checker can watch it.
- **Polling.** Fixed intervals per source by default. With `every: auto`, the worker estimates how often a source actually produces new items and sets its interval between `min` and `max` bounds.
- **Backups.** Nightly `VACUUM INTO '/data/backups/opp-<date>.db'`, keep 14, copy one off the server.
- **Politeness.** One shared HTTP client: a User-Agent with a contact address, timeouts, retries with backoff, and at least 1 second between requests to the same host. Every source's interval respects its published limits.
- **Secrets.** In `.env`, never committed. IMAP uses an app password, reads one folder, and never marks mail as read.
- **Tests.** Each source has a recorded fixture, so `pytest` runs offline. `opp check` is the live smoke test; run it after any config change.

---

## 15. Seed data

### `recurring.yaml`

```yaml
- title: ETH Excellence Scholarship & Opportunity Programme (ESOP)
  org: ETH Zurich
  kind: scholarship
  url: https://ethz.ch/students/en/studies/financial/scholarships/excellencescholarship.html
  opens: 2026-11-01
  deadline: 2026-11-30             # closes 11:59 CET; confirm on the page
  note: >
    For Master's study starting autumn 2027. Apply only in your first Master's
    application window. Needs a top-10% Bachelor's record and a thesis
    pre-proposal, submitted through eApply.

- title: ETH Student Summer Research Fellowship (D-INFK)
  org: ETH Zurich
  kind: research
  url: https://inf.ethz.ch/studies/summer-research-fellowship.html
  expected: Nov to mid-Dec 2026    # the 2025 cycle ran Nov 1 to Dec 16, via SiROP
  note: >
    July to August, open to non-ETH students worldwide. Check the minimum
    years of study and graduation-year rules.

- title: Summer@EPFL
  org: EPFL
  kind: research
  url:                             # add the official page
  expected: winter                 # confirm dates

- title: CERN Summer Student Programme
  org: CERN
  kind: research
  url:                             # add the official page
  expected: winter                 # confirm dates
```

Entries with `expected` but no `deadline`, or with no URL, appear in the feed flagged "to confirm" until you fill them in.

### Quant boards

The ten Greenhouse tokens in `pipeline.yaml` come from public board URLs found during research but were not tested against the API. `opp check` confirms each one in phase 1. Citadel, Citadel Securities and SIG run custom career sites, so they are page watches (phase 5) until a structured source turns up.

### Profile

`profile.md` should hold your CV bullets, the programs you're aiming at (e.g. ETH MSc Quantitative Finance and the SSRF research areas you'd apply to), and 10–20 descriptions of opportunities you would definitely apply to. These are the example documents relevance is measured against.

---

## 16. Risks

| Risk                          | Mitigation                                                                                                    |
| ----------------------------- | ------------------------------------------------------------------------------------------------------------- |
| Sites block bots              | APIs, feeds and email first; HTML only through page watches, at low frequency; no headless browser by default |
| Endpoints change shape        | One plugin per source, recorded fixtures, `opp check`, empty-run flags in `/health`                       |
| Aggregators carry stale dates | Dedup prefers the official domain; items seen only on aggregators get low trust                               |
| PyTorch drops Pascal          | Pinned to `torch<2.15` with cu126; CPU fallback through `device: auto`                                    |
| Too many items                | Hard eligibility rules first; the feed defaults to score order with a sensible `limit`                      |
| Credentials leak              | `.env` only, app passwords, API bound to localhost                                                          |
| Maintenance load              | Budget ~30 minutes a week; remove sources that produced no positive labels in 60 days                         |

---

## 17. Open decisions

- Your citizenship and the country list for `eligibility`.
- Server CPU and RAM. Plan on 1–2 GB of RAM for the worker with models loaded.
- Which calendar app subscribes to the ICS feed (it decides whether a private URL works).
- Whether to add an email digest client later.

---

## References

- Greenhouse Job Board API: https://docs.greenhouse.io/job-board.html
- Himalayas API: https://himalayas.app/api
- Kaggle CLI, competitions: https://github.com/Kaggle/kaggle-cli/blob/main/docs/competitions.md
- SimplifyJobs internships: https://github.com/SimplifyJobs/Summer2026-Internships
- ETH ESOP: https://ethz.ch/students/en/studies/financial/scholarships/excellencescholarship.html
- ETH SSRF: https://inf.ethz.ch/studies/summer-research-fellowship.html
- PyTorch CUDA 12.6 / Pascal notice: https://dev-discuss.pytorch.org/t/notice-cuda-12-6-wheels-will-no-longer-be-published-from-pytorch-2-15-drops-maxwell-pascal-volta/3432
- NVIDIA R580 as the last branch for Pascal: https://www.phoronix.com/news/NVIDIA-580-Linux-Driver-Last-HW
- JobFunnel archive notice: https://github.com/PaulMcInnis/JobFunnel
- Manku, Jain, Das Sarma, "Detecting near-duplicates for web crawling", WWW 2007: https://doi.org/10.1145/1242572.1242592
- Chakrabarti, van den Berg, Dom, "Focused crawling", 1999: https://research.ibm.com/publications/focused-crawling-a-new-approach-to-topic-specific-web-resource-discovery
