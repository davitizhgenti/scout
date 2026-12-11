"""The shapes the API returns. They are the API's documentation: the OpenAPI spec (/docs,
/openapi.json) and docs/api.md are generated from these descriptions.

Dates are ISO 8601 strings (`2026-12-16`, `2026-11-06T08:00:00Z`) so the JSON looks the same
whatever client reads it. Free-form parts (a source's native record, the score breakdown) are
plain objects: their layout is published per source by GET /sources/{name} and GET /schema.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from scout.core.vocab import Label, Status

Obj = dict[str, Any]


class Open(BaseModel):
    """A response model that keeps fields it does not list (so new fields never break clients)."""

    model_config = ConfigDict(extra="allow")


# -- items ---------------------------------------------------------------------------------------

class EligibilitySummary(BaseModel):
    verdict: str | None = Field(None, description="eligible, needs_visa or check_eligibility; null for items the eligibility stage has not judged")
    reasons: list[str] = Field([], description="Plain-language reasons behind the verdict")


class ItemSummary(Open):
    """One opportunity as listed in the feed."""

    id: str = Field(description="Stable id: a hash of the canonical URL (or source and title when there is no URL)")
    title: str = Field(description="Name of the opportunity")
    org: str | None = Field(None, description="Organisation offering it")
    kind: str | None = Field(None, description="job, internship, competition, scholarship, exchange, summer_school, research or event")
    url: str = Field(description="The original posting. Empty for hand-written programmes with no page yet")
    deadline: str | None = Field(None, description="Application deadline (YYYY-MM-DD); null when unknown")
    starts: str | None = Field(None, description="Start date (YYYY-MM-DD); null when unknown")
    location: str | None = Field(None, description="Where it takes place, as the source wrote it")
    country: str | None = Field(None, description="ISO country code of the location")
    remote: bool | None = Field(None, description="true remote, false onsite, null unknown")
    level: list[str] = Field([], description="Degree levels it is open to: bachelor, master, phd, postdoc, school, any")
    tags: list[str] = Field([], description="Source tags plus the verdict (eligible ...) and derived tags (for_you, no_sponsorship, outside_region)")
    topics: list[str] = Field([], description="What it is about, from the topic vocabulary (GET /domains): finance.quant, cs.ml ...")
    score: float | None = Field(None, description="Ranking score from 0 to 1; null before the rank stage has run")
    eligibility: EligibilitySummary
    why: Obj = Field({}, description="What the score is made of: `value` (apply, save, dismiss, urgency, eligibility), `rules` (the fit: relevance, taxonomy, goal, kind, trust, topic), scorer, matched terms, org_prior, `learned` head probabilities once trained, `list` (its place: adjusted score, slot, exploration odds) and `match`")
    explore: bool = Field(False, description="An exploration pick: the ranker is testing it, so your answer teaches it the most")
    serves: list[str] = Field([], description="Ids of the profile's goals it serves")
    position: int | None = Field(None, description="Its place in the feed's composed list; null once you acted on it")
    slot: str | None = Field(None, description="Why it holds a digest place: core, stretch (outside your goals) or explore; null below the digest")
    sources: list[str] = Field([], description="Every source that reported it, e.g. greenhouse:imc")
    status: Status = Field("new", description="Your status for it; set by labelling")
    first_seen: str | None = Field(None, description="When the engine first saw it (UTC)")


class FeedResponse(BaseModel):
    generated_at: str = Field(description="When this response was produced (UTC)")
    count: int = Field(description="Number of items returned")
    items: list[ItemSummary] = Field(description="Items in the feed's composed order")


class ItemListEntry(ItemSummary):
    source: str = Field(description="The source (and board or feed) the item was first built from")


class ItemsResponse(BaseModel):
    total: int = Field(description="Items matching the filters, ignoring paging")
    offset: int = Field(description="Items skipped")
    count: int = Field(description="Items in this page")
    items: list[ItemListEntry] = Field(description="The page of items, each with a `source` field")


class SourceCard(BaseModel):
    plugin: str = Field(description="The source plugin, e.g. greenhouse")
    instance: str = Field(description="The configured entry that fetched it (its name in pipeline.yaml)")
    title: str = Field(description="Human name of the source")
    homepage: str | None = Field(None, description="The site's address")
    access: str = Field(description="api, rss, html, email, file or push")
    terms: str | None = Field(None, description="Attribution or link-back rules to respect")


class Sighting(BaseModel):
    source: str = Field(description="The item source string this report maps to, e.g. greenhouse:imc")
    url: str = Field(description="Address given by that source")
    seen_at: str = Field(description="When this source last reported it (UTC)")
    instance: str | None = Field(None, description="Configured source entry that fetched the record")
    source_info: SourceCard | None = Field(None, description="Who that source is")
    schema_version: int | None = Field(None, description="Version of the source's record layout the record follows")
    record_last_seen: str | None = Field(None, description="When that source last reported it (UTC)")
    record: Obj | None = Field(None, description="The source's NATIVE record, exactly as it provided it; its fields are documented by GET /sources/{name}")


class LabelEntry(BaseModel):
    label: Label = Field(description="The label given")
    at: str = Field(description="When you gave it (UTC)")


class ItemDetail(Open):
    """Everything known about one opportunity."""

    id: str = Field(description="Stable id: a hash of the canonical URL (or source and title when there is no URL)")
    url: str = Field(description="The original posting; empty for hand-written programmes with no page yet")
    title: str = Field(description="Name of the opportunity")
    source: str = Field(description="The source the item was first built from")
    org: str | None = Field(None, description="Organisation offering it")
    kind: str | None = Field(None, description="job, internship, competition, scholarship, exchange, summer_school, research or event")
    description: str = Field("", description="Full text, cleaned of HTML; includes details a source added (dates, stipend, eligibility wording)")
    location: str | None = Field(None, description="Where it takes place, as the source wrote it")
    country: str | None = Field(None, description="ISO country code of the location")
    remote: bool | None = Field(None, description="true remote, false onsite, null unknown")
    deadline: str | None = Field(None, description="Application deadline (YYYY-MM-DD); null when unknown")
    starts: str | None = Field(None, description="Start date (YYYY-MM-DD); null when unknown")
    level: list[str] = Field([], description="Degree levels it is open to: bachelor, master, phd, postdoc, school, any")
    eligibility: Obj = Field({}, description="What was read from the text (citizenship, enrolment, year_min, graduation, exchange, visa_support ...) plus the verdict and reasons. Keys are listed under GET /schema -> vocabularies.eligibility_keys")
    tags: list[str] = Field([], description="Source tags plus the verdict and derived tags (for_you, no_sponsorship, outside_region)")
    topics: list[str] = Field([], description="What it is about, from the topic vocabulary (GET /domains)")
    feed: str | None = Field(None, description="The feed this view of the item belongs to")
    score: float | None = Field(None, description="This feed's ranking score from 0 to 1; null before the rank stage has run")
    why: Obj = Field({}, description="Full score breakdown including `features`, every number the ranker used, and `match`: which of the feed's interests let it in")
    explore: bool = Field(False, description="An exploration pick: the ranker is testing it, so your answer teaches it the most")
    serves: list[str] = Field([], description="Ids of the profile's goals it serves")
    position: int | None = Field(None, description="Its place in the feed's composed list")
    slot: str | None = Field(None, description="core, stretch or explore when it holds a digest place")
    status: str = Field("new", description="new, saved, applied, interview, accepted, won, rejected or dismissed")
    first_seen: str | None = Field(None, description="When the engine first saw it (UTC)")
    last_seen: str | None = Field(None, description="When a source last reported it (UTC)")
    simhash: str | None = Field(None, description="64-bit near-duplicate fingerprint of title and organisation, hex")
    sources: list[str] = Field([], description="Every source string that reported it")
    sightings: list[Sighting] = Field([], description="One entry per source that reported it, each with that source's native record")
    labels: list[LabelEntry] = Field([], description="Your feedback on it, oldest first")
    has_embedding: bool = Field(False, description="Whether the embed stage stored a vector for it")


class DigestEntry(ItemSummary):
    feed: str = Field(description="The feed that suggested it")
    label: str | None = Field(None, description="What you did with it since the digest showed it; null while open")


class DigestResponse(BaseModel):
    id: int = Field(description="The digest's id, for marking it done")
    scope: str = Field(description="feed:<name> or profile:<name>")
    period: str = Field(description="The day or week it covers: 2026-12-11, 2026-W50a, 2026-W50")
    created: str = Field(description="When it was made (UTC)")
    done: bool = Field(description="Every item answered, or marked done")
    remaining: int = Field(description="Items still without an answer")
    items: list[DigestEntry] = Field(description="The suggestions, in order: core places first, then stretch, then explore")


class PathStep(BaseModel):
    step: str = Field(description="The playbook step's id")
    title: str = Field(description="What the step is for")
    optional: bool = Field(description="Whether a path may leave it out")
    item: ItemSummary | None = Field(None, description="The opportunity that fills it; null when nothing fits yet")


class PathView(BaseModel):
    id: int | None = Field(None, description="Set on the path you follow")
    score: float | None = Field(None, description="How good the path is: its items' scores, less gaps and skipped steps")
    why: str = Field("", description="How many steps are filled, and which have nothing yet (for a followed path: why it was last replanned)")
    steps: list[PathStep] = Field(description="One per playbook step, in order")


class GoalPathsView(BaseModel):
    goal: str = Field(description="The goal's id")
    title: str = Field(description="The goal in your words")
    target_date: str | None = Field(description="When you want to have reached it (YYYY-MM-DD)")
    playbook: str | None = Field(description="The playbook its paths follow")
    problem: str = Field("", description="Why there are no paths: no playbook, no date, an unknown playbook")
    following: PathView | None = Field(None, description="The path you follow, if any")
    replanned: str = Field("", description="Why the followed path just changed, if it did")
    suggestions: list[PathView] = Field([], description="Paths to choose from, best first, when you follow none")


class PathsResponse(BaseModel):
    profile: str = Field(description="The profile the paths are for")
    goals: list[GoalPathsView] = Field(description="Each of its goals, in the profile's order")


class FollowIn(BaseModel):
    steps: list[tuple[str, str | None]] = Field(description="The path to follow: [step id, item id or null] for every step, as suggested")


class LabelResult(BaseModel):
    id: str = Field(description="The labelled item's id")
    label: str = Field(description="The label recorded")
    status: str = Field(description="The item's status after labelling: saved, applied and dismissed change it; up and down do not")


class IngestResult(BaseModel):
    accepted: int = Field(description="Items received")
    new: int = Field(description="Of those, how many were not stored before")


# -- sources and plugins --------------------------------------------------------------------------

class SourceSummary(BaseModel):
    name: str = Field(description="Plugin name: what `use:` takes in pipeline.yaml")
    category: Literal["source", "connector"] = Field(description="source: a real site; connector: a reusable way of reading data that also works as a source")
    connector: str | None = Field(None, description="For a source: the connector whose Reader it reads with")
    aliases: list[str] = Field([], description="Former names still accepted in pipeline.yaml and in URLs")
    title: str = Field(description="Human name of the source")
    description: str = Field("", description="What it is, who runs it and what it gives us")
    access: str = Field(description="api, rss, html, email, file or push")
    homepage: str | None = Field(None, description="The site's address")
    status: Literal["stable", "experimental"] = Field(description="experimental until checked against live responses")
    requires_solver: bool = Field(description="Needs FlareSolverr (pages behind a Cloudflare challenge)")
    auth_env: list[str] = Field(description="Environment variables it needs")
    auth_ok: bool = Field(description="Whether all of them are set")
    default_every: str = Field(description="Refresh interval when pipeline.yaml gives none")
    kinds: list[str] = Field(description="Item kinds it produces; empty means any")
    schema_version: int = Field(description="Version of its record layout")
    fields: int = Field(description="Number of native fields it provides")
    configured: list[str] = Field(description="Names of the pipeline.yaml entries using it; empty when it is not configured")
    records: int = Field(description="Native records stored for it")


class SourcesResponse(BaseModel):
    sources: list[SourceSummary] = Field(description="Concrete sources (real sites)")
    connectors: list[SourceSummary] = Field(description="Connectors that can also be used directly as sources")
    items: int = Field(description="Items stored")
    visible: int = Field(description="Items the default feed shows (not dismissed, not expired)")


class InstanceStatus(BaseModel):
    name: str = Field(description="Entry name in pipeline.yaml")
    every: str | None = Field(None, description="Refresh interval from pipeline.yaml, if set (a duration like 6h, or auto)")
    params: Obj = Field(description="Parameters from pipeline.yaml")
    last_success: str | None = Field(None, description="Last run that worked (UTC)")
    last_count: int | None = Field(None, description="Records the last run returned")
    last_error: str | None = Field(None, description="Error of the last run, when it failed")
    flagged: bool = Field(description="True after three empty or failed runs in a row")
    records: int = Field(description="Native records stored for it")
    items: int = Field(description="Items stored from it")


class FieldInfo(BaseModel):
    field: str = Field(description="Field name in the native record")
    type: str = Field(description="Its type")
    required: bool = Field(description="Whether every record must have it")
    description: str = Field(description="What it holds")
    fill_rate: float = Field(description="Share of stored records in which the field has a value (0-1)")


class SourceDetail(SourceSummary):
    manifest: Obj = Field(description="The plugin.yaml manifest")
    record_schema: Obj = Field(description="JSON Schema of the native records")
    params_schema: Obj = Field(description="JSON Schema of the parameters accepted in pipeline.yaml")
    fields_table: list[FieldInfo] = Field(description="Each native field with its type, description and fill rate")
    sample_size: int = Field(description="Records the fill rates were computed from")
    example_record: Obj | None = Field(None, description="The most recent stored record")
    instances: list[InstanceStatus] = Field(description="The pipeline.yaml entries using this source, with their health; empty when it is not configured")


class StoredRecord(BaseModel):
    instance: str = Field(description="Configured source entry that fetched it")
    item_source: str = Field(description="The item source string the record maps to, e.g. greenhouse:imc")
    url: str = Field(description="The posting's address (empty for hand-written entries)")
    schema_version: int = Field(description="Version of the record layout")
    first_seen: str = Field(description="When this record was first stored (UTC)")
    last_seen: str = Field(description="When a fetch last returned it (UTC)")
    record: Obj = Field(description="The native record")


class RecordsResponse(BaseModel):
    total: int = Field(description="Records matching, ignoring paging")
    offset: int = Field(description="Records skipped")
    count: int = Field(description="Records in this page")
    records: list[StoredRecord] = Field(description="Most recently seen first")


class PluginsResponse(BaseModel):
    connectors: list[Obj] | None = Field(None, description="Manifest, parameters, used_by and configured for each connector")
    stages: list[Obj] | None = Field(None, description="Manifest (reads, writes, drops_items ...), parameters and enabled for each stage")
    formats: list[Obj] | None = Field(None, description="Manifest, parameters and enabled for each format")


class SchemaResponse(BaseModel):
    item: Obj = Field(description="JSON Schema of the normalised Item")
    vocabularies: dict[str, dict[str, str]] = Field(description="kinds, statuses, levels, labels, verdicts, derived_tags, eligibility_keys: each value with its meaning")
    sources: dict[str, Obj] = Field(description="Every source and connector: title, access, schema_version and the JSON Schema of its records")


# -- health ----------------------------------------------------------------------------------------

class SourceHealth(BaseModel):
    last_success: str | None = Field(None, description="Last run that worked (UTC)")
    last_count: int | None = Field(None, description="Records the last run returned")
    last_error: str | None = Field(None, description="Error of the last run, when it failed")
    items: int = Field(description="Items stored from it")
    flagged: bool = Field(description="True after three empty or failed runs in a row")
    interval_s: float | None = Field(None, description="Current polling interval in seconds for sources set to every: auto")


class JobHealth(BaseModel):
    last_run: str | None = Field(None, description="When the job last finished (UTC)")
    ok: bool | None = Field(None, description="Whether that run worked; null if it never ran")
    last_success: str | None = Field(None, description="When it last worked (UTC)")


class FeedHealth(JobHealth):
    scorer: Obj = Field(description="Which scorer is live for this feed (rules or learned) and the numbers behind the last promotion decision")


class HealthResponse(BaseModel):
    status: Literal["ok", "stale"] = Field(description="stale when the process job has not succeeded in the last 6 hours (the response is then HTTP 503)")
    items: int = Field(description="Items stored")
    device: str = Field(description="cuda or cpu, as chosen by the worker")
    sources: dict[str, SourceHealth] = Field(description="Health of each configured source entry, by name")
    jobs: dict[str, JobHealth] = Field(description="process, train and backup")
    feeds: dict[str, FeedHealth] = Field({}, description="When each feed's stages last ran, whether that worked and its live scorer, by feed name")


# -- feeds, corpus, domains ----------------------------------------------------------------------

class FeedInfo(BaseModel):
    origin: Literal["config", "personal"] = Field("config", description="config: a shared file in config/feeds; personal: your own, in personal/feeds (where the page saves)")
    editable: bool = Field(False, description="Whether this feed can be changed or deleted through the API")
    name: str = Field(description="The feed's id: its file name in config/feeds")
    title: str = Field(description="Name shown in listings and calendars")
    description: str = Field("", description="What the feed is for")
    profile: str | None = Field(None, description="The profile whose eligibility facts it uses; null = no eligibility check")
    topics: list[str] = Field([], description="Topics it chose")
    kinds: list[str] = Field([], description="Kinds it accepts; empty = any")
    sources: list[str] | None = Field(None, description="Configured sources it reads; null = all")
    items: int = Field(description="Opportunities it currently shows (kept by its gates and eligibility)")
    dropped: int = Field(description="Opportunities it considered and rejected; GET /feeds/{feed}/explain/{id} says why")
    verdicts: dict[str, int] = Field({}, description="Kept items by verdict: eligible, needs_visa, check_eligibility")
    last_processed: str | None = Field(None, description="When its stages last ran (UTC)")
    scorer: Obj = Field({}, description="Which scorer ranks it: the rules, or a learned model once it beats them")


class FeedsResponse(BaseModel):
    count: int = Field(description="Feeds you may see: all of them for the operator token, only its own for a feed token")
    feeds: list[FeedInfo] = Field(description="The feeds")


class FeedDetail(FeedInfo):
    definition: Obj = Field(description="Its definition as written (interests, kinds, sources, overrides) plus the profile's")
    labels: dict[str, int] = Field({}, description="How many of each label this feed has been given")


class Explanation(BaseModel):
    feed: str = Field(description="The feed asked")
    id: str = Field(description="The item's id")
    title: str = Field(description="The item's title")
    decision: Literal["kept", "dropped", "pending"] = Field(description="kept: it is in the feed. dropped: a gate or stage rejected it. pending: the feed has not processed it yet")
    verdict: str | None = Field(None, description="eligible, needs_visa or check_eligibility, for a kept item with a profile")
    reasons: list[str] = Field([], description="Why: the eligibility reasons for a kept item, the rejecting gate's reason for a dropped one")
    topics: list[str] = Field([], description="The item's topics (from the corpus)")
    score: float | None = Field(None, description="The feed's score, when kept")
    why: Obj = Field({}, description="The score breakdown, including `match`: the interest that let it in")
    tags: list[str] = Field([], description="Tags this feed added")
    status: str | None = Field(None, description="new, saved, applied or dismissed, in this feed")


class CorpusItem(BaseModel):
    id: str = Field(description="Stable id: a hash of the canonical URL")
    title: str = Field(description="Name of the opportunity")
    org: str | None = Field(None, description="Organisation offering it")
    kind: str | None = Field(None, description="job, internship, competition, scholarship, exchange, summer_school, research or event")
    url: str = Field(description="The original posting; empty for hand-written programmes with no page yet")
    deadline: str | None = Field(None, description="Application deadline (YYYY-MM-DD); null when unknown")
    starts: str | None = Field(None, description="Start date (YYYY-MM-DD); null when unknown")
    location: str | None = Field(None, description="Where it takes place, as the source wrote it")
    country: str | None = Field(None, description="ISO country code of the location")
    remote: bool | None = Field(None, description="true remote, false onsite, null unknown")
    level: list[str] = Field([], description="Degree levels it is open to: bachelor, master, phd, postdoc, school, any")
    tags: list[str] = Field([], description="Source tags: nothing a feed decided")
    topics: list[str] = Field([], description="What it is about, from the topic vocabulary")
    sources: list[str] = Field([], description="Every source that reported it")
    first_seen: str | None = Field(None, description="When the engine first saw it (UTC)")


class CorpusResponse(BaseModel):
    total: int = Field(description="Items matching the filters, ignoring paging")
    offset: int = Field(description="Items skipped")
    count: int = Field(description="Items in this page")
    items: list[CorpusItem] = Field(description="The page of items")


class CorpusItemDetail(Open):
    """An item without any feed's opinion: the same fields as a feed's detail minus score, why, explore, status and labels."""

    id: str = Field(description="Stable id: a hash of the canonical URL")
    title: str = Field(description="Name of the opportunity")
    url: str = Field(description="The original posting")
    topics: list[str] = Field([], description="What it is about, from the topic vocabulary")


class TopicInfo(BaseModel):
    id: str = Field(description="Dotted path: finance.quant. Choosing a topic covers everything below it")
    title: str = Field(description="Human name")
    description: str = Field(description="What belongs here, in one sentence")
    keywords: list[str] = Field(description="Words that assign the topic to an item")
    parent: str | None = Field(None, description="The broader topic, if any")
    items: int = Field(0, description="Items currently tagged with it or anything below it")


class DomainsResponse(BaseModel):
    count: int = Field(description="Topics in the vocabulary")
    topics: list[TopicInfo] = Field(description="Every topic, broad ones before the narrower ones under them")


# -- all feeds on one page ---------------------------------------------------------------------------

class FeedMembership(BaseModel):
    feed: str = Field(description="A feed that keeps this item")
    verdict: str | None = Field(None, description="That feed's verdict: eligible, needs_visa or check_eligibility; null when the feed has no profile")
    reasons: list[str] = Field([], description="Why that verdict")
    score: float | None = Field(None, description="That feed's score (0-1)")
    status: Status = Field("new", description="The item's status in that feed")
    match: str | None = Field(None, description="Which of that feed's interests let the item in")


class OpportunityEntry(ItemSummary):
    feeds: list[FeedMembership] = Field(description="Every feed that keeps the item, best score first")
    source: str = Field(description="The source (and board or feed) the item was first built from")


class OpportunitiesResponse(BaseModel):
    total: int = Field(description="Distinct items matching the filters, ignoring paging")
    offset: int = Field(description="Items skipped")
    count: int = Field(description="Items in this page")
    items: list[OpportunityEntry] = Field(description="Each item once, with its best score, its most favourable verdict and the feeds that keep it")


class OpportunityLabelResult(BaseModel):
    id: str = Field(description="The labelled item's id")
    label: str = Field(description="The label recorded")
    feeds: list[str] = Field(description="The feeds it was recorded in: every feed that keeps the item")
    status: str = Field(description="The item's status afterwards (applied beats saved beats new beats dismissed)")


class Alive(BaseModel):
    status: Literal["ok"] = Field(description="Always ok while the process answers")


# -- editing interests ---------------------------------------------------------------------------------

class FeedDefinitionView(BaseModel):
    name: str = Field(description="The feed's id")
    origin: Literal["config", "personal"] = Field(description="config: the shared file; personal: your own copy in personal/feeds, which replaces it")
    editable: bool = Field(description="Whether PUT and DELETE are allowed on it")
    definition: Obj = Field(description="The feed as written: title, description, profile, interests (description, topics, keywords, orgs), kinds, sources, and the eligibility, ranking, matching and stages overrides")
    description_text: str = Field(description="The interest text the feed is measured against (the description, plus the file it names)")
    profile: Obj | None = Field(None, description="The profile it uses, as written, or null")


class ProfileView(BaseModel):
    name: str = Field(description="The profile's id")
    origin: Literal["config", "personal"] = Field(description="config: the shared file; personal: your own copy in personal/profiles, which replaces it")
    editable: bool = Field(description="Whether PUT and DELETE are allowed on it")
    definition: Obj = Field(description="The profile as written: title, description, and the eligibility parameters (citizenship, study_country, year_of_study, work_countries ...)")
    used_by: list[str] = Field(description="The feeds that use it")


class ProfilesResponse(BaseModel):
    count: int = Field(description="Profiles defined")
    profiles: list[ProfileView] = Field(description="The profiles")


class PreviewKept(BaseModel):
    id: str = Field(description="The item's id")
    title: str = Field(description="The item's title")
    org: str | None = Field(None, description="Organisation")
    kind: str | None = Field(None, description="Kind")
    topics: list[str] = Field([], description="The item's topics")
    verdict: str | None = Field(None, description="The verdict a profile would give it, when the draft has one")
    why: str | None = Field(None, description="Why it is in (the interest that matched) or out (the rejecting gate's reason)")


class PreviewResult(BaseModel):
    feed: str = Field(description="The draft's name")
    corpus: int = Field(description="Items in the whole corpus")
    scanned: int = Field(description="Of those, how many the preview looked at (the newest)")
    kept: int = Field(description="How many of the scanned items the draft would keep")
    dropped: int = Field(description="How many it would reject")
    gates: dict[str, int] = Field(description="Kept items by the interest that let them in: topic, keyword, organisation, similar, shares words, none")
    verdicts: dict[str, int] = Field(description="Kept items by the verdict a profile would give them; none without a profile")
    dropped_by: dict[str, int] = Field(description="Rejected items by reason, most common first")
    kept_sample: list[PreviewKept] = Field(description="A spread of kept items")
    dropped_sample: list[PreviewKept] = Field(description="Rejected items worth reading first: those that failed on interest")
    note: str = Field(description="What the preview cannot show")
