"""Plugin contracts and the context the core hands to every plugin."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Iterable, Protocol, runtime_checkable

from pydantic import BaseModel

from opp.core.item import Item

if TYPE_CHECKING:
    from opp.core.http import Http
    from opp.core.store import Store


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
    profile: str = ""           # the text relevance is measured against (a feed's interests; legacy: profile.md)
    feed: FeedContext | None = None
    # Shared with the code that runs the stages, so what a stage decides about a dropped or matched item is not lost:
    drops: dict[str, str] = field(default_factory=dict)           # item id -> why a stage removed it
    notes: dict[str, dict[str, Any]] = field(default_factory=dict)  # item id -> facts for the explanation (which gate matched ...)

    def drop(self, item_id: str, reason: str) -> None:
        self.drops[item_id] = reason

    # -- scoped to the feed (or, without one, to the single legacy "feed" named "") ----------------

    @property
    def scope(self) -> str:
        return self.feed.name if self.feed else ""

    def labels(self) -> list:
        return self.store.labels(feed=self.scope)

    def latest_labels(self) -> dict:
        return self.store.latest_labels(self.scope)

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

    @property
    def profile_meta_key(self) -> str:
        return f"embed.profile:{self.feed.name}" if self.feed else "embed.profile"

    def meta_key(self, name: str) -> str:
        """A key in the meta table, private to this feed (or the legacy scope)."""
        return f"{name}:{self.feed.name}" if self.feed else name

    @property
    def scoped_models_dir(self) -> Path:
        """Where this scope keeps what it learned: models/<feed>/ for a feed, models/ for the legacy scope."""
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


class Plugin:
    name: ClassVar[str] = ""    # set by the registry decorator
    folder: ClassVar[Any] = None     # Path of the plugin folder, set by the registry
    manifest: ClassVar[Any] = None   # its plugin.yaml, set by the registry

    class Params(BaseModel):
        pass

    def __init__(self, params: BaseModel):
        self.params = params
        self.instance_name = self.name   # the config entry's `name`, if it gave one


class Source(Plugin):
    def fetch(self, ctx: Context) -> Iterable[Item]:
        raise NotImplementedError

    def check(self, ctx: Context) -> list[CheckResult]:
        """Live smoke test; sources with several targets override it to report each."""
        count = sum(1 for _ in self.fetch(ctx))
        return [CheckResult(self.instance_name, count > 0, f"{count} items")]


class MultiSource(Source):
    """A source with several independent targets (boards, feeds). One failing
    target is logged and skipped; the fetch fails only if every target fails."""

    def targets(self) -> list[str]:
        raise NotImplementedError

    def fetch_target(self, target: str, ctx: Context) -> Iterable[Item]:
        raise NotImplementedError

    def fetch(self, ctx: Context) -> Iterable[Item]:
        targets = self.targets()
        errors: list[str] = []
        for target in targets:
            try:
                items = list(self.fetch_target(target, ctx))
            except Exception as exc:
                ctx.log.warning("%s: target %s failed: %s", self.instance_name, target, exc)
                errors.append(target)
                continue
            yield from items
        if targets and len(errors) == len(targets):
            raise RuntimeError(f"every target failed: {', '.join(errors)}")

    def check(self, ctx: Context) -> list[CheckResult]:
        results = []
        for target in self.targets():
            try:
                count = sum(1 for _ in self.fetch_target(target, ctx))
                results.append(CheckResult(target, count > 0, f"{count} items"))
            except Exception as exc:
                results.append(CheckResult(target, False, str(exc)[:200]))
        return results


class Stage(Plugin):
    # Pure stages (no store writes, no dropping) also run in `opp collect --dry-run`.
    preview: ClassVar[bool] = False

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
