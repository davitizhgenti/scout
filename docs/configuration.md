# Configuration

Everything about the running system lives in `config/` and `.env`. Nothing about a website, a model or an output format is
in the engine's code.

| File | Purpose |
|---|---|
| [`pipeline.yaml`](#pipelineyaml) | which sources, stages, formats and jobs run, with their parameters, plus your eligibility profile |
| [`profile.md`](#profilemd) | your CV, goals and example opportunities; relevance is measured against it |
| [`taxonomy.yaml`](#taxonomyyaml) | weighted keywords and favoured organisations |
| [`recurring.yaml`](#recurringyaml) | annual programmes with no feed that you maintain by hand |
| [`kind_examples.yaml`](#kind_examplesyaml) | example titles per kind, for the kind classifier |
| [`.env`](#environment-and-secrets) | secrets and per-machine settings (never committed) |

**Validate after every change:** `opp check`. It rejects unknown keys, unknown plugins and invalid parameters with a message
naming the entry, then makes a live request per source.

## pipeline.yaml

### Top-level keys

| Key | Default | Meaning |
|---|---|---|
| `device` | `auto` | `auto` (use CUDA if available), `cuda` or `cpu`. Only matters for the ML stages. |
| `profile` | none | Path to `profile.md`, relative to the project root. |
| `contact` | `$OPP_CONTACT` | An address put in the User-Agent of every request, so a site can reach you. `$OPP_CONTACT` overrides it, so the address can be kept out of the file (a hostd secret, say). |
| `solver` | none | Address of a [FlareSolverr](operations.md#flaresolverr-cloudflare-protected-pages) instance, e.g. `http://flaresolverr:8191/v1`. Only sources that need it use it. `$OPP_SOLVER` overrides it. |
| `cors_origins` | `[]` | Web pages allowed to **read** the API from a browser, e.g. `["null"]` for [`viewer/index.html`](operations.md#the-viewer) opened from disk. Writes are never allowed from a browser. |
| `sources_dir` | `sources` | Folder of source plugins (`$OPP_SOURCES` overrides). Relative paths are from the project root. |
| `plugins_dir` | `plugins` | Folder holding `connectors/`, `stages/`, `formats/` (`$OPP_PLUGINS` overrides). |
| `feeds_dir` | `config/feeds` | One YAML file per feed: what a person or interest wants. `$OPP_FEEDS` overrides. |
| `profiles_dir` | `config/profiles` | One YAML file per person: the eligibility facts shared by their feeds. `$OPP_PROFILES` overrides. |
| `domains` | `config/domains.yaml` | The topic vocabulary feeds choose from. `$OPP_DOMAINS` overrides. |
| `auth` | `tokens` | `tokens`: every API call needs a bearer token; `none`: open, for one local user and the [web page](page.md). `$OPP_AUTH` overrides it. |
| `default_feed` | first feed | The feed that the old `/feed` and `/items` addresses serve under `auth: none`, and the owner of labels written before feeds existed. |
| `edit_interests` | `true` | Whether the [web page](feeds.md#from-the-web-page) may create, change and delete feeds and profiles. `false` makes interests read-only there (files only). With tokens enforced, only the operator token may edit. |
| `sources` | `[]` | The [sources](#sources) to run. |
| `stages` | `[]` | The [stages](#stages), in processing order. |
| `formats` | `[]` | The feed [formats](#formats) offered through `?format=`. |
| `jobs` | see [Jobs](#jobs) | Schedules for the process, train and backup jobs. |

Unknown top-level keys are an error.

### Sources

Each entry names a plugin with `use:` and gives its parameters next to it:

```yaml
sources:
  - use: greenhouse
    every: 6h
    boards: [janestreet, optiverus, imc]
  - use: curated_file        # a connector used directly
    name: recurring          # the instance name: shown in the API, stored with the records
    file: config/recurring.yaml
  - use: github_json         # a former name: still accepted (it is simplify_internships)
    every: auto
    min: 6h
    max: 48h
```

| Key | Meaning |
|---|---|
| `use` | The plugin: any name from [`opp sources`](cli.md#opp-sources), including connectors and former names. |
| `name` | Instance name; defaults to `use`. Required to run the same plugin twice (two RSS feeds, two JSON APIs). It is part of every item's `source` and of its stored records, so **renaming an entry orphans its stored data**. |
| `every` | Refresh interval: `90s`, `15m`, `6h`, `1d`, or `auto`. Default: the source's own `default_every` (shown in its [reference page](reference/index.md#sources)). |
| `min`, `max` | With `every: auto`: the bounds of the adaptive interval (defaults 1h and 24h). The worker shortens the interval by a third after a run that found something new and lengthens it by half after one that did not, within the bounds, and remembers it. |
| *anything else* | A parameter of the plugin. Each plugin's parameters, with defaults and meaning, are on its reference page; an unknown parameter is an error. |

Sources that need a key read it from the environment (`opp sources` shows what each needs). Respect each site's own limits: the
intervals chosen in the reference pages already do.

### Stages

Stages run in the order listed. The shipped order is the one the [pipeline](pipeline.md) describes:

```yaml
stages:
  - use: normalize
  - use: embed              # ML extra; does nothing when it is not installed
    model: sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
  - use: dedup
  - use: extract
    model: urchade/gliner_multi-v2.1
  - use: classify
    examples: config/kind_examples.yaml
  - use: eligibility
    citizenship: GE
    study_country: BG
    levels: [bachelor, any]
    year_of_study: 3
    graduation_year: 2028
    work_countries: [GE]
    drop_no_sponsorship: false
    exchanges: [erasmus, isep, bilateral]
  - use: rank
    explore: 3
```

Removing a stage line removes the stage completely. Parameters: [normalize](reference/stages/normalize.md),
[embed](reference/stages/embed.md), [dedup](reference/stages/dedup.md), [extract](reference/stages/extract.md),
[classify](reference/stages/classify.md), [eligibility](reference/stages/eligibility.md), [rank](reference/stages/rank.md).
The eligibility profile is explained in [Eligibility](eligibility.md).

!!! note "Country codes"
    Country lists take two-letter ISO codes. Quote `NO` (Norway): unquoted it is the YAML value *false*.

### Formats

```yaml
formats: [atom, ics]      # ?format=atom and ?format=ics on /feed (JSON is built in)
```

Give parameters by using the long form: `- use: ics` then `name: My deadlines`. See [atom](reference/formats/atom.md) and
[ics](reference/formats/ics.md).

### Jobs

```yaml
jobs:
  process: 15m            # turn new raw records into items
  train: "sun 03:00"      # retrain the learning stages and decide on promotion
  backup: "04:00"         # nightly database backup
```

A job is an interval (`15m`, `1h`), a daily time (`04:00`) or a weekly time (`sun 03:00`, three-letter day). These three are
the only jobs; the values above are the defaults. Times use the container's `TZ`.

## profile.md

Free text that describes you and what you are looking for. It is used two ways: as the keyword query for relevance (every
word counts), and, with embeddings, each bullet or paragraph with at least four words is encoded separately and an item is
compared with the **closest** one. So write several concrete descriptions rather than one summary:

```markdown
## About me
- Third-year bachelor's student in computer science and economics, graduating 2028.
- Strong in probability, statistics and algorithms; Python and C++.

## Opportunities I would definitely apply to
- Quantitative trading internship at a firm in Europe: market making, options, probability puzzles.
- Summer research fellowship in machine learning or optimisation, open to students of other universities.
- Fully funded master's scholarship in quantitative finance or computer science.
```

Ten to twenty such descriptions work well. Headings are ignored. After editing it, `opp process --all` re-scores everything.

## taxonomy.yaml

```yaml
tiers:
  A: [quantitative trader, market making, derivatives]     # +3 each
  B: [machine learning, probability, "c++"]                # +2
  C: [python, sql, finance, summer school]                 # +1
  negative: [sales, senior, principal, "10+ years"]        # -3
orgs: [Jane Street, Optiver, IMC, ETH Zurich, CERN]        # +2 prior for the organisation
```

Terms match whole words, case-insensitively, in the title, organisation and description (`"c++"` matches `C++` but not `c`).
The tier sum is capped; see [Ranking](ranking.md#taxonomy-025). An organisation matches when its name starts with a listed
one or the reverse (`drweng` matches `DRW`). Your `up` and `down` labels adjust individual terms by up to ±1.

## recurring.yaml

A list of programmes with no feed. It is read by the [`curated_file`](reference/connectors/curated_file.md) connector (the
shipped config names the entry `recurring`). Unknown fields are rejected so typos are caught.

```yaml
- title: ETH Excellence Scholarship & Opportunity Programme (ESOP)
  org: ETH Zurich
  kind: scholarship               # job | internship | competition | scholarship | exchange | summer_school | research | event
  url: https://ethz.ch/students/en/studies/financial/scholarships/excellencescholarship.html
  opens: 2026-11-01
  deadline: 2026-11-30
  country: CH
  level: [bachelor]
  note: >
    Needs a top-10% Bachelor's record and a thesis pre-proposal.

- title: Summer@EPFL
  org: EPFL
  kind: research
  url:                            # add the official page
  expected: winter                # free text while there is no firm deadline
```

Fields: `title` (required), `org`, `kind`, `url`, `opens`, `deadline`, `starts`, `expected`, `note`, `location`, `country`,
`remote`, `level`, `tags`. Entries with no URL, or with no firm deadline, are tagged `to_confirm`. A **passed deadline rolls
forward a year** (tagged `estimated` and `to_confirm`) so an annual programme never drops out of the calendar; set
`roll_forward: false` on the `curated_file` entry in `pipeline.yaml` to turn that off. These entries are only ever dropped for
being expired.

## kind_examples.yaml

Ten to twenty example titles per kind. They train the SetFit classifier (ML extra), which handles titles like "Trading
Academy" or "Prosperity" that keyword rules misfile. Without the ML extra the keyword rules decide.

```yaml
internship: [Quantitative Trader Intern 2027, Spring Week 2027, Trading Academy]
competition: [IMC Prosperity, Codeforces Round 1000 (Div. 2), Jane Street Estimathon]
```

## Environment and secrets

Put these in `.env` (copy `.env.example`); Docker Compose loads it, and for a local run `export` them. Never commit `.env`.

| Variable | Used by | Meaning |
|---|---|---|
| `OPP_CONFIG` | CLI | Path to `pipeline.yaml` (default `config/pipeline.yaml`). |
| `OPP_DATA` | CLI | Data directory (default `./data`; `/data` in Docker). |
| `OPP_CONTACT` | all fetching | Contact address for the User-Agent; overrides `contact:`. |
| `OPP_AUTH` | the API | `tokens` or `none`; overrides `auth:`. A service manager sets it so the file stays the same everywhere. |
| `OPP_SOLVER` | solver sources | FlareSolverr address; overrides `solver:`. |
| `OPP_SOURCES`, `OPP_PLUGINS` | startup | Plugin folders; override `sources_dir` and `plugins_dir`. |
| `OPP_HOST`, `OPP_PORT` | `opp serve` | Bind address and port (default `127.0.0.1:8080`). |
| `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD` | [mailbox](reference/connectors/mailbox.md) | A dedicated mailbox folder. Use an **app password**; the connector reads one folder read-only and never marks mail as read. The password variable's name is the `password_env` parameter. |
| `CLIST_USERNAME`, `CLIST_API_KEY` | [clist](reference/sources/clist.md) | Free CLIST.by API key. |
| `HF_HOME` | ML stages | Where models are cached (a volume in Docker). |
| `TZ` | worker | Time zone for the job schedules. |
