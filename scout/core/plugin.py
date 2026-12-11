"""The plugin contract: what every plugin is, what its plugin.yaml says, and what the core hands it.

Every plugin is a folder with the same shape:

    plugin.yaml   the manifest (one model per kind, below): what it is, what it needs
    plugin.py     the code: a Source, Stage or Format subclass, registered with @source / @stage / @format
    schema.py     sources only: `Record`, every native field the source provides
    fixtures/     recorded responses, replayed offline by the tests
    tests/        its own tests

    kind: source      a concrete provider in sources/<name>/ (a real site)
    kind: connector   a reusable way of reading data in plugins/connectors/<name>/; it provides Readers to the sources
                      that declare it, and is also usable as a generic source
    kind: stage       a processing step in plugins/stages/<name>/
    kind: format      a feed renderer in plugins/formats/<name>/

A source reads *native records* and maps each to the normalised `Item` in `to_item()`. The native record is what is
stored, so fixing a mapping and running `scout process --all` needs no re-fetch. Plugins import only `scout.core.sdk`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, Iterable, Literal, Protocol, runtime_checkable

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from scout.core.item import KINDS, Item

if TYPE_CHECKING:
    from scout.core.http import Http
    from scout.core.store import Store


# -- what the core hands a plugin -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class GoalSpec:
    """One of the person's goals: what it is, which opportunities serve it, and how much it matters."""

    id: str
    title: str = ""
    kinds: tuple[str, ...] = ()                 # kinds that serve it; empty = any
    topics: tuple[str, ...] = ()                # topic ids; each covers everything below it
    keywords: tuple[str, ...] = ()              # words that mark an item as serving it
    weight: float = 1.0                         # its share of the digest, relative to the other goals
    target_date: Any = None                     # when it should be reached (a date), for plans
    playbook: str | None = None                 # the playbook that plans it


@dataclass(frozen=True)
class DigestSpec:
    """How the person wants suggestions delivered."""

    size: int = 12                              # items per issue
    cadence: str = "weekly"                     # daily | twice_weekly | weekly
    stretch: int = 1                            # places for items outside the goals
    explore: int = 2                            # places for picks the ranker is testing


@dataclass(frozen=True)
class FeedContext:
    """What a feed stage may know about the feed it is working for."""

    name: str
    title: str = ""
    description: str = ""                       # the interests in the feed's own words: what relevance is measured against
    topics: tuple[str, ...] = ()                # topic ids the feed chose (each covers everything below it)
    keywords: dict[str, tuple[str, ...]] = field(default_factory=dict)   # weighted tiers: A, B, C, negative
    orgs: tuple[str, ...] = ()                  # organisations it favours
    kinds: tuple[str, ...] = ()                 # kinds it accepts; empty = any
    source_names: frozenset[str] | None = None  # configured sources it reads from; None = all
    has_profile: bool = False                   # whether it describes a person (so eligibility applies)
    goals: tuple[GoalSpec, ...] = ()            # the profile's goals; empty = none set
    digest: DigestSpec = DigestSpec()

    @property
    def has_interests(self) -> bool:
        return bool(self.topics or self.keywords or self.orgs or self.description.strip())


@dataclass(frozen=True)
class Context:
    """Everything a plugin may touch. Plugins never receive each other.

    A corpus stage works for everyone and has no `feed`. A feed stage works for one feed: `feed` says which,
    `profile` is that feed's interest text, and the label and pool helpers below are scoped to it."""

    http: Http
    store: Store
    device: str                 # "cuda" or "cpu"
    log: logging.Logger
    base: Path                  # paths in the config resolve against this
    data_dir: Path
    profile: str = ""           # the text relevance is measured against: the feed's interests (empty for corpus stages)
    feed: FeedContext | None = None
    # Shared with the code that runs the stages, so what a stage decides about a dropped or matched item is not lost:
    drops: dict[str, str] = field(default_factory=dict)           # item id -> why a stage removed it
    notes: dict[str, dict[str, Any]] = field(default_factory=dict)  # item id -> facts for the explanation (which gate matched ...)

    def drop(self, item_id: str, reason: str) -> None:
        self.drops[item_id] = reason

    # -- scoped to the feed (a corpus stage, with no feed, sees the shared scope "") ----------------

    @property
    def scope(self) -> str:
        return self.feed.name if self.feed else ""

    def labels(self) -> list:
        return self.store.labels(feed=self.scope)

    def latest_labels(self) -> dict:
        return self.store.latest_labels(self.scope)

    def shown_unlabelled(self, before) -> list[str]:
        """Items this feed's digests showed before `before` and you passed over without a label."""
        return self.store.shown_unlabelled(self.scope, before) if self.feed else []

    def known_items(self, ids) -> list:
        """The items with these ids, as this feed sees them (verdict, score, status included)."""
        if self.feed is None:
            return self.store.get_items(ids)
        return [i for i in (self.store.get_feed_item(self.feed.name, x) for x in ids) if i is not None]

    def pool(self, today=None) -> list:
        """Every item that is still live for this feed: the set the ranker re-scores."""
        if self.feed is None:
            return self.store.all_items(active_only=True, today=today)
        return self.store.active_feed_items(self.feed.name, today)

    @property
    def vector_prefix(self) -> str:
        """Key prefix of this scope's profile vectors in the vectors table."""
        return f"__profile__:{self.feed.name}:" if self.feed else "__profile__:"

    def goal_vector_key(self, goal_id: str) -> str:
        """Key of one of this feed's goals in the vectors table (its title and words, embedded)."""
        return f"__goal__:{self.scope}:{goal_id}"

    @property
    def profile_meta_key(self) -> str:
        return f"embed.profile:{self.feed.name}" if self.feed else "embed.profile"

    def meta_key(self, name: str) -> str:
        """A key in the meta table, private to this feed (or the shared scope)."""
        return f"{name}:{self.feed.name}" if self.feed else name

    @property
    def scoped_models_dir(self) -> Path:
        """Where this scope keeps what it learned: models/<feed>/ for a feed, models/ for the shared scope."""
        path = self.models_dir / self.feed.name if self.feed else self.models_dir
        path.mkdir(parents=True, exist_ok=True)
        return path

    def path(self, value: str | Path) -> Path:
        p = Path(value)
        return p if p.is_absolute() else self.base / p

    @property
    def models_dir(self) -> Path:
        path = self.data_dir / "models"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def named(self, logger_name: str) -> Context:
        return replace(self, log=logging.getLogger(logger_name))


@runtime_checkable
class Reader(Protocol):
    """How a connector reads data: independent targets (boards, feed URLs, pages, folders), each
    read into plain dicts. Sources compose a Reader instead of writing fetch code."""

    def targets(self) -> list[str]: ...

    def read(self, target: str, ctx: Context) -> Iterable[dict]: ...


@dataclass(frozen=True)
class CheckResult:
    target: str
    ok: bool
    detail: str = ""


# -- manifests: plugin.yaml -----------------------------------------------------------------------------------------

class FixtureRecipe(BaseModel):
    """How the shared contract test replays a source or connector offline."""

    routes: dict[str, str] = {}          # "host/path-prefix" -> file in fixtures/
    params: dict[str, Any] = {}          # plugin params to instantiate it with
    env: dict[str, str] = {}             # environment variables it needs
    solver_pages: list[str] = []         # files served, in order, by a fake FlareSolverr
    replay: bool = False                 # replay even without routes (plugins that read local files)


class PluginManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str                            # one of MODELS; each kind's model narrows it to its own value
    name: str                            # must equal the folder name and the registered plugin name
    title: str
    description: str = ""
    aliases: list[str] = []              # former names, still accepted in pipeline.yaml
    status: Literal["stable", "experimental"] = "stable"


class SourceManifest(PluginManifest):
    """Sources and connectors: both are configured as `sources:` entries in pipeline.yaml."""

    kind: Literal["source", "connector"] = "source"
    homepage: str | None = None
    access: Literal["api", "rss", "html", "email", "file", "push"]
    connector: str | None = None         # sources: the connector whose Reader it reads with
    provides: list[str] = []             # connectors: what they offer sources, e.g. [Reader]
    auth_env: list[str] = []             # environment variables needed (secrets stay in .env)
    rate_limit: str | None = None
    terms: str | None = None
    default_every: str = "24h"
    kinds: list[str] = []                # Item kinds produced; empty = any (configured per use)
    domains: list[str] = []              # topics (config/domains.yaml) its content is about; feeds can select sources by them
    requires_solver: bool = False
    fixtures: FixtureRecipe = Field(default_factory=FixtureRecipe)

    def validate_kinds(self) -> None:
        unknown = set(self.kinds) - set(KINDS)
        if unknown:
            raise ValueError(f"{self.name}: unknown kinds {sorted(unknown)}")


class StageManifest(PluginManifest):
    """A stage declares the Item fields it reads and writes: stages share fields, never code."""

    kind: Literal["stage"] = "stage"
    scope: Literal["corpus", "feed"] = "corpus"   # corpus: shared work done once for everyone; feed: personal, once per feed
    reads: list[str] = []
    writes: list[str] = []
    drops_items: bool = False            # removes (or merges) items instead of only changing them
    adds_items: bool = False             # returns items that were not passed in (e.g. re-scored stored items)
    learns: bool = False                 # has a fit() run by the weekly train job
    needs_ml: bool = False               # does nothing without the ml extra
    sample_params: dict[str, Any] = {}   # params the contract test runs it with (e.g. no model downloads)

    def validate_fields(self) -> None:
        fields = set(Item.__dataclass_fields__)
        unknown = (set(self.reads) | set(self.writes)) - fields
        if unknown:
            raise ValueError(f"{self.name}: not Item fields: {sorted(unknown)}")


class FormatManifest(PluginManifest):
    kind: Literal["format"] = "format"
    media_type: str


class PlannerManifest(PluginManifest):
    """A way to turn a goal, its playbook and the opportunities on offer into paths."""

    kind: Literal["planner"] = "planner"


class NotifierManifest(PluginManifest):
    """A way to reach you when something cannot wait for the next digest."""

    kind: Literal["notifier"] = "notifier"
    auth_env: list[str] = []             # environment variables it needs (tokens stay in .env)


MODELS: dict[str, type[PluginManifest]] = {
    "source": SourceManifest, "connector": SourceManifest, "stage": StageManifest, "format": FormatManifest,
    "notifier": NotifierManifest, "planner": PlannerManifest,
}


def load_manifest(path: Path) -> PluginManifest:
    data = yaml.safe_load(path.read_text()) or {}
    kind = data.get("kind")
    if kind not in MODELS:
        raise ValueError(f"{path}: `kind` must be one of {', '.join(MODELS)}")
    manifest = MODELS[kind].model_validate(data)
    if isinstance(manifest, SourceManifest):
        manifest.validate_kinds()
    if isinstance(manifest, StageManifest):
        manifest.validate_fields()
    return manifest


# -- plugins ------------------------------------------------------------------------------------------------------------

class Plugin:
    name: ClassVar[str] = ""    # set by the registry decorator
    folder: ClassVar[Any] = None     # Path of the plugin folder, set by the registry
    manifest: ClassVar[Any] = None   # its plugin.yaml, set by the registry

    class Params(BaseModel):
        pass

    def __init__(self, params: BaseModel):
        self.params = params
        self.instance_name = self.name   # the config entry's `name`, if it gave one


class Record(BaseModel):
    """Base for every source's native record. Unknown upstream fields are kept (extra="allow")
    and reported by `scout check` as schema drift."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _null_means_absent(cls, data: Any) -> Any:
        """APIs send `null` for lists and flags they leave out. For a field whose default is not None,
        treat null as missing so the default applies; required fields still reject null."""
        if not isinstance(data, dict):
            return data
        fields = cls.model_fields
        return {k: v for k, v in data.items()
                if not (v is None and k in fields and not fields[k].is_required() and fields[k].default is not None)}


class Source(Plugin):
    """Where opportunities come from: a site, a feed, a mailbox, a file. Subclasses set `Record` and implement
    `to_item()`, plus either `reader()` (built from the connector they declare) or `fetch_target()`."""

    Record: ClassVar[type[BaseModel]] = Record
    manifest: ClassVar[SourceManifest | None] = None     # attached by the registry from plugin.yaml
    schema_version: ClassVar[int] = 1                    # bump when the Record layout changes
    # Fields that change on every fetch without the posting changing (countdowns, feed generation
    # times). They are stored but ignored when deciding whether a record is new.
    volatile_fields: ClassVar[frozenset[str]] = frozenset()

    # -- what a source implements ----------------------------------------

    @property
    def connector(self) -> SimpleNamespace:
        """What the connector named in plugin.yaml (`connector:`) provides, e.g. `self.connector.JsonReader(...)`.
        Sources never import another plugin's code: the core hands them their connector's tools."""
        from scout.core import registry          # local: the registry imports this module
        name = getattr(self.manifest, "connector", None)
        if not name:
            raise RuntimeError(f"{self.name}: plugin.yaml names no connector")
        return registry.connector_tools(name)

    def reader(self) -> Reader | None:
        """The connector Reader that fetches this source's records. Return one and targets() and
        fetch_target() come for free; return None and implement them yourself."""
        return None

    def targets(self) -> list[str]:
        """Independent units fetched separately (boards, feed URLs, pages). One failing is
        logged and skipped; the fetch fails only if every one fails."""
        reader = self._reader()
        return reader.targets() if reader is not None else [self.instance_name]

    def fetch_target(self, target: str, ctx: Context) -> Iterable[BaseModel | dict]:
        reader = self._reader()
        if reader is None:
            raise NotImplementedError(f"{self.name}: implement reader() or fetch_target()")
        return reader.read(target, ctx)

    def _reader(self) -> Reader | None:
        """One Reader per plugin instance: readers may remember things (e.g. which host answered)."""
        if "_reader_instance" not in self.__dict__:
            self._reader_instance = self.reader()
        return self._reader_instance

    def to_item(self, record: BaseModel) -> Item:
        """Map one native record to the normalised Item. Pure: no network, no clock."""
        raise NotImplementedError

    # -- what the core calls ----------------------------------------------

    def records(self, ctx: Context) -> Iterable[BaseModel]:
        targets = self.targets()
        failed: list[str] = []
        for target in targets:
            try:
                batch = [self.validate(r) for r in self.fetch_target(target, ctx)]
            except Exception as exc:
                ctx.log.warning("%s: target %s failed: %s", self.instance_name, target, exc)
                failed.append(target)
                continue
            yield from batch
        if targets and len(failed) == len(targets):
            raise RuntimeError(f"every target failed: {', '.join(failed)}")

    def validate(self, record: BaseModel | dict) -> BaseModel:
        return record if isinstance(record, self.Record) else self.Record.model_validate(record)

    def load_record(self, payload: dict) -> BaseModel:
        return self.Record.model_validate(payload)

    def check(self, ctx: Context) -> list[CheckResult]:
        """Live smoke test per target, plus schema drift: fields seen that the Record lacks."""
        results = []
        for target in self.targets():
            try:
                records = [self.validate(r) for r in self.fetch_target(target, ctx)]
                undeclared = sorted({k for r in records for k in (r.model_extra or {})})
                detail = f"{len(records)} records"
                if undeclared:
                    detail += f"; undeclared fields: {', '.join(undeclared)}"
                results.append(CheckResult(target, bool(records), detail))
            except Exception as exc:
                results.append(CheckResult(target, False, str(exc)[:200]))
        return results


class Stage(Plugin):
    # Pure stages (no store writes, no dropping) also run in `scout collect --dry-run`.
    dry_run: ClassVar[bool] = False

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        raise NotImplementedError

    def prepare_feed(self, ctx: Context) -> None:
        """Optional: called before a feed's stages run, so a corpus stage can get ready for that feed
        (the embed stage encodes the feed's interest text). Must be cheap when nothing changed."""

    def fit(self, ctx: Context) -> dict | None:
        """Optional: stages that learn override this; the weekly train job calls it."""
        return None

    @classmethod
    def learns(cls) -> bool:
        return cls.fit is not Stage.fit


class Format(Plugin):
    media_type: ClassVar[str] = "text/plain"

    def render(self, items: list[Item]) -> str:
        raise NotImplementedError


@dataclass(frozen=True)
class Notice:
    """One message for a person: short, about one item, with where to act on it."""

    title: str
    body: str
    url: str = ""                   # where to act: the posting
    priority: str = "default"       # low | default | high
    tags: tuple[str, ...] = ()
    feed: str = ""
    item_id: str = ""


@dataclass(frozen=True)
class Candidate:
    """An opportunity as a planner sees it: what it is, when it closes, how good it is for you."""

    id: str
    title: str
    kind: str | None = None
    topics: tuple[str, ...] = ()
    deadline: Any = None            # a date, or None when unknown
    starts: Any = None
    score: float = 0.0              # the feed's score
    serves: tuple[str, ...] = ()    # goal ids
    status: str = "new"
    url: str = ""


@dataclass(frozen=True)
class StepSpec:
    """One stage of a playbook: what kind of opportunity, and when, relative to the goal's date."""

    id: str
    title: str = ""
    kinds: tuple[str, ...] = ()     # empty = any
    topics: tuple[str, ...] = ()    # empty = any
    window: tuple[int, int] = (-12, 0)   # months before (negative) or after the target date: [from, to]
    optional: bool = False
    effort: float = 1.0             # how much work an application is, roughly (1 = an ordinary one)


@dataclass(frozen=True)
class PlaybookSpec:
    id: str
    title: str
    steps: tuple[StepSpec, ...]


@dataclass(frozen=True)
class PlanRequest:
    goal: GoalSpec
    playbook: PlaybookSpec
    candidates: tuple[Candidate, ...]
    today: Any                      # a date
    fixed: tuple[tuple[str, str], ...] = ()    # (step id, item id) that must stay: steps already done


@dataclass(frozen=True)
class Plan:
    """A path: one real opportunity per step, or none where nothing fits yet (a gap)."""

    steps: tuple[tuple[str, str | None], ...]   # (step id, item id or None)
    score: float
    why: str = ""

    @property
    def items(self) -> tuple[str, ...]:
        return tuple(item for _, item in self.steps if item)

    @property
    def gaps(self) -> tuple[str, ...]:
        return tuple(step for step, item in self.steps if item is None)


class Planner(Plugin):
    """Turns a goal and the opportunities on offer into a few distinct paths, best first. Pure: no store, no network."""

    def plan(self, request: PlanRequest) -> list[Plan]:
        raise NotImplementedError


class Notifier(Plugin):
    """Delivers a Notice somewhere you will see it (a push service, mail ...). Raise on failure; the core retries
    next time."""

    def send(self, notice: Notice, ctx: Context) -> None:
        raise NotImplementedError
