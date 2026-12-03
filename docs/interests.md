# Defining your interests

**Where?** Interests are defined in a *feed*, in one of three places. They are the same thing in all three, checked by the same
rules, so use whichever suits you.

| Where | Best for | How |
|---|---|---|
| **The web page**, *Interests* tab | Most people. Nothing to install, with a live preview of what each change would do. | Open the page, choose **+ New interests**. See [the walk-through](#in-the-web-page). |
| **A file**, `config/feeds/<name>.yaml` | Keeping your interests in version control, or setting them up before the first start. | `scout feed new NAME`, then edit. See [in a file](#in-a-file). |
| **The API** | Scripts. | `PUT /feeds/{name}`, with `POST /feeds/preview` to try a draft. See [through the API](#through-the-api). |

Feeds made in the page are stored in the database; feeds from files are shown in the page read-only, with a **Make an editable
copy** button. If a file and a page-made feed have the same name, the file wins. Everything below applies to both.

## What an interest is made of

A feed answers two questions: **what do I want** (its *interests*), and **who am I** (its optional *person*, which decides what
you are told about eligibility). Every part is optional; a feed with no interests accepts everything.

| Part | What you give | What the engine does with it |
|---|---|---|
| **What are you looking for?** (`interests.description`) | A few concrete sentences in your own words. | Ranks every item by how close it is to this text, and (once the worker has encoded it) lets in items that are close to it. |
| **Topics** (`interests.topics`) | Subject areas from [the vocabulary](domains.md), e.g. `finance.quant`, `cs`. A topic includes everything under it. | An item *about* a topic you chose gets in, and scores a little higher. |
| **Words** (`interests.keywords`) | Whole words or phrases in four strengths: `A` (+3), `B` (+2), `C` (+1) and `negative` (-3). | A word from A, B or C found in an item's title or text lets it in and raises its score. A negative word pushes it down and never lets it in. |
| **Organisations** (`interests.orgs`) | Names you like, e.g. `IMC`. | Items from them get in and get a boost (+2). |
| **Kinds** (`kinds`) | Any of internship, job, competition, scholarship, exchange, summer school, research, event. | Anything of another kind is left out. Empty means any. |
| **Sources** (`sources`) | Which sources to read, by name or by topic. | Anything reported only by other sources is left out. Empty means all. |
| **Person** (`profile`) | Citizenship, where you study, your year, where you may work, exchange routes. | Gives every kept item a verdict (`eligible`, `needs_visa`, `check_eligibility`) with reasons, and drops what you clearly cannot apply to. See [Eligibility](eligibility.md). |

An item gets in if it passes **all** the filters (kind, source) **and** at least one of the interests (topic, word,
organisation, closeness to your description). So topics, words and organisations *widen* what you see, and kinds and sources
*narrow* it.

### An example

Someone who wants trading and quantitative-research internships, and is a Georgian student in Bulgaria:

```yaml
title: Quant internships and competitions
profile: davit
interests:
  description: |
    A quantitative trading or quantitative research internship at a proprietary trading firm in Europe: market making,
    probability, statistics and C++. Algorithmic contests with prizes or interviews.
  topics: [finance.quant, cs.algorithms, math.statistics]
  keywords:
    A: [quantitative trader, market making, trading intern, estimathon]
    B: [probability, statistics, "c++"]
    negative: [sales, senior, "10+ years"]
  orgs: [Jane Street, Optiver, IMC]
kinds: [internship, competition, research, event, job]
```

This is `config/feeds/quant-internships.yaml` in the project, and a second, `study-abroad.yaml`, shows the other kind of
interest: scholarships, exchange semesters and summer schools. Both read the same collected opportunities and are judged
against the same person.

## In the web page

1. Open the page and choose **Interests**, then **+ New interests**.
2. **Name** (once, lowercase, e.g. `quant-internships`) and **Title**.
3. **What are you looking for?** Write the sentences. See [writing a good description](#writing-a-good-description).
4. **Topics**: tick the subject areas. Use the search box. Ticking `Finance and trading` includes quantitative finance, banking
   and fintech.
5. **Words**: type a word and press Enter in each strength box; click `×` to remove one.
6. **Organisations**, **Kinds** and **Where from** as you like.
7. **Who it is for**: choose a person from the list, or **A new person…** and fill in citizenship, where you study, your year,
   graduation year, where you may work without a sponsor and your exchange routes. Leave it empty for no eligibility check.
8. Watch the **preview** on the right (below the form on a phone) update as you type. It shows how many of the newest
   opportunities this would keep, which interest let them in, what you would be told about them, why the rest were left out,
   and examples of both. Nothing is saved yet.
9. **Create** (or **Save changes**). The worker picks it up within about 30 seconds and builds it; the page tells you when it is
   up to date. Then look in **Opportunities**.

A message in the preview, such as *unknown topics ['finance.quants']*, is the same message `scout check` would give for a file, and
**Create** will refuse until it is fixed.

## In a file

```bash
scout feed new quant-internships --profile davit     # writes config/feeds/quant-internships.yaml and a profile template
$EDITOR config/profiles/davit.yaml config/feeds/quant-internships.yaml
scout check                                          # validates both, and every feed's overrides
```

The worker notices a changed file within about 30 seconds. The keys are in [Feeds and profiles](feeds.md#a-feed); a profile is
described in [A profile](feeds.md#a-profile). Under Docker or hostd the config folder is mounted read-only into the
containers, so edit it on the host.

## Through the API

```bash
# try a draft: nothing is saved
curl -X POST localhost:8480/feeds/preview -H 'content-type: application/json' \
     -d '{"name": "reading", "feed": {"interests": {"topics": ["finance.quant"]}, "kinds": ["internship"]}}'

# create it (or replace one made in the page)
curl -X PUT localhost:8480/feeds/reading -H 'content-type: application/json' \
     -d '{"title": "Reading list", "interests": {"topics": ["finance.quant"]}}'

# see why one item is, or is not, in it
curl localhost:8480/feeds/reading/explain/<item id>
```

Errors come back as `422` with the reason. See the [API reference](api.md#feeds).

## How the parts are used

For each new or changed opportunity, the feed's stages run in this order. [The pipeline](pipeline.md#7-match-does-it-belong-in-this-feed)
describes each in full.

1. **Kind and source** are checked first. A wrong kind or an unwanted source is rejected right there.
2. **An interest must hold.** Tried cheapest first: a chosen topic, then a word (A, B, C), then a favoured organisation, then
   closeness to your description (embeddings), or, for a feed that has only a description and nothing else, enough shared
   words. The first that holds is recorded as *why it got in*. A feed with no interests skips this step.
3. **Eligibility** runs only for a feed with a person. It may drop the item (you cannot apply) or give it a verdict.
4. **Rank** gives what remains a score from five parts: relevance to your description (35%), your words and organisations
   (25%), how soon the deadline is (20%), the kind (10%) and how trustworthy the source is (10%), plus 10% when it is about a
   topic you chose. Labels you give (*More like this*, *Dismiss*) nudge it. [Details](ranking.md).

## Writing a good description

The description is read by a program that compares meaning, so concrete beats clever.

| Instead of | Write |
|---|---|
| "interesting opportunities in finance" | "A quantitative trading internship at a proprietary trading firm in Europe: market making, probability puzzles, trading games." |
| "I like AI" | "A summer research fellowship in machine learning or optimisation at a university lab, open to students from other universities." |
| One word per line | Sentences, as you would tell a friend what you are after. |

Include the kind of thing, the field, where, and who it must be open to. Several examples of things you *would* apply to work well,
one per sentence. Leave out what you do *not* want; put that under **Not wanted** words instead.

## The loop: preview, explain, adjust

- **Too few results?** Look at *Why the rest were left out*. If most say *kind … is not one the feed accepts*, widen the kinds.
  If they say *no interest matched*, read the examples: add the topic or the word they share.
- **Too many?** Remove broad topics (choose `finance.quant` instead of `finance`), add words to **Not wanted**, or narrow the kinds.
- **Why is this item here?** Open it on the page (*Details*) and read *Why each interest kept it*.
- **Why is this item *not* here?** Ask the server: `scout feed explain NAME ITEM`, or `GET /feeds/{feed}/explain/{id}`. A rejected item
  keeps its reason.
- **Do not trust the preview for scores.** It shows what gets in and the verdicts. Scores depend on your labels and models, so the
  page shows them only once the feed has run.

## Troubleshooting

| You see | Why | What to do |
|---|---|---|
| "Not valid yet: unknown topics …" | A topic id that is not in the vocabulary. | Pick from the list in the editor, or run `scout domains`. |
| Saved, but nothing appears | The worker has not run yet, or the feed keeps nothing. | The page says when it is up to date. Open **Status**; check the preview. |
| "profile … does not exist" | A file feed names a profile that is not there. | Create the profile, or remove the `profile:` line. |
| "defined in a file" (409) | You tried to change a feed that comes from a file. | Use **Make an editable copy**, or edit the file. |
| The editor is read-only for everything | `edit_interests: false` in `pipeline.yaml`. | Turn it on, or edit files. |
| A feed is listed under *problems* | A page-made feed no longer validates (a topic was removed from the vocabulary, say). | Open it in the editor; the message says what to fix. |
| Everything is "Needs a visa or permit" | Your person works only in some countries and the opportunities are elsewhere. | That is accurate, not a fault. Use **Can apply first** (the default sort) and the verdict filters. |
