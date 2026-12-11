# Getting started

## Requirements

- Python 3.11 or newer (3.12 in the Docker image).
- Nothing else for the core. The optional **ML extra** needs about 2 GB for PyTorch and models; a GPU speeds it up but is
  never required. [FlareSolverr](operations.md#flaresolverr-cloudflare-protected-pages) (a container) is only needed for
  the SIROP search.

## Install

The quickest way, with [uv](https://docs.astral.sh/uv/) (it installs Python too):

```bash
uv tool install git+https://github.com/davitizhgenti/scout     # the plugins and default configuration come with it
scout init                    # copies the configuration to ~/.local/share/scout (or $SCOUT_HOME) and starts your profile
$EDITOR ~/.local/share/scout/personal/profiles/me.yaml   # who you are, your goals, how often you want suggestions
scout fetch                   # collect from every source, then rank: a few minutes the first time
scout serve --worker          # the page on http://127.0.0.1:8480/, kept up to date in the same process
```

To keep it running without a terminal, `scout service print systemd` (Linux) or `scout service print launchd` (macOS)
prints the units with this installation's paths filled in: a timer that runs `scout fetch` every 15 minutes and a service
for the page. Save them where the comments say.

**On your phone.** Keep the page private and reach it from anywhere with [Tailscale](https://tailscale.com): install it on
the machine and the phone, then `tailscale serve --bg 8480` on the machine. Open the `https://<machine>.ts.net` address
it prints and add the page to the home screen (iPhone: Share → Add to Home Screen; Android: the install prompt). HTTPS is
what lets a phone install it. For deadline reminders on the phone, see [notifiers](configuration.md#notifiers).

### From a checkout

To change the code, work from the repository instead:

```bash
git clone https://github.com/davitizhgenti/scout scout && cd scout
python -m venv .venv
.venv/bin/pip install -e ".[dev]"          # core + test tools
.venv/bin/pip install -e ".[ml]" -c constraints.txt    # optional: embeddings, SetFit, GLiNER (pins torch < 2.15)
```

## First run from a checkout

From the repository folder, commands read `config/pipeline.yaml` and keep data in `./data` (see the
[command reference](cli.md)).

```bash
.venv/bin/scout sources            # what exists, what needs a key
.venv/bin/scout check              # validate the config; make one live request per source target
.venv/bin/scout collect greenhouse # fetch one source into data/sources/greenhouse.db
.venv/bin/scout process            # clean and merge raw records into the shared corpus, then update every feed
.venv/bin/scout serve              # the API on http://127.0.0.1:8480  (interactive docs at /docs)
```

`scout check` should end with `N/N checks passed`. Anything that fails tells you why (a changed board name, a missing key).
To fetch every source on a schedule instead of by hand, run the **worker**:

```bash
.venv/bin/scout run                # passes of `scout fetch` forever: each source on its interval, processing, training, backups
```

Then look at the result. Run the API in open mode (`SCOUT_AUTH=none`, for one person on a private machine) and open the
[web page](page.md) in a browser:

```bash
SCOUT_AUTH=none .venv/bin/scout serve        # then browse to http://127.0.0.1:8480/
```

It shows this week's digest and your profile (goals, delivery, progress). Until you create a feed there is only the shared
corpus (`curl 'http://127.0.0.1:8480/corpus/items?limit=5'`).
`/sources/{name}/records` shows every record each source fetched.

## Create a feed: tell it who you are and what you want

A **feed** is one reader's view of the shared corpus ([concepts](feeds.md)). Create one, edit it, and give it a token:

```bash
.venv/bin/scout feed new quant-internships --profile me    # config/feeds/quant-internships.yaml, config/profiles/me.yaml
$EDITOR config/profiles/me.yaml config/feeds/quant-internships.yaml
.venv/bin/scout check                                      # validates both
.venv/bin/scout process
.venv/bin/scout feed token quant-internships               # prints the token once; keep it
```

What to put in them (details in [Feeds and profiles](feeds.md) and [Configuration](configuration.md)):

1. **The profile**: your citizenship, the country you study in, your year, where you may work. This decides what is dropped
   and what is flagged. [How verdicts work](eligibility.md). Leave the profile out and the feed has no eligibility check.
2. **The feed's interests**: a few concrete sentences on what you are looking for, topics from `scout domains`, weighted
   keywords and favoured organisations, the kinds you want, and optionally which sources to read.
3. **`config/recurring.yaml`**: annual programmes with no feed (scholarships, exchange routes). Entries without a URL or a
   firm deadline are shown as "to confirm" until you fill them in.
4. **`contact:`** in `pipeline.yaml` (or `SCOUT_CONTACT`): an address sent in the User-Agent to every site, so a webmaster
   can reach you instead of blocking you.

After changing a profile or feed the next processing run rebuilds that feed by itself. After changing a source mapping, apply
it to everything already collected without fetching again:

```bash
.venv/bin/scout process --all                # the corpus and every feed
.venv/bin/scout process --feed quant-internships --all    # just one feed
```

## Use a feed

Send the feed's token as a bearer token (on `GET`, `?token=` also works, for calendars and readers that cannot set headers):

```bash
TOKEN=scout_...                                    # from `scout feed token NAME`
FEED=http://127.0.0.1:8480/feeds/quant-internships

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
#   http://<server>:8480/feeds/quant-internships/items?format=ics&min_score=0.5&token=<token>
```

For one person on one machine, `auth: none` in `pipeline.yaml` removes the tokens.

Every parameter and response is in the [API reference](api.md). Calendar and feed-reader subscriptions need an app that
fetches on the device (Apple Calendar, Thunderbird, ICSx5); Google Calendar fetches from Google's servers and cannot reach
a private address.

## Run it in Docker

Docker is optional. One container runs everything (`scout serve --worker`):

```bash
cp .env.example .env                                       # contact address, secrets
docker compose up -d --build                               # the page and API on port 8480, with the worker inside
docker compose --profile solver up -d --build              # plus FlareSolverr (set SCOUT_SOLVER=http://solver:8191/v1)
docker compose -f compose.yaml -f compose.gpu.yaml up -d --build      # the machine-learning stages on an NVIDIA card
```

More in [Operations](operations.md).

## Run the tests

```bash
.venv/bin/pytest                                  # about 900 tests, offline, about a minute
SCOUT_ML_TESTS=1 .venv/bin/pytest tests/test_ml.py  # real models; needs the ml extra and downloads them
```

`scout check` is the live smoke test; run it after any config change.
