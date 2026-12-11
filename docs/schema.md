# Data reference

## The normalised Item

What `/corpus/items` and `/feeds/{feed}/items` return for every opportunity, whatever its source.

| Field | Type | Notes |
|---|---|---|
| id | string | stable hash of the canonical URL (of the source and title when there is no URL) |
| url | string | the original posting; empty for hand-written programmes with no page yet |
| title | string | name of the opportunity |
| source | string | which source (and board or feed) first reported it, e.g. greenhouse:imc |
| org | string \| null | organisation offering it |
| kind | string \| null | see Kinds |
| description | string | full text, cleaned of HTML; includes details a source added (dates, stipend, eligibility wording) |
| location | string \| null | where it takes place, as the source wrote it |
| country | string \| null | ISO code derived from the location (or given by the source) |
| remote | boolean \| null | true remote, false onsite, null unknown |
| deadline | date \| null | application deadline; null when unknown |
| starts | date \| null | start date; null when unknown |
| level | list[string] | degree levels it is open to, see Levels |
| eligibility | object | what was read from the text, plus the verdict and reasons: see Eligibility keys |
| tags | list[string] | source tags plus the verdict and derived tags |
| topics | list[string] | subject areas the text is about, from config/domains.yaml (finance.quant, cs.ml ...) |
| score | number \| null | 0-1 ranking score; null before ranking |
| why | object | score components, matched terms and every ranking feature |
| explore | boolean | an uncertain pick reserved so your labels teach the ranker something new |
| serves | list[string] |  |
| position | integer \| null |  |
| slot | string \| null |  |
| status | string | new \| saved \| applied \| dismissed, set by labelling |
| first_seen | date-time \| null | when the engine first saw it (UTC) |
| last_seen | date-time \| null | when a source last reported it (UTC) |
| simhash | integer \| null | near-duplicate fingerprint of title and organisation (shown as 16 hex digits by the API) |
| sightings | list[object] | every place that reported it (the API adds each source's native record) |

## Kinds

| Value | Meaning |
|---|---|
| job | a regular job |
| internship | internship, traineeship or placement |
| competition | contest, hackathon, olympiad, datathon |
| scholarship | scholarship, grant or bursary |
| exchange | exchange semester or study abroad |
| summer_school | summer or winter school |
| research | research fellowship, thesis project or lab placement |
| event | webinar, workshop, fair or talk |

## Statuses

| Value | Meaning |
|---|---|
| new |  |
| saved |  |
| applied |  |
| dismissed |  |
| interview |  |
| accepted |  |
| won |  |
| rejected |  |

## Outcomes

| Value | Meaning |
|---|---|
| interview | you were invited to interview (sets status) |
| accepted | you got it: offer or admission (sets status) |
| won | you won it (sets status) |
| rejected | you applied and it did not work out (sets status) |

## Slots

| Value | Meaning |
|---|---|
| core | one of the best matches for your goals |
| stretch | outside your goals, worth a look: an adjacent field or a bigger reach |
| explore | an uncertain pick the ranker is testing, to learn what you like |

## Levels

| Value | Meaning |
|---|---|
| bachelor | open to bachelor's students |
| master | open to master's students |
| phd | doctoral level |
| postdoc | postdoctoral level |
| school | for school pupils (never fits a university student) |
| any | no level restriction |

## Labels

| Value | Meaning |
|---|---|
| up | good suggestion (teaches the ranker) |
| down | bad suggestion (teaches the ranker) |
| saved | keep for later (sets status) |
| applied | you applied (sets status) |
| dismissed | hide it (sets status) |
| interview | you were invited to interview (sets status) |
| accepted | you got it: offer or admission (sets status) |
| won | you won it (sets status) |
| rejected | you applied and it did not work out (sets status) |
| new | put it back as if untouched (undo; sets status) |

## Verdicts

| Value | Meaning |
|---|---|
| eligible | nothing stands in the way |
| needs_visa | possible, but a work permit or visitor visa is needed |
| check_eligibility | the wording is ambiguous: read the call |

## Derived tags

| Value | Meaning |
|---|---|
| for_you | aimed at your nationality or region, or reachable through your university |
| no_sponsorship | the posting refuses visa sponsorship or wants an existing right to work |
| outside_region | onsite outside your configured region |

## Eligibility keys

| Value | Meaning |
|---|---|
| citizenship | nationality the posting requires: EU, US, GB or BG |
| enrolment | where the applicant must be enrolled: EU or BG |
| open_to_all | true when all nationalities are explicitly welcome |
| targets | groups the call is aimed at: GE (Georgians), EAP (Eastern Partnership) |
| ambiguous_eu | true when it says 'EU students' without saying citizenship or enrolment |
| exchange | exchange routes mentioned: erasmus, isep, bilateral |
| clearance | true when a security clearance is required |
| visa_support | true when visa or travel costs are said to be covered |
| work_authorization | existing right to work required: US, GB or EU |
| no_sponsorship | true when visa sponsorship is refused |
| year_min | minimum year of study (1-4) |
| final_year | true when only final-year students may apply |
| graduate_role_year | graduating class a full-time graduate role is for |
| graduation | [first, last] graduation years accepted |
| countries | ISO codes when a location names several countries (set by normalize) |
| verdict | eligibility verdict, one of the VERDICTS (set by the eligibility stage) |
| reasons | human-readable reasons behind the verdict (set by the eligibility stage) |

## Sources

Concrete providers, one folder each in `sources/`.

| Source | Title | Connector | Fields |
|---|---|---|---|
| [ashby](reference/sources/ashby.md) | Ashby job boards | json_api | 17 |
| [clist](reference/sources/clist.md) | CLIST contests | json_api | 12 |
| [codeforces](reference/sources/codeforces.md) | Codeforces contests | json_api | 18 |
| [eurodesk](reference/sources/eurodesk.md) | Eurodesk Opportunity Finder | rss | 6 |
| [greenhouse](reference/sources/greenhouse.md) | Greenhouse job boards | json_api | 22 |
| [himalayas](reference/sources/himalayas.md) | Himalayas remote jobs | json_api | 20 |
| [lever](reference/sources/lever.md) | Lever job postings | json_api | 19 |
| [simplify_internships](reference/sources/simplify_internships.md) | SimplifyJobs internship list | json_api | 15 |
| [sirop_feed](reference/sources/sirop_feed.md) | SIROP saved-search feeds | html_list | 5 |
| [sirop_search](reference/sources/sirop_search.md) | SIROP public projects | html_list | 15 |

## Connectors

Reusable ways of reading data in `plugins/connectors/`.

| Connector | Title | Provides | Used by |
|---|---|---|---|
| [curated_file](reference/connectors/curated_file.md) | Curated programmes (hand-maintained file) | YamlListReader | - |
| [html_list](reference/connectors/html_list.md) | Web pages | PageLoader, ListingReader | sirop_feed, sirop_search |
| [json_api](reference/connectors/json_api.md) | JSON API | JsonReader | ashby, clist, codeforces, greenhouse, himalayas, lever, simplify_internships |
| [mailbox](reference/connectors/mailbox.md) | Mailbox newsletters (IMAP) | MailboxReader, split_newsletter | - |
| [push](reference/connectors/push.md) | Pushed items (POST /ingest) | - | - |
| [rss](reference/connectors/rss.md) | RSS and Atom feeds | RssReader | eurodesk |

## Stages

Processing steps in `plugins/stages/`; they share Item fields, never code.

| Stage | Title | Reads | Writes |
|---|---|---|---|
| [classify](reference/stages/classify.md) | Classify kind | title, description, kind, source | kind |
| [dedup](reference/stages/dedup.md) | Deduplicate | id, url, title, org, source, country, deadline, first_seen, last_seen, sightings | id, url, title, source, org, kind, description, location, country, remote, deadline, starts, level, tags, topics, eligibility, simhash, first_seen, last_seen, sightings |
| [eligibility](reference/stages/eligibility.md) | Eligibility | deadline, source, title, level, eligibility, country, remote, kind, tags | tags, eligibility |
| [embed](reference/stages/embed.md) | Embed (ML) | id, title, org, description | - |
| [extract](reference/stages/extract.md) | Extract dates, levels and eligibility | title, description, deadline, starts, level, eligibility | deadline, starts, level, eligibility |
| [goals](reference/stages/goals.md) | Goals served | kind, topics, title, org, description | serves |
| [match](reference/stages/match.md) | Match interests | title, org, description, kind, source, topics | - |
| [normalize](reference/stages/normalize.md) | Normalize | url, title, description, org, kind, deadline, starts, level, tags, location, country, remote, sightings | id, url, title, description, org, kind, deadline, starts, level, tags, location, country, remote, eligibility, sightings |
| [rank](reference/stages/rank.md) | Rank | id, title, org, description, kind, deadline, country, remote, source, sightings, tags, status, eligibility | score, why, explore |
| [rerank](reference/stages/rerank.md) | Compose the list | score, serves, org, source, kind, topics, status, title | position, slot, explore, why |
| [topics](reference/stages/topics.md) | Topics | title, org, description, tags, topics | topics |

## Formats

| Format | Title | Media type |
|---|---|---|
| [atom](reference/formats/atom.md) | Atom feed | application/atom+xml; charset=utf-8 |
| [ics](reference/formats/ics.md) | iCalendar feed | text/calendar; charset=utf-8 |

_Generated by `scout docs` from `plugin.yaml` and `schema.py`; edit those, not this file._
