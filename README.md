# Opportunity Engine

A self-hosted engine that finds opportunities (quant internships, competitions,
scholarships, research programs, summer schools, remote jobs), ranks them, and
serves them through one local feed API. No LLMs, no UI, no push. The original
design is in [docs/history/original-plan.md](docs/history/original-plan.md).

**Documentation** lives in [`docs/`](docs/index.md): getting started, architecture, the
processing pipeline, eligibility and ranking explained, configuration, writing plugins,
operations, and generated references for the [API](docs/api.md), the
[command line](docs/cli.md), the [data model](docs/schema.md) and every
[plugin](docs/reference/index.md). Read it as a site:

```bash
.venv/bin/pip install -e ".[docs]" && .venv/bin/mkdocs serve      # http://127.0.0.1:8000
```

## Quick start (local)

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"     # add ,ml for the models
.venv/bin/opp check                  # validate config, confirm every source answers
.venv/bin/opp collect greenhouse     # or any source name; --dry-run to preview
.venv/bin/opp process                # run the stages over new raw records
.venv/bin/opp serve                  # http://127.0.0.1:8480/  (API docs at /docs)
.venv/bin/opp run                    # the worker: scheduler, sources, process, train, backup
```

Data goes to `./data` (`--data` or `$OPP_DATA`); config is read from
`config/pipeline.yaml` (`--config` or `$OPP_CONFIG`).

## Docker

```bash
cp .env.example .env                                   # contact address and secrets
docker compose up -d --build                           # page and API on :8480, worker, FlareSolverr
docker compose -f compose.yaml -f compose.gpu.yaml up -d --build   # the worker on an NVIDIA card
deploy/hostd/install.sh --contact you@example.org --gpu   # the same project as one hostd app
```

## Using a feed

Each feed (`config/feeds/<name>.yaml`) is served at `/feeds/<name>/items`. With `auth: tokens` (the default) send the
feed's token, from `opp feed token <name>`; with `auth: none` no token is needed.

```bash
F=localhost:8480/feeds/quant-internships/items
curl "$F?since=2026-10-24T06:00:00Z"
curl "$F?kind=internship&kind=competition&due_within=30"
curl "$F?q=market%20making&sort=deadline"
curl "$F?tag=eligible"                                     # nothing in the way
curl "$F?kind=internship&tag=needs_visa&not_tag=outside_region"   # Europe, needs sponsorship
curl -X POST "$F/<id>/label" -H 'content-type: application/json' -d '{"label": "applied"}'
curl -X POST localhost:8480/ingest -H 'content-type: application/json' \
     -d '{"url": "https://example.org/program", "title": "Some Program", "source": "watch:example"}'
# calendar: $F?format=ics&min_score=0.5&token=...   feed reader: ?format=atom
```

Every item in a feed carries an eligibility verdict (`eligible`, `needs_visa`, `check_eligibility`) as a tag and in
`eligibility.reasons`, judged against the feed's profile (`config/profiles/<name>.yaml`). Items the person clearly can't
apply to are dropped from that feed. The `for_you` tag marks programs aimed at their nationality or region, and
`outside_region` marks onsite items outside their region.

Labels: `up`, `down`, `saved`, `applied`, `dismissed`. Every score carries a `why` breakdown.

## Everything the engine knows (details API)

| Endpoint | Returns |
|---|---|
| `GET /feeds/{feed}/items/{id}` | every field of an item, the full score breakdown, every place that reported it **with that source's native record**, and the feed's labels |
| `GET /feeds/{feed}/items` | the feed, paged; filters `source=`, `kind=`, `topic=`, `tag=`, `not_tag=`, `q=`; `sort=score\|deadline\|newest`; `everything=true` includes dismissed and expired. `/corpus/items` is the same over every item, with no feed's opinion |
| `GET /sources` | every concrete source and every connector usable as one, configured or not, with its connector, status and stored-record counts |
| `GET /plugins` | connectors (and which sources use them), stages (what they read and write), formats |
| `GET /sources/{name}` | manifest, JSON Schema of its native records, each field with how often it is filled, instances and their health, an example record |
| `GET /sources/{name}/records` | the native records themselves, paged and searchable |
| `GET /schema` | the whole data model: the Item, every vocabulary (kinds, levels, verdicts, tags, eligibility keys), every source's record schema |

The same reference is generated as [docs/schema.md](docs/schema.md); each source's
fields are in its own `sources/<name>/README.md`. Interactive docs: `/docs`.

## Architecture: engine, plugins, sources

```
opp/                     the engine: Item, store, pipeline, scheduler, API, CLI, plugin contracts.
                         Knows no site, no format, no processing step.
plugins/
  connectors/<name>/     how data is read: json_api, rss, html_list, mailbox, curated_file, push
  stages/<name>/         processing: normalize, embed, dedup, extract, classify, eligibility, rank
  formats/<name>/        feed renderers: atom, ics
sources/<name>/          concrete providers only (real sites): greenhouse, lever, ashby, himalayas,
                         codeforces, clist, eurodesk, simplify_internships, sirop_search, sirop_feed
```

Dependencies only point inward, and `tests/test_boundaries.py` enforces it on every import:
`opp` imports no plugin or source, connectors, stages and formats import only `opp`, and a
source imports `opp` plus the one connector it declares.

**Every plugin folder has the same shape:** `plugin.yaml` (manifest), `plugin.py` (code),
`schema.py` (records, for sources and connectors), `fixtures/`, `tests/` and a `README.md`
generated by `opp docs`. `tests/test_plugin_contracts.py` checks every folder of every kind.

**A source is a thin layer over a connector.** It declares what the site provides (`schema.py`),
picks a Reader, and maps a record to an Item:

```python
@source("himalayas")
class Himalayas(Source):
    Record = Record                                            # what the site provides

    def reader(self):                                          # how it is read (connector)
        return self.connector.JsonReader(API, params={"q": self.params.query}, items="jobs",
                                         page_param="page", total_key="totalCount", max_pages=self.params.pages)

    def to_item(self, r: Record) -> Item: ...                  # what it means
```

Connectors also work on their own from `pipeline.yaml` (`use: rss` with `feeds: [...]`) for
ad-hoc feeds. Former names still work: `imap` = mailbox, `recurring` = curated_file,
`ingest` = push, `github_json` = simplify_internships.

Each source keeps its **native records** in its own database (`data/sources/<name>.db`), so a mapping fix is applied with
`opp process --all`, without fetching again.

```bash
opp sources                                    # sources and connectors: status, records, what they need
opp plugins                                    # connectors (and their users), stages (what they write), formats
opp new-source my_board --connector json_api   # or rss, html_list: a folder that passes its contract
opp new-plugin stage|format|connector <name>   # the same for the other kinds
opp docs [--check]                             # regenerate every README and docs/schema.md
opp check                                      # live: every source answers; reports schema drift
```

## Layout

| Path            | What                                                                |
| --------------- | ------------------------------------------------------------------- |
| `opp/core/`     | item, registry, manifests, feed framework, plugin contracts (Feed, Reader, Stage, Format), http, store, pipeline, scheduler, api, details, docs, vocab, scaffold |
| `opp/testing.py`| the testing kit shared by every test, inside plugins and sources too |
| `plugins/`      | connectors/, stages/, formats/: the reusable parts, one folder each |
| `sources/`      | concrete providers, one folder each                                 |
| `config/`       | pipeline.yaml, feeds/, profiles/, domains.yaml, recurring.yaml, kind_examples.yaml |
| `tests/`        | engine tests, plugin contracts, import boundaries                   |
| `docs/`         | generated data reference                                            |

## Pages behind Cloudflare (optional)

A source can load pages through [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr)
(`via: solver`): it opens the page in a real browser, waits out the Cloudflare challenge
and returns the HTML. Compose runs it as the `solver` service (`solver: http://solver:8191/v1`
in `pipeline.yaml`); describe the page with the
`html_list` source (CSS selectors). The `sirop_search` source uses it to read all public SIROP
projects daily (one browser session, about 20 seconds). For a local run without Compose, start the
container yourself and point at it: `OPP_SOLVER=http://127.0.0.1:8191/v1 opp collect sirop_search`.
It is slow, breaks whenever Cloudflare changes its
checks, and cannot solve CAPTCHAs, so use it for a few pages a day at most.

## Tests

```bash
.venv/bin/pytest                     # offline, a few seconds: tests/, plugins/*/*/tests, sources/*/tests
OPP_ML_TESTS=1 .venv/bin/pytest tests/test_ml.py   # needs the ml extra; downloads small models
```

`opp check` is the live smoke test; run it after any config change.
