# A tour of one opportunity

One real posting, followed from the site that published it to the card on the page. Every value below is what the system
produced from the data collected on 15 November 2026; yours will differ in detail but not in shape.

The posting: **Quantitative Trader Intern** at IMC, Amsterdam, a summer internship published on IMC's Greenhouse job board. The
reader: the `quant-internships` feed, for a Georgian citizen studying in Bulgaria (profile `davit`, who may work only in Georgia).

## 1. The source says something

Every [source](plugins.md#writing-a-source) reads one site its own way. Greenhouse has a public API per company; the `greenhouse`
source asked for the board `imc` and got one JSON record per job. The record is kept **exactly as sent**, in the source's own database, so you can
always see what the site said:

```json
{
  "id": 4936262101,
  "board": "imc",
  "title": "Quantitative Trader Intern",
  "company_name": "IMC",
  "absolute_url": "https://job-boards.eu.greenhouse.io/imc/jobs/4936262101",
  "location": {"name": "Amsterdam, Netherlands"},
  "departments": [{"name": "Screen & Quant Trading"}],
  "application_deadline": null,
  "content": "&lt;p&gt;Our summer internship programme in Amsterdam is your chance to experience life as a trader at IMC …"
}
```

The schema of this record (every field Greenhouse provides, with a description of each) is published at `GET /sources/greenhouse`.

## 2. It becomes an item

The source's `to_item()` maps the record to the engine's one shape, the **Item**, and `normalize` cleans it:

- the address is made canonical (tracking parameters, fragments and a trailing slash removed), and the item's **id**,
  `1b3bef2a1367`, is a hash of it: the same posting always has the same id, in every feed and after every rebuild;
- the escaped HTML in `content` becomes readable text;
- the location "Amsterdam, Netherlands" becomes the country `NL`, and because there is a place and no word like *remote*, `remote`
  is `false`.

## 3. Dedup, extract, classify

- **dedup** compares it with everything already stored. It is alone: one source (`greenhouse:imc`) reported it. Had a job board
  also listed it, the two would merge into one item with two *sightings*.
- **extract** reads the fine print in the text. There is no deadline (`application_deadline` is `null`, and the text gives none),
  but it finds *year_min: 2* (the programme wants students from their second year) and *graduation: 2028* (it recruits people who
  graduate in 2028). It also finds the start, `2027-06-28`.
- **classify** gives it a kind. The title and text say internship: `internship`.

## 4. It is tagged with what it is about

**topics** scores every topic in `config/domains.yaml` against the item. "quantitative trader" in the *title* is a keyword of
`finance.quant` and counts 3; more words of that topic in the description add 1 each. A topic is assigned at 2 or more, so the item
gets `finance.quant`.

This is the end of the shared work. The item is saved once, in the corpus, with no opinion about whether anyone wants it.
`GET /corpus/items/1b3bef2a1367` returns it as it is now: its facts, its topics, its sightings with the original record, and nothing
personal.

## 5. Each feed decides for itself

Now every feed takes the item and runs its own stages.

### `quant-internships` keeps it

1. **match**: kind `internship` is accepted, and the item came from a source the feed reads. Then one of the feed's interests must
   hold: it is about the topic `finance.quant`, which the feed chose. The reason is recorded: *topic finance.quant*.
2. **eligibility**, for the person in profile `davit` (Georgian citizen, studies in Bulgaria, third year, graduating 2028, may work
   only in Georgia). The programme asks for second-year students (fine) who graduate in 2028 (exactly right). But it is onsite in the
   Netherlands, where a Georgian citizen needs a work permit the employer must sponsor, so the verdict is **needs_visa**, with that
   as the reason. It is shown, not hidden: you may be able to arrange it.
3. **rank** scores it from five parts and a topic bonus. All of them are in `why`:

| Part | Value | Meaning |
|---|---|---|
| relevance | 0.328 | how close its text is to the feed's description |
| taxonomy | 0.250 | the maximum: it contains words you listed (*quantitative trader*, *machine learning*, *econometrics*) and an organisation you like (IMC) |
| urgency | 0.020 | no deadline is known, so almost none |
| kind | 0.080 | internships rank a little below scholarships |
| trust | 0.100 | an official job board is the most trusted kind of source |
| topic | 0.100 | it is about a topic the feed chose |
| **score** | **0.878** | the sum |

The feed stores this as one row: verdict, reasons, score and its breakdown, status `new`.

### `study-abroad` rejects it

The second feed wants scholarships, exchanges, summer schools and research. Its **match** stage stops at the first check: *kind
internship is not one the feed accepts (scholarship, exchange, summer_school, research, event)*. The item is not shown there, but it
**keeps a row with that reason**, so `GET /feeds/study-abroad/explain/1b3bef2a1367` can say why instead of leaving you to guess:

```json
{"feed": "study-abroad", "decision": "dropped",
 "reasons": ["match: kind internship is not one the feed accepts (scholarship, exchange, summer_school, research, event)"]}
```

Changing a feed's interests rebuilds that feed: if you added `internship` to its kinds, this row would be replaced by a verdict
and a score on the next run.

## 6. The page

The Opportunities tab asks `GET /opportunities`, which lists every item some feed keeps, **once**, with the best score, the most
favourable verdict among the feeds and the feeds that keep it. IMC's trader internship appears as:

> **Quantitative Trader Intern**
> IMC · Amsterdam, Netherlands · internship · no deadline given · **Needs a visa or permit**
> onsite in NL: needs a work permit the employer must sponsor
> `finance.quant`
> Matched: topic finance.quant. Kept by quant-internships (0.88).
> [Open the posting ↗] [Save] [I applied] [Dismiss] [More like this] [Less like this] [Details]

*Details* adds the description, why each feed kept it, and every source that reported it with its address. *Dismiss* hides it in
every feed that keeps it (and *Undo* in the toast puts it back). *More like this* teaches the feed's ranker to favour the words
and organisations in it.

Because this person may not work in the Netherlands without sponsorship, it sorts below items they can apply to directly
(the default sort, **Can apply first**), such as the Codeforces rounds and the ETH scholarship, even though its match score is high.

## Where to look when something is not as expected

| Question | Look at |
|---|---|
| What did the site actually say? | `GET /sources/greenhouse/records` or *Details* on the card |
| Why this kind, dates or topics? | `GET /corpus/items/{id}`, then [the pipeline](pipeline.md) stage by stage |
| Why is it in this feed? | `why.match` on the item, or *Why each interest kept it* |
| Why is it *not* in that feed? | `GET /feeds/{feed}/explain/{id}` |
| Why this verdict? | the reasons on the card, and [Eligibility](eligibility.md) |
| Why this score? | `why` on the item, and [Ranking](ranking.md) |
