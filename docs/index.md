# Scout

A self-hosted engine that finds opportunities (internships, competitions, scholarships, exchanges, research programmes,
summer schools, jobs) from many sources **once**, then lets any number of **feeds** (one per person and interest) filter, check
and rank them. Each feed is served through its own token on **one local API**.

It does not use chatbots or LLMs, and it is built against the attention economy: it borrows the machinery of social feeds
(predicted actions, a composed list, a little exploration) but aims it at what you apply to, and delivers a short
[list](page.md) that ends. It interrupts you only for a deadline on something you saved. Calendars, feed readers and
scripts are clients of the same API; `/sources/{name}/records` shows the raw data each source fetched.

## What it does, end to end

1. **Collects** from the sources you enable: job boards (Greenhouse, Lever, Ashby), contest lists (Codeforces, CLIST), curated
   lists (SimplifyJobs, Eurodesk), SIROP, your own mailbox, and a file of programmes you maintain by hand.
2. **Cleans and merges**, once for everyone: the same opportunity reported by three places becomes one item with three
   sightings, with deadlines, degree levels, nationality and visa wording read from the text, and **topics** (what it is about).
3. **Matches each feed's interests**: a feed says what it wants (topics, keywords, organisations, a description in plain
   words, kinds, sources) and only the opportunities that fit get in.
4. **Judges eligibility against the person** the feed is for (their [profile](feeds.md#a-profile): citizenship, where they
   study, their year, where they may work). Each item gets a verdict (`eligible`, `needs_visa`, `check_eligibility`) with the
   reasons, or is dropped if they clearly can't apply.
5. **Ranks** what is left, per feed, by how likely you are to apply, balanced across your [goals](feeds.md#goals), with an
   explained score; it learns from what you save, apply to and win. See [Ranking](ranking.md).
6. **Plans** paths towards each goal that has a [playbook](plans.md): a real opportunity per step, in deadline order.
7. **Shows** a live, filterable [list](page.md) that adapts to any device and installs as an app, and each feed as JSON, an iCalendar
   subscription or an Atom feed.

## Where to read next

| If you want to... | Read |
|---|---|
| Install it and see data within minutes | [Getting started](getting-started.md) |
| Say what you are interested in | [Defining your interests](interests.md) |
| Use the web page | [The web page](page.md) |
| See what happens to one real opportunity | [A tour of one opportunity](tour.md) |
| Understand how the pieces fit | [Architecture](architecture.md) |
| Set up a feed for yourself or someone else | [Feeds and profiles](feeds.md) |
| Choose what opportunities are about | [Domains and topics](domains.md) |
| Know exactly what happens to an opportunity | [The processing pipeline](pipeline.md) |
| Understand why an item is `needs_visa` or was dropped | [Eligibility](eligibility.md) |
| Understand a score, or how labels change it | [Ranking and learning](ranking.md) |
| Configure it | [Configuration](configuration.md) |
| Call the API | [API reference](api.md) |
| Run a command | [Command-line reference](cli.md) |
| See every field of every item and source | [Data reference](schema.md) |
| Add a source, a stage or a format | [Writing plugins](plugins.md) |
| Run it on a server, back it up, fix it | [Operations](operations.md) |
| Run it as a service on a hostd machine, with the GPU | [Hosting on hostd](hostd.md) |
| Look up a word, or a common question | [Glossary and questions](glossary.md) |
| Look up one plugin | [Plugin reference](reference/index.md) |

## Design in five rules

1. **One API, pull only.** Data leaves through one API, per feed. The engine never pushes.
2. **A small engine that knows nothing specific.** No website, processing step or output format lives in `scout/`; they are
   plugins in folders. See [Architecture](architecture.md#layers-and-the-dependency-rule).
3. **Rules decide what is eligible, models decide the order.** A model can never override a hard rule. Machine-learning
   parts are optional extras; the engine runs on rules alone.
4. **Everything is explained.** A score comes with its components, a verdict with its reasons, a rejection with its reason,
   an item with every source that reported it and the original record each one sent.
5. **Fail small.** A source, stage or feed that breaks is logged and skipped; the rest of the run continues. A source that
   returns nothing three times in a row is flagged in [`/health`](api.md#operations).

## What it does not do

Chat, push notifications, open-ended web crawling, headless-browser scraping by default, or hosting strangers: feeds are made by
whoever runs the installation, the page has no login, and neither it nor the tokens are a substitute for a VPN or reverse proxy. Everything
it fetches is public (or arrives in your own mailbox), it is polite to every host, and it only ever links to the original
posting. See [Operations](operations.md#being-a-good-citizen).
