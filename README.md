# Scout

Scout finds opportunities (quant internships, competitions, scholarships, exchanges, research programmes, summer schools,
jobs) from many sources, cleans and merges them once, then lets any number of **feeds** (one per person and interest)
filter, check eligibility and rank them. It is self-hosted, uses no LLMs, and serves one local page and API.

```
sources/<name>/   ──► data/sources/<name>.db   each source: what it fetched, in its own shape
                         │  to_item()
                         ▼
scout (the core)  ──► data/scout.db            the corpus, then every feed's verdicts, scores and labels
                         ▼
                  the page and API on :8480    /feeds/<name>/items (JSON, calendar, Atom), /corpus, /sources
```

**Everything is a plugin.** Sources, connectors (how data is read), stages (processing steps) and formats (renderers) are
folders with the same shape. Drop a folder in and it works; take it out and nothing else notices. Plugins import only
`scout.core.sdk` and never each other, which `tests/test_boundaries.py` enforces.

## Run it

```bash
cp .env.example .env                                              # your contact address (sent in the User-Agent)
docker compose up -d --build                                      # page and API on :8480, the worker, FlareSolverr
docker compose -f compose.yaml -f compose.gpu.yaml up -d --build  # the worker on an NVIDIA card
deploy/hostd/install.sh --contact you@example.org --gpu           # the same project as one hostd app
```

Or locally, without containers:

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"     # add ,ml for the models
.venv/bin/scout check                  # validate the config; every source must answer
.venv/bin/scout collect greenhouse     # one source into data/sources/greenhouse.db (--dry-run to preview)
.venv/bin/scout process                # the shared stages, then every feed
.venv/bin/scout serve                  # http://127.0.0.1:8480/ (API docs at /docs)
.venv/bin/scout run                    # the worker: every source on its timer, processing, training, backups
```

Configuration is `config/`: `pipeline.yaml` (which sources, stages and formats run), `feeds/` (what each feed wants),
`profiles/` (who each person is, for eligibility) and `domains.yaml` (the topic vocabulary).

## Use a feed

```bash
F=localhost:8480/feeds/quant-internships/items        # with auth: tokens, add the token from `scout feed token <name>`
curl "$F?kind=internship&due_within=30"
curl "$F?tag=eligible&q=market%20making"
curl -X POST "$F/<id>/label" -H 'content-type: application/json' -d '{"label": "applied"}'
# calendar: $F?format=ics&token=...   feed reader: $F?format=atom&token=...
```

Every item carries an eligibility verdict (`eligible`, `needs_visa`, `check_eligibility`) with reasons, judged against the
feed's profile, and a score with a `why` breakdown. Labels (`up`, `down`, `saved`, `applied`, `dismissed`) teach that feed's
ranker and never change another feed.

## Write a source

```
sources/himalayas/
  plugin.yaml     what it is: connector: json_api, schedule, fixtures
  schema.py       Record: every field the site sends; also the columns of data/sources/himalayas.db
  plugin.py       how to read it and what a record means
  fixtures/ tests/
```

```python
from scout.core.sdk import Item, Reader, Source, from_timestamp, source

@source("himalayas")
class Himalayas(Source):
    Record = Record

    def reader(self) -> Reader:                       # the declared connector's tools arrive as self.connector
        return self.connector.JsonReader(API, params={"q": self.params.query}, items="jobs")

    def to_item(self, r: Record) -> Item:             # one native record -> the normalised Item
        return Item.new(url=r.guid, title=r.title, source="himalayas", org=r.companyName,
                        kind="job", deadline=from_timestamp(r.expiryDate))
```

`scout new-source my_board --connector json_api` scaffolds a folder that already passes the contract test.
`sqlite3 data/sources/himalayas.db 'select title, companyName from records'` shows what it fetched. Fixing a mapping and
running `scout process --all` rebuilds every item without fetching again.

## Learn more

The [documentation](docs/index.md) covers getting started, the architecture, the processing pipeline, eligibility, ranking,
feeds, configuration, writing plugins, operations and [hostd](docs/hostd.md), plus generated references for the
[API](docs/api.md), the [command line](docs/cli.md), the [data model](docs/schema.md) and every
[plugin](docs/reference/index.md). Read it as a site with `.venv/bin/pip install -e ".[docs]" && .venv/bin/mkdocs serve`.

```bash
.venv/bin/pytest                     # offline, about 30 seconds: tests/, plugins/*/*/tests, sources/*/tests
```

The original design, from when the project was called the Opportunity Engine, is kept in
[docs/history/original-plan.md](docs/history/original-plan.md).
