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
opp feed new quant-internships --profile davit    # writes config/feeds/quant-internships.yaml and a profile template
$EDITOR config/profiles/davit.yaml config/feeds/quant-internships.yaml
opp check                                         # validates both, and every feed's overrides
opp process                                       # decide for the new feed
opp feed token quant-internships                  # prints its API token, once
```

`opp feeds` lists them with what each shows. Inside Docker, create the files on the host (`./config` is mounted read-only)
and run the others with `docker compose exec api opp ...`.

## From the web page

The web page's **Interests** tab creates, edits and previews feeds and profiles without touching the server's files; they are
stored in the database and take effect within about a minute (the worker looks for changes every 30 seconds, and rebuilds only the
feeds whose definition changed). Feeds that come from files are shown read-only, with a **Make an editable copy** button. If a file
and a page-made feed share a name, the file wins. A page-made feed that stops validating (a topic was removed from the
vocabulary, say) is skipped and reported, and does not stop the others. `edit_interests: false` in `pipeline.yaml` turns editing
off. [Defining your interests](interests.md) is the full guide; [The web page](page.md) describes the page.

## A profile

A profile gives the **eligibility** stage its facts about a person. It holds exactly the stage's parameters (see
[Eligibility](eligibility.md)); anything else is rejected.

```yaml
# config/profiles/davit.yaml
title: Georgian citizen studying in Bulgaria
eligibility:
  citizenship: GE
  study_country: BG
  year_of_study: 3
  graduation_year: 2028
  work_countries: [GE]
  exchanges: [erasmus, isep, bilateral]
```

A feed **without** a profile skips eligibility: it shows what matches its interests with no verdict.

## A feed

```yaml
# config/feeds/quant-internships.yaml
title: Quant internships and competitions
profile: davit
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
overrides both. Unknown keys, unknown topics, unknown sources and unknown parameters are rejected by `opp check`, with the file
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
`GET /feeds/{feed}/explain/{id}` (or `opp feed explain NAME ITEM`) can answer "why isn't it here?". Labels, status
(`saved`, `applied`, `dismissed`) and the learned ranker belong to the feed: **what you tell one feed never changes another.**

### When a feed is reprocessed

A feed remembers how far it has read the corpus and works only on what changed since. Editing its file, its profile, or the
parameters of its stages changes its fingerprint, and it is rebuilt from scratch on the next run. `opp process --feed NAME
--all` forces a rebuild of one feed; nothing is fetched. A feed that fails (say, an invalid override) is logged and skipped;
the others still run.

## Access

With `auth: tokens` (the default) and at least one feed, every API call except `/health` needs a token:
`Authorization: Bearer <token>`. A feed's token reads and labels only that feed; the operator token (`opp feed token --admin`)
reads every feed, lists them, and may push items to `/ingest`. Calendars and feed readers cannot send headers, so `GET` also
accepts `?token=`: treat such a link as a password, because URLs end up in logs. A token for another feed is answered with
`403` without revealing whether that feed exists. Only hashes are stored; to replace a lost token, issue a new one.

This is deliberately simple. It does not make the service safe to expose to strangers; keep it on localhost or behind a VPN
or reverse proxy.

`auth: none` (or no feeds at all) leaves the API open, for one person on one machine; `/feed` and `/items` then mean the
`default_feed`. See the [API reference](api.md) for every route.

## Two feeds from one corpus

The same collected items, two readers:

```yaml
# config/feeds/research-abroad.yaml
title: Research and summer schools abroad
profile: davit
interests:
  topics: [cs.ml, math.statistics, science]
kinds: [research, summer_school, scholarship, exchange]
sources: {exclude: [greenhouse]}
```

An internship at a trading firm appears in `quant-internships` and not here; a summer school appears here and not there; an
item both want is scored twice, once by each feed's own ranker, and dismissing it in one leaves the other untouched.
