"""Feeds and profiles: who the engine is finding opportunities for.

    config/profiles/<name>.yaml   who a person is: eligibility facts (citizenship, studies, work rights ...)
    config/feeds/<name>.yaml      what they want: interests, kinds, sources, ranking, and which profile applies

A **profile** is optional and can be shared by several feeds of the same person. A **feed** without a profile
simply skips eligibility. The YAML files are the source of truth; the database keeps runtime state (token,
how far the feed has processed). Stage parameters merge as: pipeline.yaml defaults < profile < feed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from scout.core.domains import DomainTree, covers
from scout.core.item import KINDS
from scout.core.plugin import DigestSpec, FeedContext, GoalSpec

NAME = re.compile(r"^[a-z][a-z0-9_-]*$")
TIERS = ("A", "B", "C", "negative")
STAGE_BLOCKS = {"eligibility": "eligibility", "rank": "ranking", "match": "matching"}   # stage -> short block name
TOKEN_PREFIX = "scout_"


class FeedError(Exception):
    """An invalid feed or profile; the message names the file."""


# -- definitions ------------------------------------------------------------------------------------

class Interests(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field("", description="What the feed is looking for, in plain words. Relevance is measured against it, so several concrete sentences work better than one summary")
    description_file: str | None = Field(None, description="A file holding that text instead (relative to the project)")
    topics: list[str] = Field([], description="Topic ids from config/domains.yaml; each covers everything below it. Items outside these topics (and matching no keyword) are not shown")
    keywords: dict[Literal["A", "B", "C", "negative"], list[str]] = Field(
        {}, description="Weighted words that raise the score: tier A +3, B +2, C +1, negative -3")
    orgs: list[str] = Field([], description="Organisations to favour (+2)")


class SourceFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    names: list[str] = Field([], description="Read only these configured sources")
    domains: list[str] = Field([], description="Read only sources about these topics (their manifest `domains`)")
    exclude: list[str] = Field([], description="Never these configured sources")


class Goal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="A short name: lowercase letters, digits, - and _")
    title: str = Field("", description="The goal in your own words")
    kinds: list[str] = Field([], description="Kinds of opportunity that serve it; empty = any")
    topics: list[str] = Field([], description="Topic ids from config/domains.yaml that serve it")
    keywords: list[str] = Field([], description="Words that mark an opportunity as serving it")
    weight: float = Field(1.0, gt=0, description="How much it matters next to your other goals: its share of each digest")
    target_date: date | None = Field(None, description="When you want to have reached it; plans work back from it")
    playbook: str | None = Field(None, description="The playbook (config/playbooks) that plans it")

    @field_validator("id")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME.match(v):
            raise ValueError("lowercase letters, digits, - and _, starting with a letter")
        return v

    @field_validator("kinds")
    @classmethod
    def _kinds(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - set(KINDS))
        if unknown:
            raise ValueError(f"unknown kinds {unknown}; use {', '.join(KINDS)}")
        return v

    def spec(self) -> GoalSpec:
        return GoalSpec(self.id, self.title or self.id, tuple(self.kinds), tuple(self.topics), tuple(self.keywords),
                        self.weight, self.target_date, self.playbook)


class DigestPrefs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size: int = Field(12, ge=1, le=50, description="Opportunities per digest")
    cadence: Literal["daily", "twice_weekly", "weekly"] = Field("weekly", description="How often a new digest starts")
    stretch: int = Field(1, ge=0, description="Places for opportunities outside your goals: adjacent fields and bigger reaches")
    explore: int = Field(2, ge=0, description="Places for picks the ranker is testing, so it learns what you like")

    def spec(self) -> DigestSpec:
        return DigestSpec(self.size, self.cadence, self.stretch, self.explore)


class ProfileDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field("", description="Who this profile describes")
    description: str = ""
    goals: list[Goal] = Field([], description="What you are working towards; each digest is balanced across them by weight")
    digest: DigestPrefs = Field(default_factory=DigestPrefs, description="How suggestions are delivered")
    eligibility: dict[str, Any] = Field({}, description="Parameters of the eligibility stage: citizenship, study_country, year_of_study, work_countries ...")
    stages: dict[str, dict[str, Any]] = Field({}, description="Parameters for any other feed stage, by stage name")

    @field_validator("goals")
    @classmethod
    def _unique(cls, v: list[Goal]) -> list[Goal]:
        ids = [g.id for g in v]
        if len(ids) != len(set(ids)):
            raise ValueError(f"goal ids must be unique: {sorted({i for i in ids if ids.count(i) > 1})}")
        return v


class FeedDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field("", description="Name shown in listings and calendars")
    description: str = ""
    profile: str | None = Field(None, description="The profile whose eligibility facts apply; none = no eligibility check")
    interests: Interests = Field(default_factory=Interests, description="What the feed wants")
    kinds: list[str] = Field([], description="Only these kinds (job, internship, competition, scholarship, exchange, summer_school, research, event); empty = any")
    sources: SourceFilter = Field(default_factory=SourceFilter, description="Which sources it reads from; empty = all")
    eligibility: dict[str, Any] = Field({}, description="Overrides for the profile's eligibility parameters, for this feed only")
    ranking: dict[str, Any] = Field({}, description="Parameters of the rank stage: weights, value_weights, min_labels ...")
    matching: dict[str, Any] = Field({}, description="Parameters of the match stage: similarity threshold, whether to require a topic hit")
    stages: dict[str, dict[str, Any]] = Field({}, description="Parameters for any other feed stage, by stage name")


# -- resolved feeds ---------------------------------------------------------------------------------------

@dataclass
class ResolvedFeed:
    name: str
    definition: FeedDefinition
    profile_name: str | None
    profile: ProfileDefinition | None
    description: str                              # the interest text, read from a file when the definition says so
    allowed_sources: frozenset[str] | None        # configured source names, None = all
    origin: str = "file"                          # file: config/feeds (read-only in the page); ui: made in the page

    @property
    def title(self) -> str:
        return self.definition.title or self.name

    def stage_overrides(self, stage: str) -> dict[str, Any]:
        """Parameters this feed's profile and definition give a stage, the feed's winning over the profile's."""
        block = STAGE_BLOCKS.get(stage)
        out: dict[str, Any] = {}
        if self.profile:
            out |= self.profile.stages.get(stage, {})
            if block == "eligibility":
                out |= self.profile.eligibility
        out |= self.definition.stages.get(stage, {})
        if block:
            out |= getattr(self.definition, block)
        return out

    def context(self) -> FeedContext:
        i = self.definition.interests
        return FeedContext(
            name=self.name, title=self.title, description=self.description, topics=tuple(i.topics),
            keywords={t: tuple(i.keywords.get(t, [])) for t in TIERS if i.keywords.get(t)}, orgs=tuple(i.orgs),
            kinds=tuple(self.definition.kinds), source_names=self.allowed_sources, has_profile=self.profile is not None,
            goals=tuple(g.spec() for g in self.profile.goals) if self.profile else (),
            digest=self.profile.digest.spec() if self.profile else DigestSpec())

    def fingerprint(self, effective_stage_params: dict[str, dict[str, Any]]) -> str:
        """A hash of everything that decides what this feed shows. When it changes, the feed is reprocessed."""
        body = {"feed": self.definition.model_dump(mode="json"), "description": self.description,
                "profile": self.profile.model_dump(mode="json") if self.profile else None,
                "stages": effective_stage_params, "sources": sorted(self.allowed_sources) if self.allowed_sources is not None else None}
        return hashlib.sha1(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()

    def stored_definition(self) -> dict[str, Any]:
        """The definition as kept in the database and shown by the API."""
        return {**self.definition.model_dump(mode="json"), "profile_definition":
                self.profile.model_dump(mode="json") if self.profile else None}


@dataclass
class FeedSet:
    feeds: dict[str, ResolvedFeed] = field(default_factory=dict)
    profiles: dict[str, ProfileDefinition] = field(default_factory=dict)
    profile_origins: dict[str, str] = field(default_factory=dict)       # profile name -> file | ui
    stored_errors: dict[str, str] = field(default_factory=dict)         # feeds made in the page that cannot run, and why

    def __iter__(self):
        return iter(self.feeds.values())

    def __len__(self) -> int:
        return len(self.feeds)

    def get(self, name: str) -> ResolvedFeed | None:
        return self.feeds.get(name)

    @classmethod
    def load(cls, feeds_dir: Path, profiles_dir: Path, *, base: Path, source_domains: dict[str, list[str]],
             source_aliases: dict[str, str] | None = None, tree: DomainTree | None = None,
             stored_feeds: dict[str, dict[str, Any]] | None = None,
             stored_profiles: dict[str, dict[str, Any]] | None = None,
             personal: Path | None = None) -> FeedSet:
        """Read and check every profile and feed. `source_domains` maps each configured source name to the topics
        its manifest declares; `source_aliases` maps configured names to the plugin they use (so a feed can name either).
        `stored_*` are definitions made in the page: a file of the same name wins, and one that does not validate is
        skipped and reported in `stored_errors` instead of stopping everything. `personal` is an optional private folder
        (gitignored) with its own `profiles/` and `feeds/`; a file there replaces the shared one of the same name."""
        aliases = source_aliases or {}
        problems: list[str] = []
        profiles: dict[str, ProfileDefinition] = {}
        origins: dict[str, str] = {}
        for path in _yaml_files(profiles_dir, personal and personal / "profiles"):
            try:
                profiles[path.stem] = ProfileDefinition.model_validate(_read(path))
                origins[path.stem] = "file"
            except (FeedError, ValidationError) as exc:
                problems.append(f"profile {path.name}: {_brief(exc)}")
        stored_errors: dict[str, str] = {}
        for name, body in (stored_profiles or {}).items():
            if name in profiles:
                continue
            try:
                profiles[name] = ProfileDefinition.model_validate(body)
                origins[name] = "ui"
            except ValidationError as exc:
                stored_errors[f"profile {name}"] = _brief(exc)
        feeds: dict[str, ResolvedFeed] = {}
        for path in _yaml_files(feeds_dir, personal and personal / "feeds"):
            name = path.stem
            if not NAME.match(name):
                problems.append(f"feed {path.name}: the file name must be lowercase letters, digits, - and _, starting with a letter")
                continue
            try:
                definition = FeedDefinition.model_validate(_read(path))
                feeds[name] = _resolve(name, definition, profiles, base, source_domains, aliases, tree)
            except (FeedError, ValidationError) as exc:
                problems.append(f"feed {path.name}: {_brief(exc)}")
        if problems:
            raise FeedError("\n".join(problems))
        for name, body in (stored_feeds or {}).items():
            if name in feeds:
                continue
            try:
                if not NAME.match(name):
                    raise FeedError("the name must be lowercase letters, digits, - and _, starting with a letter")
                feeds[name] = replace(_resolve(name, FeedDefinition.model_validate(body), profiles, base, source_domains,
                                               aliases, tree), origin="ui")
            except (FeedError, ValidationError) as exc:
                stored_errors[name] = _brief(exc)
        return cls(feeds, profiles, origins, stored_errors)


def _yaml_files(*directories: Path | None) -> list[Path]:
    """The YAML files of each folder, sorted; a file in a later folder replaces an earlier one of the same name."""
    found: dict[str, Path] = {}
    for directory in directories:
        if directory and directory.is_dir():
            found.update({p.stem: p for p in sorted(directory.glob("*.y*ml")) if p.suffix in (".yaml", ".yml")})
    return sorted(found.values())


def _read(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        raise FeedError(f"invalid YAML: {exc}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise FeedError("the top level must be a mapping")
    return data


def _brief(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
    return str(exc)


def _resolve(name: str, d: FeedDefinition, profiles: dict[str, ProfileDefinition], base: Path,
             source_domains: dict[str, list[str]], aliases: dict[str, str], tree: DomainTree | None) -> ResolvedFeed:
    if d.profile is not None and d.profile not in profiles:
        raise FeedError(f"profile {d.profile!r} does not exist (known: {', '.join(sorted(profiles)) or 'none'})")
    unknown_kinds = set(d.kinds) - set(KINDS)
    if unknown_kinds:
        raise FeedError(f"unknown kinds {sorted(unknown_kinds)}; use {', '.join(KINDS)}")
    if tree is not None:
        goal_topics = [t for g in (profiles[d.profile].goals if d.profile else []) for t in g.topics]
        unknown = [t for t in [*d.interests.topics, *d.sources.domains, *goal_topics]
                   if not any(covers(t, k) for k in tree.topics)]
        if unknown:
            raise FeedError(f"unknown topics {unknown}; `scout domains` lists them")
    configured = set(source_domains)
    unknown_sources = [s for s in [*d.sources.names, *d.sources.exclude] if s not in configured and s not in aliases.values()]
    if unknown_sources:
        raise FeedError(f"unknown sources {unknown_sources} (configured: {', '.join(sorted(configured))})")
    text = d.interests.description
    if d.interests.description_file:
        try:
            text = (text + "\n" if text else "") + (base / d.interests.description_file).read_text()
        except OSError as exc:
            raise FeedError(f"cannot read description_file {d.interests.description_file!r}: {exc.strerror}") from None
    return ResolvedFeed(name, d, d.profile, profiles.get(d.profile) if d.profile else None, text,
                        _allowed_sources(d.sources, source_domains, aliases))


def _allowed_sources(f: SourceFilter, source_domains: dict[str, list[str]], aliases: dict[str, str]) -> frozenset[str] | None:
    if not (f.names or f.domains or f.exclude):
        return None
    names = {n for n in source_domains if n in f.names or aliases.get(n) in f.names} if f.names else set()
    if f.domains:
        names |= {n for n, ds in source_domains.items()
                  if any(covers(chosen, d) or covers(d, chosen) for chosen in f.domains for d in ds)}
    if not f.names and not f.domains:
        names = set(source_domains)
    return frozenset(n for n in names if n not in f.exclude and aliases.get(n) not in f.exclude)


# -- tokens ------------------------------------------------------------------------------------------------

def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(24)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class Principal:
    """Who a token belongs to: the operator, or one feed."""
    kind: Literal["admin", "feed"]
    feed: str | None = None

    def can_read(self, feed: str) -> bool:
        return self.kind == "admin" or self.feed == feed


class Tokens:
    ADMIN_KEY = "admin_token_hash"

    def __init__(self, store):
        self.store = store

    def issue_feed(self, name: str) -> str:
        """Create (or replace) a feed's token. The token is shown once; only its hash is stored."""
        token = new_token()
        self.store.set_feed_token_hash(name, hash_token(token))
        return token

    def issue_admin(self) -> str:
        token = new_token()
        self.store.set_meta(self.ADMIN_KEY, hash_token(token))
        return token

    def resolve(self, token: str | None) -> Principal | None:
        if not token:
            return None
        hashed = hash_token(token)
        admin = self.store.get_meta(self.ADMIN_KEY)
        if admin and hmac.compare_digest(admin, hashed):
            return Principal("admin")
        feed = self.store.feed_for_token_hash(hashed)
        return Principal("feed", feed) if feed else None


# -- syncing to the database --------------------------------------------------------------------------------

def sync(store, feeds: FeedSet, fingerprints: dict[str, str]) -> dict[str, list[str]]:
    """Make the database match the files: add new feeds, update changed ones, remove deleted ones."""
    before = {f.name: f for f in store.list_feeds()}
    added, updated = [], []
    for feed in feeds:
        fp = fingerprints[feed.name]
        if feed.name not in before:
            added.append(feed.name)
        elif before[feed.name].definition_hash != fp:
            updated.append(feed.name)
        store.upsert_feed(feed.name, feed.title, feed.stored_definition(), fp)
    removed = store.prune_feeds(f.name for f in feeds)
    return {"added": added, "updated": updated, "removed": removed}


# -- explaining a decision -----------------------------------------------------------------------------------

def explain(store, feed: str, item_id: str) -> dict[str, Any] | None:
    """Why an item is, or is not, in a feed, from what the feed's last run recorded. None when the item does not exist."""
    item = store.get_item(item_id)
    if item is None:
        return None
    row = store.feed_item_row(feed, item_id)
    base = {"feed": feed, "id": item_id, "title": item.title, "topics": item.topics}
    if row is None:
        return {**base, "decision": "pending", "reasons": ["the feed has not processed this item yet; it runs after every collection"]}
    if row.dropped:
        return {**base, "decision": "dropped", "reasons": row.reasons}
    kept = store.get_feed_item(feed, item_id)
    return {**base, "decision": "kept", "verdict": row.verdict, "reasons": row.reasons, "score": row.score,
            "why": {k: v for k, v in row.why.items() if k != "features"}, "tags": row.tags,
            "status": kept.status if kept else None}


# -- reloading when something changed ------------------------------------------------------------------------

class FeedRegistry:
    """The current FeedSet, reloaded when the feed files or the feeds made in the page change. A long-running process
    (the worker, the API) asks it for the feeds each time, so an edit shows without a restart."""

    def __init__(self, load, signature):
        self._load, self._signature = load, signature
        self._seen: Any = None
        self._set: FeedSet | None = None

    def current(self) -> FeedSet:
        now = self._signature()
        if self._set is None or now != self._seen:
            self._set, self._seen = self._load(), now
        return self._set

    def reset(self) -> None:
        self._set = None
