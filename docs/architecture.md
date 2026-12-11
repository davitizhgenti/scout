# Architecture

## Layers and the dependency rule

```
scout/                     the engine: Item, store, pipeline, scheduler, API, CLI, plugin contracts.
                         Knows no site, no format, no processing step.
plugins/
  connectors/<name>/     how data is read: json_api, rss, html_list, mailbox, curated_file, push
  stages/<name>/         processing: normalize, embed, dedup, extract, classify, topics (shared);
                         match, eligibility, rank (per feed)
  formats/<name>/        feed renderers: atom, ics
sources/<name>/          concrete providers only (real sites): greenhouse, lever, ashby, himalayas,
                         codeforces, clist, eurodesk, simplify_internships, sirop_search, sirop_feed
```

Dependencies point inward only, and `tests/test_boundaries.py` checks every import in the code:

| Layer | May import |
|---|---|
| `scout` | nothing from `plugins` or `sources` |
| sources, connectors, stages, formats | `scout.core.sdk` only, and never another plugin |

A source names its connector in `plugin.yaml`; the engine hands it that connector's tools (its `provides:`) as
`self.connector`, so `self.connector.JsonReader(...)` replaces an import.

This is what makes the system modular: deleting a source folder, swapping a stage or adding a format touches nothing else.
All plugins are found by path at start-up (`sources_dir` and `plugins_dir` in [pipeline.yaml](configuration.md)), so the
engine itself never changes when a plugin does.

## Shared corpus, per-feed views

The central idea: **fetching and cleaning is done once; judging is done per reader.**

- The **corpus** is every opportunity the engine knows, merged and described: title, organisation, dates, kind, degree
  levels, topics, and the facts its text states ("EU citizens only"). It is true for anyone, and it is built once however many
  feeds exist.
- A **feed** (see [Feeds and profiles](feeds.md)) is one reader's view: which items match their interests, the verdict against
  their profile, the score, what they saved or dismissed, the labels they gave and the model the ranker learned from them.
  It lives in its own rows and never touches the shared item.

So a second feed costs processing time, not fetching, and two feeds can disagree about the same item (needs a visa for one
person, plain eligible for another) without either being wrong.

## Two processes, one database

```
┌─ worker · scout run ───────────────────────────────────────────────────────┐
│ scheduler: one timer per source ─► collect ─► its own db (native records)│
│ process job (every 15 min):                                              │
│   corpus: log ─► to_item ─► normalize ─► embed ─► dedup ─► extract       │
│                 ─► classify ─► topics ─► items                           │
│   then, for each feed: match ─► eligibility ─► rank ─► feed_items        │
│ train job (weekly, per feed) · backup job (nightly)                      │
└──────────────────────────────────────────────────────────────────────────┘
                                │
                  SQLite (WAL) in data/scout.db
                                │
┌─ api · scout serve ────────────────────────────────────────────────────────┐
│ /  (the page)  /opportunities  /feeds  /feeds/{feed}/items  /explain     │
│ /corpus/items  /domains  /sources  /plugins  /schema  /health  /healthz  │
└──────────────────────────────────────────────────────────────────────────┘
      ▲ pull (bearer token per feed)           ▲ push (operator token)
 calendar · feed reader · page · curl      watchers · scripts
```

- The **worker** is the only process that fetches, processes and trains. It is the only one that needs the ML libraries
  and the GPU.
- The **API** is small and CPU-only. It reads everything, and writes only labels and items pushed to `/ingest`.
- Collecting and processing are **separate jobs**. Sources append raw records; processing handles whatever is new. Applying
  a changed mapping to everything is one command, `scout process --all`, and fetches nothing.

## How a source becomes items

A [source](plugins.md#writing-a-source) is a thin layer over a connector's *Reader*:

```python
@source("himalayas")
class Himalayas(Source):
    Record = Record                       # schema.py: every field the site provides, each described

    def reader(self):                     # how it is read: a connector
        return self.connector.JsonReader(API, params={"q": self.params.query}, items="jobs",
                                         page_param="page", total_key="totalCount", max_pages=self.params.pages)

    def to_item(self, r: Record) -> Item: # what it means: a pure mapping to the normalised Item
        ...
```

Reading produces **native records** (what the site sent, validated against the source's `Record`). The source's database stores
those, not the mapped items. At process time each native record is mapped with `to_item()` and sent through the stages. That
is why changing a mapping needs no new fetch, and why the API can show you exactly what each source said.

## Storage

SQLite files in WAL mode: **one per source**, holding what that source fetched in its own shape, and **one for the core**,
holding what the engine derives from them.

```
data/
  scout.db                  the core: corpus, feeds, labels, vectors, runs
  sources/
    greenhouse.db         everything greenhouse fetched
    sirop_feed.db         ...one file per configured source entry, plus ingest.db for pushed items
```

**A source's database** has two tables:

| Table | Holds |
|---|---|
| `log` | Every distinct version of every native record it fetched: `item_source` (the item source string), `key` (the URL, or `title:<title>` when there is none), `schema_version`, `payload` (JSON), `processed`. Identical records are stored once; seeing one again only refreshes `seen_at`. Fields a source declares *volatile* (a countdown, a feed's generation time) do not make a record new. |
| `records` | The **latest** record of each posting, with **one column per top-level field of the source's `schema.py`** (plus `_source`, `_key`, `_url`, `_first_seen`, `_last_seen`, `_version` and the whole record as `_record`). Any SQLite tool can query it: `sqlite3 data/sources/greenhouse.db 'select title, board from records'`. When `schema.py` changes, the table is rebuilt from `log`. This is what `/sources/{name}/records` and an item's sightings show. |

**The core database:**

| Table | Holds |
|---|---|
| `items` | The **corpus**: processed, merged items with their `topics` and a revision number (`rev`) that rises whenever one changes. Holds no feed's opinion. Rebuilt from the sources' databases by `scout process --all`. |
| `feeds` | One row per feed: its definition, a fingerprint of everything that decides what it shows, its token hash, and a cursor (the revision it has processed up to). Synced from `config/feeds`. |
| `feed_items` | One row per item **per feed**: verdict, reasons, the tags the feed added, score and breakdown, the goals it serves, its position and digest slot, explore flag, status. A rejected item keeps a row with the verdict `dropped` and the reason. |
| `digests` | One row per digest issue: its scope (`feed:<name>` or `profile:<name>`), period, and when it was finished. |
| `impressions` | What each digest showed: item, feed, position, slot, the odds an exploration pick was chosen with, its score, and when. Items shown and never answered teach the ranker. |
| `checkins` | Your monthly answer to "did Scout help you make progress?". |
| `notices` | Deadline reminders already sent, so each goes out once. |
| `plans` | The [paths](plans.md) you follow, per goal: the step-to-item choices, and which path a replanned one replaced. |
| `sightings` | One row per source that reported an item (`item_id`, `source`, `url`, `record_key`). `record_key` is the `key` of its record in that source's database. |
| `labels` | Feedback, append-only, **per feed**. Item ids are stable, so labels survive a rebuild. |
| `vectors` | Embeddings, one per item and model, plus one set per feed for its interest text (only with the ML extra). |
| `runs` | One row per job run (`source:<name>`, `process`, `feed:<name>`, `train`, `backup`): start, finish, ok, counts, error. Drives `/health`. |
| `meta` | Small key-values: the device, each feed's live scorer, adaptive intervals. |
| `items_fts` | SQLite FTS5 index over title, organisation and description (the `q=` search, and BM25 relevance). |

The schema has one baseline (version 6). A database from before it is rebuilt when opened: the labels, tokens and settings
are kept, and the corpus comes back from the sources' databases on the next `process`.

The sources' databases and the labels are the irreplaceable parts; everything else, the corpus and every feed, can be
rebuilt. Removing a source means removing its folder (or its `pipeline.yaml` entry) and its file; nothing else refers to it.
Schema changes to the core are numbered migrations applied when it is opened. See
[Operations](operations.md#upgrading-and-migrations).

## Identity

- An **item id** is the first 12 hex characters of the SHA-1 of the canonical URL (lowercased host, tracking parameters
  and fragments stripped, query sorted). Items with no URL are identified by source and title instead.
- Two reports of the same opportunity are merged when they share a canonical URL, or have a near-identical title and
  organisation (SimHash), or very similar embeddings. [Details](pipeline.md#3-dedup-merge-the-same-opportunity).

## Failure behaviour

- A **source target** (one board, one feed) that fails is logged and skipped; the source fails only if every target does.
- A **stage** that raises is logged and skipped; the others still run.
- A **feed** that fails (an invalid override, say) is logged and skipped; the other feeds still run.
- A **raw record** that cannot be mapped is logged and skipped.
- A source that returns nothing, or errors, three runs in a row is **flagged** in [`/health`](api.md#operations).
- `/health` answers `503` when the process job has not succeeded for 6 hours, so any outside uptime checker can watch it.

## Politeness

All HTTP goes through one client (`scout/core/http.py`): a User-Agent with your contact address, timeouts, retries with
backoff on `429` and `5xx` (honouring `Retry-After`), and at least one second between requests to the same host. Each
source's refresh interval respects its published limits. The browser-based
[solver](operations.md#flaresolverr-cloudflare-protected-pages) is opt-in per source.

## Plugin kinds at a glance

| Kind | Lives in | One folder contains | Registered with | Contract |
|---|---|---|---|---|
| Source | `sources/<name>/` | `plugin.yaml`, `plugin.py`, `schema.py`, `fixtures/`, `tests/` | `@source` | `Feed`: `Record`, `reader()`, `to_item()` |
| Connector | `plugins/connectors/<name>/` | the same, plus `reader.py` | `@source` (the generic plugin) | a `Reader`: `targets()`, `read()` |
| Stage | `plugins/stages/<name>/` | `plugin.yaml` (with its `scope`), `plugin.py`, `tests/` | `@stage` | `Stage.run(items, ctx)`, optional `fit(ctx)` |
| Format | `plugins/formats/<name>/` | the same | `@format` | `Format.render(items)` |

How to write each is in [Writing plugins](plugins.md); the generated [plugin reference](reference/index.md) documents every
existing one.
