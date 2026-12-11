# The processing pipeline

Every opportunity takes the same path, in two halves. Each step is a **stage**: a plugin that reads some fields of the item
and writes others (its manifest says which; see the [stage reference](reference/index.md#stages)). Stages never call each
other and read only item fields, so removing one degrades the result instead of breaking the run: without `embed`,
duplicates are found by SimHash alone and relevance uses keyword matching instead of embeddings.

```
        SHARED: once, for everyone                                     PERSONAL: once per feed

native record ─► to_item ─► normalize ─► embed ─► dedup ─► extract ─┐      ┌─► match ─► eligibility ─► rank ─► feed A
   (source)      (source)     clean       vector   merge    read    ├─►  items ─┤
                                                  classify ─► topics ┘ (the corpus) └─► match ─► eligibility ─► rank ─► feed B
```

A stage has a **scope** (`scope:` in its manifest). **Corpus** stages state facts about the opportunity itself, true for
anyone: normalize, embed, dedup, extract, classify, topics. They run once however many feeds exist, and write the shared
`items`. **Feed** stages decide what the opportunity means for one reader: match, eligibility, rank. They run once per
[feed](feeds.md), on copies of the corpus items, and write that feed's own rows. Nothing personal (score, verdict, status) is
ever written on the shared item.

The order is the order of `stages:` in [pipeline.yaml](configuration.md#stages); each scope keeps its relative order. A stage
that raises is logged and skipped. Without any feed files the engine runs every stage in order on one list, as it did before
feeds existed.

## 0. Collecting and mapping (before the stages)

A source's [Reader](plugins.md#readers-the-connectors) returns **native records**; each is validated against the source's
`Record` and stored in the source's own database. At process time `to_item()` maps every unprocessed record to the normalised
[Item](schema.md#the-normalised-item). Only mapping happens here: no network, no clock.

Records are processed in the order they arrived. Each item starts with `first_seen` and `last_seen` set to when its record
was fetched, and one *sighting* (which source said it, at which address).

## 1. normalize: clean and canonical

*Reads and writes:* url, title, description, org, kind, dates, level, tags, location, country, remote. Rules only.

- **Canonical URL**: lowercase host, default ports and fragments dropped, tracking parameters (`utm_*`, `gclid`, `gh_src` ...)
  removed, query sorted, trailing slash removed. The item `id` is recomputed from it, so two spellings of one address are one item.
- **Text**: HTML is turned into readable text (entities decoded, scripts dropped, block elements on their own lines);
  titles are collapsed to one line; descriptions are capped at `max_description` characters.
- **Dates**: a text deadline or start (`"30 November 2099"`) is parsed. Unparseable text becomes `null`, never a guess.
- **Places**: a location string is mapped to ISO country codes. A location naming several countries
  (`"London; New York, NY"`) keeps the first as `country` and lists all in `eligibility.countries`. A US state code after a
  comma (`Dallas, TX`) is read as the US, except `DE` and `IN`, which more often mean Germany and India. `Georgia` is the
  country unless a US cue is present (`Atlanta, Georgia`, `, GA`).
- **Remote**: `true` when the location or title says remote, anywhere, worldwide or online (unless it says hybrid); `false`
  when there is a location and no such word; `null` otherwise.
- Unknown kinds are dropped to `null` so a later stage can decide.

## 2. embed: vectors (optional, ML extra)

*Writes nothing on the item*; vectors go to the `vectors` table. Encodes title, organisation and the start of the
description with a sentence-transformer (default: a multilingual MiniLM, which handles Dutch, German and Bulgarian), and
each paragraph of every feed's description, once per model. Without the ML libraries the stage logs a warning and does nothing.

## 3. dedup: merge the same opportunity

The same call often appears on the official page, two aggregators and in your inbox. An incoming item is compared with
every stored item and with earlier items of the same batch:

1. **Same canonical URL** (same id): the same item.
2. **SimHash** (64-bit, over normalised title plus organisation) within `simhash_bits` (default 3) of an existing item: the
   same item, *but only if* the reports come from **different sources** and their known countries do not conflict. One
   firm's "ASIC Engineer" in London and in New York stay two items; so do two sources that disagree on the country.
3. **Embedding similarity** at or above `cosine` (default 0.92), *and* the same organisation or deadlines within
   `deadline_days` (default 14), with the same source and country conditions. Needs the embed stage.

**Merging** keeps the existing id and status and the earliest `first_seen`, keeps every sighting, takes tags and levels from
both, and picks fields like this: a report from an **official source** (an ATS, a contest site, your own file) beats an
aggregator; between equals the **newer report** wins, so an updated posting replaces its old text; gaps are filled from
the other. Official sources are listed in `official:` (default: greenhouse, lever, ashby, recurring, codeforces, clist, ingest).

## 4. extract: read the fine print

*Reads title and description; writes deadline, starts, level and `eligibility` keys.* Nothing a source already set is overwritten.

- **Deadline**: a date within 80 characters after a trigger phrase (*application deadline, apply by, applications close,
  closing date, due by, until, register by* ...), parsed with `dateparser`. If several, the earliest future date; failing
  that the latest past one. Numeric dates are read day-first (`15.12.2026`).
- **Start**: the same, after *starts on, commencing, begins in, programme runs* ...
- **Levels**: bachelor, master, phd, postdoc, and `school` (high-school or secondary pupils, which never fits a university
  student).
- **Eligibility wording**, written to `item.eligibility` (every key is listed in the [vocabulary](schema.md#eligibility-keys)):
  required nationality (`citizenship`) versus where you must be enrolled (`enrolment`); `open_to_all`; programmes aimed at
  Georgians or Eastern Partnership countries (`targets`); `ambiguous_eu` for "EU students" that does not say which it
  means; exchange routes (`exchange`: Erasmus, ISEP, bilateral); `clearance`; `work_authorization`; `no_sponsorship`;
  `visa_support`; `year_min`, `final_year`; `graduation` and `graduate_role_year`.
- **GLiNER** (optional): for items still without a deadline, a small entity-extraction model looks for it, and for the
  degree level and nationality wording. It never overrides the rules.

## 5. classify: set the kind

In order: (1) the source's own kind if the source is *trusted* for it (a Codeforces round is always a competition);
(2) a few-shot **SetFit** classifier trained on `config/kind_examples.yaml`, when the ML extra is installed and it is
confident (`min_confidence`); (3) **keyword rules** on the title, then the description. The kinds are job, internship,
competition, scholarship, exchange, summer_school, research and event ([vocabulary](schema.md#kinds)).

## 6. topics: what it is about

Tags the item with the subject areas its text is about (`finance.quant`, `cs.ml`, `impact.volunteering` ...) from the
vocabulary in `config/domains.yaml`, so feeds can choose by topic. [How it works](domains.md).

---

*Everything below runs once per feed, with that feed's profile, interests, labels and model.*

## 7. match: does it belong in this feed?

The cheap first gate, so a large general corpus does not flood every feed. An item stays when its kind and source are ones
the feed accepts and at least one of the feed's interests holds: a chosen topic, a keyword, a favoured organisation,
similarity to the feed's description, or shared words with it. Every rejection keeps its reason. [Details](feeds.md#what-a-feed-does-with-an-item).

## 8. eligibility: judge it against the person

Only for a feed with a profile. Drops what that person clearly cannot apply to and gives everything else a verdict and reasons.
[Full description](eligibility.md).

## 9. goals: which plans it serves

Tags each item with the profile's goals it serves, by kind and topic or keyword. [Details](feeds.md#goals).

## 10. rank: score it

Scores every active item of the feed as a value model: how likely you are to apply, save or dismiss it, plus urgency
and eligibility. The rules estimate those likelihoods at first; learned heads take over once they beat the rules on your
own recent labels. [Full description](ranking.md).

## 11. rerank: compose the list

Orders the feed: a decay for repeats of one organisation or source, a greedy pick balancing score, novelty and your goal
weights, then stretch and exploration places. The top becomes the digest. [Full description](ranking.md#the-list-rerank).

## After the stages

**Corpus:** the processed items are saved: an existing item keeps its earliest `first_seen`, sightings are added, the
full-text index is updated, and the item's revision number is bumped (that is how each feed knows what changed). The raw
records are marked processed.

**Each feed:** takes the items whose revision is newer than its own cursor, runs its stages, and stores one row per item:
the verdict and reasons, the tags it added, the score and its breakdown, and the item's status. Rejected items get a row too,
holding the reason, so they can be explained. A new row takes its status from the feed's latest status label (so a rebuild
never forgets what was saved or applied to). Even when nothing is new the ranker re-scores the feed's live items, so urgency
and fresh labels reach older ones.

## Preview without storing

`scout collect <source> --dry-run` runs the source and only the *preview* stages (normalize, extract, classify; those that
neither store nor drop) and prints the items as JSON lines. Use it to check a new source or a field map before enabling it.
