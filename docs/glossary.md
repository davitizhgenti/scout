# Glossary and questions

## Words used in this documentation

| Word | Means |
|---|---|
| **Opportunity** | An internship, job, competition, scholarship, exchange, summer school, research position or event. In the code, an *item*. |
| **Source** | A website or file the engine reads, one folder in `sources/` (Greenhouse, Codeforces, Eurodesk ...). |
| **Connector** | A reusable way of reading data (a JSON API, an RSS feed, an HTML list, a mailbox ...). A source is a thin layer on one connector. |
| **Native record** | What a source sent, exactly as it sent it. Stored in that source's own database (`data/sources/<name>.db`). |
| **Raw log** | The append-only record of everything fetched. Everything else can be rebuilt from it. |
| **Stage** | One processing step (normalize, dedup, extract, match, eligibility, rank ...). A *plugin* in `plugins/stages/`. |
| **Corpus** | Every opportunity the engine knows, cleaned and merged, with nothing personal on it. Built once for everyone. |
| **Feed** | One reader's view of the corpus: their *interests* and, optionally, the *person* they are. Has its own verdicts, scores, marks and ranker. |
| **Interests** | What a feed is looking for: a description, topics, words, organisations, kinds and sources. See [Defining your interests](interests.md). |
| **Profile** (in the page: *person*) | Who someone is for the purpose of eligibility: citizenship, where they study, their year, where they may work. Several feeds can share one. |
| **Topic** | What an opportunity is *about* (`finance.quant`, `cs.ml`). A tree; choosing a topic includes everything under it. See [Domains and topics](domains.md). |
| **Kind** | What sort of thing it is (internship, scholarship ...). Not the same as a topic. |
| **Match** | A feed's first gate: does this belong here at all? |
| **Verdict** | A feed's judgement of whether its person can apply: `eligible`, `needs_visa` or `check_eligibility`. |
| **Sighting** | One source's report of an opportunity. An opportunity reported by three places has three sightings and is one item. |
| **Label** | Feedback you give: *More like this*, *Less like this*, *Save*, *I applied*, *Dismiss*. Belongs to a feed. |
| **Worker** | The process that fetches, processes, trains and backs up (`scout run`). |
| **API** | The server that answers questions and serves the page (`scout serve`). |
| **Preview** | The editor's dry run of a draft feed over the corpus. Saves nothing. |
| **hostd** | The home-server system this can run on. See [Hosting on hostd](hostd.md). |

## Questions

### Where do I say what I am interested in?

In a feed: in `config/feeds/<name>.yaml` (or your own copy in `personal/feeds/`), or through the API. [Defining your interests](interests.md)
covers all three.

### Why does one opportunity show up with two feed names on it?

Both feeds keep it. The page lists each opportunity once and names every feed that keeps it. Its score is the best of them and its
verdict the most favourable.

### Why is the first item something I "need a visa" for?

It should not be. The default order, **Can apply first**, puts what you can apply to above what needs a visa. If you chose **Best
match first**, the order is purely by how well it matches, whatever the verdict.

### Why is an opportunity I know exists not here?

Ask the server why: `scout feed explain NAME ITEM`, or `GET /feeds/{feed}/explain/{id}`. The usual answers: its kind is not one you
accepted; it matched none of your interests; you cannot apply (eligibility dropped it); its source is not enabled or has not been
fetched yet. Find the item's id in the corpus: `GET /corpus/items?q=words`.

### How often does it update?

Each source on its own timer (every 6 to 24 hours by default; `every: auto` adapts to how often a source changes). Processing runs every
15 minutes. A change to your interests is picked up within about a minute.

### Does it use AI?

Not a chatbot, and never to decide eligibility: that is rules. Optional small local models (embeddings, a few-shot classifier, an
entity extractor) help read text and judge closeness to your description, and they only ever suggest; a rule always has the last say.
Without the machine-learning extra the engine runs on rules alone.

### Can other people use it?

Each feed can have its own token, and the API then shows each token only its own feed. The **page** is the operator's: with
tokens it needs the operator token once per device (`/login?token=`). See [Hosting](hostd.md#the-network-boundary).

### Does it apply for me or send anything?

No. It only reads public pages (and your own mailbox if you enable that source) and links to the original posting. The only
message it sends is a deadline reminder for something you saved, and only if you configure a [notifier](configuration.md#notifiers).

### What does it cost to run?

Nothing but the machine. It is polite to sites (one request a second to a host at most, a contact address in every request) and
uses no paid service.

### How accurate is it?

Rules for eligibility are exact about what they read, but they read text with patterns, so odd wording can be missed: that is why
uncertain items get `check_eligibility` instead of being dropped, and why every verdict lists its reasons. Always read the posting.
No accuracy figure is claimed here: measuring it against hand-checked postings is planned work, not done.

### How do I add a source, a topic or a new kind of processing?

A source: `scout new-source NAME` ([Writing plugins](plugins.md)). A topic: add it to `config/domains.yaml` ([Domains and topics](domains.md)).
A stage or format: `scout new-plugin`.

### I broke something. How do I start over?

Your database is the only state. `scout process --all` rebuilds the corpus and every feed from the sources' databases without fetching. A backup of
`scout.db` restores everything including your marks ([Operations](operations.md#backups-and-restore)).
