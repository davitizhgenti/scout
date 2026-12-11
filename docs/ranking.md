# Ranking, the list and the suggestions

Social feeds work in three steps: predict what you will do with each item, combine those predictions into one score,
and compose the final list with a few rules (no wall of one author, a little exploration). Scout does the same, with
the objective changed from **attention** to **your plans**: it predicts whether you will apply, rather than whether you will
click, and shows a live list that ends ("you are caught up") rather than an endless feed.

Everything here is **per feed**. Each feed scores the items it kept against its own interests, its own labels and its
own learned heads, so labelling an item in one feed changes nothing in another. Every number is **explained** in `why`.
Override any parameter for one feed under `ranking:` in its file; the parameters are in the
[rank](reference/stages/rank.md) and [rerank](reference/stages/rerank.md) references.

```
match → eligibility → goals → rank (score) → rerank (list) → the page (suggestions)
```

## Goals

A profile lists what the person is working towards (see [feeds](feeds.md#goals)). The `goals` stage tags every item
with the goals it **serves**: it is of a kind the goal accepts, and it is about one of the goal's topics or names one of its
words. The goal weights are the **mix** each digest aims for; items serving no goal are candidates for the stretch places.

## The score: a value model

```
value = 1.0 · P(apply) + 0.4 · P(save) − 0.8 · P(dismiss) + 0.15 · urgency + 0.1 · eligibility
score = value rescaled to 0-1
```

Change the weights under `value_weights:`. `why.value` shows each weighted part.

- **urgency** comes from the days left: 7 or fewer 1.0, 14 → 0.7, 30 → 0.4, 90 → 0.2, more or unknown 0.1.
- **eligibility** is 1 for `eligible`, 0.5 for `check_eligibility`, 0.3 for `needs_visa`.
- **The three probabilities** come from the rules until the feed has enough labels, then from learned heads (below).

### Before labels: the rules' fit

The rules measure how well an item fits the feed, from 0 to 1 (`why.rules.fit`); until the heads are trained,
P(apply) = P(save) = fit and P(dismiss) = 1 − fit.

```
fit = weighted mean of  relevance 0.30 · taxonomy 0.20 · goal 0.20 · kind 0.10 · trust 0.10 · topic 0.10
```

`goal` counts only when the profile has goals, `topic` only when the feed chose topics. Change them under `weights:`.

- **relevance**: without embeddings, BM25 from the full-text index (titles count double) of the feed's description plus
  the text of every item you saved, against each item, divided by the best. With embeddings (ML extra), the best cosine to a
  paragraph of the description, rescaled from 0.1-0.7 to 0-1; once you have saved items, the mean of that and the best
  cosine to one of them.
- **taxonomy**: the feed's [keywords](configuration.md#interests): tier A +3, B +2, C +1, `negative` −3, +2 for a favoured
  organisation, plus your feedback nudges; capped at 6, divided by 6.
- **goal**: 1 when the item serves one of the profile's goals.
- **kind**: scholarship 1.0, research 0.9, competition, internship and summer_school 0.8, exchange 0.7, job 0.6, event 0.5.
- **trust**: the ATS boards, codeforces, clist, your own file and `ingest` 1.0, the mailbox 0.7, any other source 0.4
  (`aggregator_trust`); each further source reporting the same item adds 0.1.
- **topic**: 1 when the item is about one of the feed's topics.

Labels change the rules at once: each `up` or `down` nudges every matched keyword and the organisation by ±0.1 (up to ±1),
and saved items join the relevance profile.

### After labels: the learned heads

Three small logistic regressions (plain numpy), one per action, learn from the feed's labels:

| Head | Positive when the item's labels include |
|---|---|
| apply | `applied`, or an outcome: `interview`, `accepted`, `won`, `rejected` |
| save | `saved` or `up`, or anything that counts for apply |
| dismiss | the last label is `dismissed` or `down` (and you never applied) |

Outcomes weigh most (won and accepted 5, interview 4, applied and rejected 3, saved 2, up, down and dismissed 1). Items a
digest showed you more than a week ago that you never answered count as a quiet no (weight 0.5): **passing over** is a
signal too, as it is on every social feed. The features are the numbers in `why.features`.

The weekly `train` job (or `scout train`) fits them once the feed has `min_labels` (60) labelled items, with at least
`min_per_class` (15) saved and not saved. They run **in shadow** first (`why.learned`), and take over only when their value
order beats the rules' fit by `promote_margin` (0.05) in **precision of the top `top_k` (15)** on your most recent
`test_weeks` (4) weeks: a time split, never a random one. `model: rules` never uses them; `model: learned` always does.

## The list: rerank

The `rerank` stage turns scores into a list worth reading. It only orders; it never rescores.

1. **Diversity decay.** Each further item from the same organisation is multiplied by `org_decay` (0.7) once more, and from
   the same source by `source_decay` (0.9). Ten postings from one employer do not fill the list.
2. **Greedy composition.** Each next place goes to the item that best trades score, novelty (minus `diversity` × its
   similarity to items already picked: embeddings, or title words) and **balance across your goals** (the KL divergence from
   your goal weights, weighted by `calibration`). Balance follows your *declared* goals, not your clicks, so the list does
   not drift towards whatever is easiest to like.
3. **Stretch places** (`digest.stretch`, default 1): the best items serving none of your goals. Job-market studies found the
   biggest gains came from widening what people considered.
4. **Exploration places** (`digest.explore`, default 2): one Beta arm per topic, updated with your labels, is sampled; the
   winning arms each send their best untried item. `why.list.propensity` records how likely the pick was, for later
   correction. Sampling is seeded by feed and day, so a day's list is stable.

Each open item gets a `position`; the first `digest.size` places (the *featured* places) get a `slot`: `core`, `stretch` or
`explore`. The page and `GET /feeds/<feed>/items` list in this order by default (`sort=digest`).

## The suggestions and the digest

The page's **Suggestions** list reads each feed's composed order continuously, interleaving the feeds of one person, each item
once, fifty rows a time. It ends at a score floor (0.3): below it nothing is worth interrupting for, and *Show everything*
lifts it. Every item the page shows is logged as an impression (once per item per half day) with its position, slot and the odds
an exploration pick was chosen with; items you never answered reach the learned heads as a quiet no.

The API still offers a **digest**: `GET /feeds/<feed>/digest` and `GET /profiles/<name>/digest` freeze the top of the list once per
period (daily, twice a week or weekly, `digest.cadence`) for scripts, calendars and mail; the same items stay all period. See the
[API](api.md).

## Training the ranker by swiping

The **Train** screen asks about the items the ranker is least sure about (uncertainty: its learned probability near 0.5, or,
before it has learned, a mid-range rules fit), round-robin across your goals with one card in four from outside them. Answers
are ordinary labels: *Interested* is `saved`, *Not interested* is `dismissed`, skipping is no label. Cards are logged as
impressions with the slot `train` and not asked again for a week.

## What to measure

The number that matters is **applications sent and opportunities won**, against your goals, not time spent. Scout records
the labels to compute that; it never optimises opens or clicks.

## Reading a score

```bash
curl 'http://127.0.0.1:8480/feeds/<feed>/items/<id>'
# why: value (apply, save, dismiss, urgency, eligibility), rules (fit and its parts), scorer, terms, org_prior,
#      learned (head probabilities), list (adjusted score, slot, propensity), match, features
```
