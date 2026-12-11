# Feeds and profiles

The engine collects and cleans opportunities **once**, for everyone. A **feed** is one reader's view of them: what that
reader is interested in, who they are, and everything that follows from it (what is shown, the verdict, the score, what they
saved, what the ranker learned). You can run as many feeds as you like from one installation, each with its own API token.

| Concept | File | Holds |
|---|---|---|
| **Profile** (optional) | `config/profiles/<name>.yaml` | Who a person is: citizenship, where they study, year, where they may work. Several of their feeds can share it. |
| **Feed** | `config/feeds/<name>.yaml` | What they want: interests, kinds, which sources to read, and any overrides. |
| **Token** | the database (hashed) | The credential for one feed's API. One more, the operator token, sees everything. |

The file name is the feed's id (lowercase letters, digits, `-` and `_`). The files are the source of truth: the worker copies
their definitions into the database each run, and removing a file removes the feed (your labels are kept, so adding it back
restores its history).

## Creating one

```bash
scout feed new quant-internships --profile me    # writes config/feeds/quant-internships.yaml and a profile template
$EDITOR config/profiles/me.yaml config/feeds/quant-internships.yaml
scout check                                         # validates both, and every feed's overrides
scout process                                       # decide for the new feed
scout feed token quant-internships                  # prints its API token, once
```

`scout feeds` lists them with what each shows. Inside Docker, create the files on the host (`./config` is mounted read-only)
and run the others with `docker compose exec api scout ...`.

## From the web page

The web page's **Interests** tab creates, edits and previews feeds and profiles without touching the server's files; they are
stored in the database and take effect within about a minute (the worker looks for changes every 30 seconds, and rebuilds only the
feeds whose definition changed). Feeds that come from files are shown read-only, with a **Make an editable copy** button. If a file
and a page-made feed share a name, the file wins. A page-made feed that stops validating (a topic was removed from the
vocabulary, say) is skipped and reported, and does not stop the others. `edit_interests: false` in `pipeline.yaml` turns editing
off. [Defining your interests](interests.md) is the full guide; [The web page](page.md) describes the page.

## A profile

A profile describes one person: what they are working towards (**goals**), how they want suggestions delivered
(**digest**), and the facts the **eligibility** stage judges them by (see [Eligibility](eligibility.md)). Anything else is
rejected. Keep your real profile in `personal/profiles/` (gitignored); it replaces the shared file of the same name.

```yaml
# personal/profiles/me.yaml
title: Georgian citizen studying in Bulgaria
goals:
  - id: quant-internship
    title: A quant trading internship for summer 2027
    kinds: [internship, competition]
    topics: [finance.quant]
    keywords: [market making]
    weight: 2                  # twice the share of the digest of a weight-1 goal
    target_date: 2027-06-01
  - id: funded-masters
    title: A fully funded master's abroad from autumn 2028
    kinds: [scholarship, summer_school, research, exchange]
    target_date: 2028-09-01
digest: {size: 12, cadence: weekly, stretch: 1, explore: 2}
eligibility:
  citizenship: GE
  study_country: BG
  year_of_study: 3
  graduation_year: 2028
  work_countries: [GE]
  exchanges: [erasmus, isep, bilateral]
```

### Goals

An item **serves** a goal when it is of one of the goal's `kinds` (any, if none are listed) and is about one of its
`topics` or names one of its `keywords`; a goal with neither is served by every item of its kinds. Each digest is
balanced across your goals by `weight`, and a few places go to items serving none of them (stretch). See
[Ranking](ranking.md).

### Digest

`size` suggestions per issue, a new issue each `cadence` (daily, twice_weekly or weekly), of which `stretch` places go to
items outside your goals and `explore` places to picks the ranker is testing.

A feed **without** a profile skips eligibility and has no goals: it shows what matches its interests with no verdict.

## A feed

```yaml
# config/feeds/quant-internships.yaml
title: Quant internships and competitions
profile: me
interests:
  description: |
    Quantitative trading and research internships at proprietary trading firms in Europe, and algorithmic
    contests with prizes or interviews. Strong on probability, C++ and market making.
  topics: [finance.quant, cs.algorithms]
  keywords: {A: [market making, quantitative trader], B: [probability, "c++"], negative: [sales]}
  orgs: [Jane Street, Optiver, IMC]
kinds: [internship, competition, research]
sources: {domains: [finance, cs]}
```

| Key | Meaning |
|---|---|
| `title`, `description` | Names for listings and calendars. |
| `profile` | The profile to use; none means no eligibility check. |
| `interests.description` or `description_file` | What the feed is looking for, in plain words. Relevance is **measured against this text**, so write several concrete sentences. |
| `interests.topics` | Topic ids from [the vocabulary](domains.md); each covers everything below it. |
| `interests.keywords` | Weighted words: tier `A` +3, `B` +2, `C` +1, `negative` -3 (negative words never let an item in). |
| `interests.orgs` | Organisations to favour (+2). |
| `kinds` | Only these kinds; empty means any. |
| `sources` | `names`, `domains` and `exclude`; empty means every source. A source's `domains` come from its manifest. |
| `eligibility`, `ranking`, `matching`, `stages` | Parameter overrides for the stage of that name, for this feed only. |

Parameters merge in one direction: the stage's entry in `pipeline.yaml` is the default, the profile overrides it, the feed
overrides both. Unknown keys, unknown topics, unknown sources and unknown parameters are rejected by `scout check`, with the file
named.

## What a feed does with an item

Every new or changed item in the corpus passes through the feed's own stages, in this order:

1. **match**: does the item belong here at all? Its kind and source must be ones the feed accepts. Then at least one
   interest must hold, tried cheapest first: a **topic** the feed chose (or one below it), a **keyword** (tiers A to C), a
   favoured **organisation**, **similarity** to the feed's description (when the ML extra is installed), or, for a feed that
   only has a description, enough **shared words** with it. A feed with no interests accepts everything. The rejection reason
   and the winning gate are recorded.
2. **eligibility**: only with a profile. Drops what the person clearly cannot apply to, and gives the rest a verdict and
   reasons. [Details](eligibility.md).
3. **rank**: scores what is left, from this feed's text, taxonomy, labels and learned model. A feed that chose topics also
   gets a small bonus for items on them (`weights.topic`, default 0.10). [Details](ranking.md).

The result is stored per feed. Items the feed rejected are stored too, with the reason, so
`GET /feeds/{feed}/explain/{id}` (or `scout feed explain NAME ITEM`) can answer "why isn't it here?". Labels, status
(`saved`, `applied`, `dismissed`) and the learned ranker belong to the feed: **what you tell one feed never changes another.**

### When a feed is reprocessed

A feed remembers how far it has read the corpus and works only on what changed since. Editing its file, its profile, or the
parameters of its stages changes its fingerprint, and it is rebuilt from scratch on the next run. `scout process --feed NAME
--all` forces a rebuild of one feed; nothing is fetched. A feed that fails (say, an invalid override) is logged and skipped;
the others still run.

## Access

With `auth: tokens` (the default) and at least one feed, every API call except `/health` needs a token:
`Authorization: Bearer <token>`. A feed's token reads and labels only that feed; the operator token (`scout feed token --admin`)
reads every feed, lists them, and may push items to `/ingest`. Calendars and feed readers cannot send headers, so `GET` also
accepts `?token=`: treat such a link as a password, because URLs end up in logs. A token for another feed is answered with
`403` without revealing whether that feed exists. Only hashes are stored; to replace a lost token, issue a new one.

This is deliberately simple. It does not make the service safe to expose to strangers; keep it on localhost or behind a VPN
or reverse proxy.

`auth: none` (or no feeds at all) leaves the API open, for one person on one machine. See the [API reference](api.md) for
every route.

## Two feeds from one corpus

The same collected items, two readers:

```yaml
# config/feeds/research-abroad.yaml
title: Research and summer schools abroad
profile: me
interests:
  topics: [cs.ml, math.statistics, science]
kinds: [research, summer_school, scholarship, exchange]
sources: {exclude: [greenhouse]}
```

An internship at a trading firm appears in `quant-internships` and not here; a summer school appears here and not there; an
item both want is scored twice, once by each feed's own ranker, and dismissing it in one leaves the other untouched.
