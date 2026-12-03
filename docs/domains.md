# Domains and topics

A **kind** says what sort of thing an opportunity is (internship, scholarship, competition ...). A **topic** says what it is
**about** (quantitative finance, machine learning, volunteering ...). Feeds choose topics; the corpus tags every item with
them once, so adding a feed does not re-read anything.

The vocabulary is `config/domains.yaml`, a tree. A topic is addressed by its dotted path, and choosing one covers everything
below it:

```yaml
domains:
  finance:
    title: Finance and trading
    description: Markets, trading, investing and financial services.
    keywords: [finance, financial services]
    children:
      quant:
        title: Quantitative finance
        description: Quantitative trading and research, market making, derivatives and systematic strategies.
        keywords: [quantitative trader, market making, derivatives, algorithmic trading, volatility]
```

`finance.quant` is a topic; a feed choosing `finance` receives it and everything else under `finance`. `scout domains` lists the
whole tree with how many items each topic currently has, and `GET /domains` returns the same.

| Field | Meaning |
|---|---|
| `title` | Human name. |
| `description` | One sentence on what belongs here. Used to match by meaning when the ML extra is installed. |
| `keywords` | Whole-word, case-insensitive. Keep them specific: `python` would tag half the internet, `quantitative trader` will not. |
| `children` | Narrower topics. Ids are lowercase letters, digits and underscores. |

## How an item gets its topics

The **topics** [stage](pipeline.md#6-topics-what-it-is-about) scores every topic against the item: each distinct keyword in the
title, the organisation or the source's tags counts 3, and each distinct keyword found only in the description counts 1 (up to
5). A topic is assigned at a score of 2 or more, and at most `max_topics` (default 4) are kept, best first. Topics a source
already set are kept. If the vocabulary file is missing the stage does nothing, so items simply have no topics.

!!! note
    Topic tagging is keyword-based for now. An item that never uses a topic's words is not tagged with it, and a feed
    can still reach it through its own keywords or its description. Matching topics by meaning (embeddings) is planned.

## Sources and topics

A source's manifest may list the `domains` it is about (`domains: [finance, cs]`). A feed can then read only the sources
about its topics (`sources: {domains: [finance]}`), instead of naming each source. `scout check` rejects a topic that is not in
the vocabulary.

## Adding a topic

Add it to `config/domains.yaml` and run `scout check`. New items are tagged on the next processing run; to tag what is already
stored, run `scout process --all` (it rebuilds items from the sources' databases and fetches nothing).
