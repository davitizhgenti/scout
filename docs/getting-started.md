# Getting started

## Requirements

- Python 3.11 or newer (3.12 in the Docker image).
- Nothing else for the core. The optional **ML extra** needs about 2 GB for PyTorch and models; a GPU speeds it up but is
  never required. [FlareSolverr](operations.md#flaresolverr-cloudflare-protected-pages) (a container) is only needed for
  the SIROP search.

## Install

```bash
git clone <this repository> opportunity && cd opportunity
python -m venv .venv
.venv/bin/pip install -e ".[dev]"          # core + test tools
.venv/bin/pip install -e ".[ml]" -c constraints.txt    # optional: embeddings, SetFit, GLiNER (pins torch < 2.15)
```

## First run

All commands read `config/pipeline.yaml` and keep data in `./data` (see the [command reference](cli.md)).

```bash
.venv/bin/opp sources            # what exists, what needs a key
.venv/bin/opp check              # validate the config; make one live request per source target
.venv/bin/opp collect greenhouse # fetch one source into the raw log
.venv/bin/opp process            # clean and merge raw records into the shared corpus, then update every feed
.venv/bin/opp serve              # the API on http://127.0.0.1:8080  (interactive docs at /docs)
```

`opp check` should end with `N/N checks passed`. Anything that fails tells you why (a changed board name, a missing key).
To fetch every source on a schedule instead of by hand, run the **worker**:

```bash
.venv/bin/opp run                # sources on their own timers, processing every 15 minutes, weekly training, nightly backup
```

Then look at the result. Run the API in open mode (`OPP_AUTH=none`, for one person on a private machine) and open the
[web page](page.md) in a browser:

```bash
OPP_AUTH=none .venv/bin/opp serve        # then browse to http://127.0.0.1:8080/
```

It lists every feed's opportunities, lets you [define your interests](interests.md) with a live preview, and shows what the server is
doing. Until you create a feed there is only the shared corpus (`curl 'http://127.0.0.1:8080/corpus/items?limit=5'`).
[`viewer/index.html`](operations.md#the-viewer) is a separate page that shows every source, every field and every record.

## Create a feed: tell it who you are and what you want

A **feed** is one reader's view of the shared corpus ([concepts](feeds.md)). Create one, edit it, and give it a token:

```bash
.venv/bin/opp feed new quant-internships --profile me    # config/feeds/quant-internships.yaml, config/profiles/me.yaml
$EDITOR config/profiles/me.yaml config/feeds/quant-internships.yaml
.venv/bin/opp check                                      # validates both
.venv/bin/opp process
.venv/bin/opp feed token quant-internships               # prints the token once; keep it
```

What to put in them (details in [Feeds and profiles](feeds.md) and [Configuration](configuration.md)):

1. **The profile**: your citizenship, the country you study in, your year, where you may work. This decides what is dropped
   and what is flagged. [How verdicts work](eligibility.md). Leave the profile out and the feed has no eligibility check.
2. **The feed's interests**: a few concrete sentences on what you are looking for, topics from `opp domains`, weighted
   keywords and favoured organisations, the kinds you want, and optionally which sources to read.
3. **`config/taxonomy.yaml`** and **`config/profile.md`**: the keyword tiers and the descriptive text used when a feed does
   not give its own.
4. **`config/recurring.yaml`**: annual programmes with no feed (scholarships, exchange routes). Entries without a URL or a
   firm deadline are shown as "to confirm" until you fill them in.
5. **`contact:`** in `pipeline.yaml` (or `OPP_CONTACT`): an address sent in the User-Agent to every site, so a webmaster
   can reach you instead of blocking you.

After changing a profile or feed the next processing run rebuilds that feed by itself. After changing a source mapping, apply
it to everything already collected without fetching again:

```bash
.venv/bin/opp process --all                # the corpus and every feed
.venv/bin/opp process --feed quant-internships --all    # just one feed
```

## Use a feed

Send the feed's token as a bearer token (on `GET`, `?token=` also works, for calendars and readers that cannot set headers):

```bash
TOKEN=opp_...                                    # from `opp feed token NAME`
FEED=http://127.0.0.1:8080/feeds/quant-internships

# What is new since this morning
curl -H "Authorization: Bearer $TOKEN" "$FEED/items?since=2026-11-06T06:00:00Z"

# Internships and competitions closing within 30 days
curl -H "Authorization: Bearer $TOKEN" "$FEED/items?kind=internship&kind=competition&due_within=30"

# Only what nothing stands in the way of, about quant finance
curl -H "Authorization: Bearer $TOKEN" "$FEED/items?tag=eligible&topic=finance.quant"

# Why is this item here, what exactly did each source say, and why is another one not here?
curl -H "Authorization: Bearer $TOKEN" "$FEED/items/<id>"
curl -H "Authorization: Bearer $TOKEN" "$FEED/explain/<id>"

# Tell the feed you applied (it learns from labels, and only this feed does)
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' -d '{"label": "applied"}' "$FEED/items/<id>/label"

# A calendar of deadlines: subscribe your calendar app to
#   http://<server>:8080/feeds/quant-internships/items?format=ics&min_score=0.5&token=<token>
```

For one person on one machine, `auth: none` in `pipeline.yaml` removes the tokens, and `/feed` and `/items` mean your
`default_feed`.

Every parameter and response is in the [API reference](api.md). Calendar and feed-reader subscriptions need an app that
fetches on the device (Apple Calendar, Thunderbird, ICSx5); Google Calendar fetches from Google's servers and cannot reach
a private address.

## Run it in Docker

```bash
cp .env.example .env                                       # contact address, secrets
docker compose up -d                                       # worker (GPU) + API on 127.0.0.1:8080
docker compose -f compose.yaml -f compose.cpu.yaml up -d   # no GPU / no NVIDIA toolkit
docker compose --profile solver up -d                      # also start FlareSolverr for SIROP
```

More in [Operations](operations.md).

## Run the tests

```bash
.venv/bin/pytest                                  # about 600 tests, offline, a few seconds
OPP_ML_TESTS=1 .venv/bin/pytest tests/test_ml.py  # real models; needs the ml extra and downloads them
```

`opp check` is the live smoke test; run it after any config change.
