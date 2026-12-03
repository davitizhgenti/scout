# Ranking and learning

Eligibility decides what is shown; ranking decides the order. Ranking is **per feed**: each feed scores the items it kept
against its own interests, its own labels and its own learned model, so the same item can rank high in one feed and low in
another, and labelling it in one changes nothing in the other. Every score is **explained**: `why` on each item holds the
components, the matched keywords, which interest let it in (`match`) and (in `/feeds/{feed}/items/{id}`) every feature the
ranker used. A feed that chose topics also gets a topic component (`weights.topic`, default 0.10) added on top of the five
below. Override any parameter for one feed under `ranking:` in its file. Parameters are in the
[stage reference](reference/stages/rank.md).

## The rules score

```
score = 0.35 · relevance + 0.25 · taxonomy + 0.20 · urgency + 0.10 · kind + 0.10 · trust       (each part 0 to 1)
```

The weights can be changed under `weights:`. `why` shows each *weighted* part, so they add up to the score.

### relevance (0.35)

How close the item is to you. Without embeddings: **BM25** of the item's title (counted twice), organisation and the start of
its description against the words of the feed's description plus the text of every item you liked, divided by the best score in the
batch. With embeddings (ML extra): the best cosine similarity to any paragraph of the feed's description, rescaled from the range
0.1 to 0.7 onto 0 to 1; once you have liked items it is the mean of that and the best similarity to a liked item.

### taxonomy (0.25)

Keyword hits from the feed's [keywords](configuration.md#interests) in the title, organisation and description, each
counted once: tier **A** +3, tier **B** +2, tier **C** +1, `negative` −3, and +2 if the organisation is in `orgs`. Your feedback
adds or subtracts up to ±1 per term and organisation (see below). The sum is capped at 6 and divided by 6.

### urgency (0.20)

From the days left to the deadline:

| Days left | 7 or fewer | 14 | 30 | 90 | more, or unknown |
|---|---|---|---|---|---|
| Urgency | 1.0 | 0.7 | 0.4 | 0.2 | 0.1 |

### kind (0.10)

A prior per kind: scholarship 1.0, research 0.9, competition 0.8, internship 0.8, summer_school 0.8, exchange 0.7, job 0.6,
event 0.5; unknown 0.5.

### trust (0.10)

How reliable the date and details are. It is looked up by the first part of the item's source (`greenhouse` in
`greenhouse:imc`): the ATS boards (greenhouse, lever, ashby), codeforces, clist, `recurring` (your own file) and `ingest`
score 1.0, the mailbox 0.7, and every other source counts as an aggregator, 0.4 (`aggregator_trust`). Change them under
`trust:`. Each **additional source** that reported the same item adds 0.1, up to 1.

## Feedback: the first weeks

Labels change the rules score at once, before any model exists.

- Each `up` or `down` nudges the weight of every taxonomy term in that item, and of its organisation, by ±0.1, clipped to ±1.
- Items you labelled `applied`, `saved` or `up` join the **relevance profile** (their text, or their vector).
- Labels are recorded forever, so rebuilding items never loses them.

## Exploration

`explore: 3` reserves three feed places for the items the scorer is least sure about: mid-range rule scores before a model
exists, probabilities near 0.5 after. They are flagged `explore: true`, are never taken from the top `protect_top` (15) items,
and appear at the end of the feed's first page. Labelling them teaches the model fastest and stops the feed narrowing to one type of
opportunity.

## The learned score

A **logistic regression** (scikit-learn) learns from your labels. Its coefficients show what drives the ranking.

- **Labels**: `applied`, `saved`, `up` are positive (weights 3, 2, 1); `down`, `dismissed` negative (weights 1, 0.5). Items
  without feedback are not used.
- **Features** (the same numbers stored in `why.features` from the first run): relevance (and its BM25 form), similarity to
  liked and disliked items, keyword hits per tier, organisation prior, trust, number of sightings, days to deadline, remote
  and country flags, the verdict tags, and the kind.
- **Training** happens in the weekly `train` job (or `scout train`) and needs `min_labels` (100) labels with at least
  `min_per_class` (20) of each class.
- **Shadow mode**: once trained, the model scores every item next to the rules (`why.learned`, `why.scorer`), but the rules
  stay in charge.
- **Promotion gate**: the job compares both on your **most recent `test_weeks` (4) weeks** of labels, with a time split and
  never a random one. It promotes the learned model only if its **precision in the top `top_k` (15)** beats the rules' by at
  least `promote_margin` (0.05). `/health` shows which scorer is live and the numbers behind the decision.

Set `model: rules` to never use it, or `model: learned` to always use it.

## Reading a score

```bash
curl 'http://127.0.0.1:8480/feeds/<feed>/items/<id>'     # why: relevance, taxonomy, urgency, kind, trust, rules_score, scorer, terms, features
```

`why.terms` lists the keywords that matched, `why.org_prior` the organisation prior, `why.scorer` which scorer is live, and
`why.features` every number the learned model sees.
