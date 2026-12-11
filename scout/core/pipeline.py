"""Reads pipeline.yaml, validates every plugin's params, runs sources and stages."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import traceback
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from scout.core import registry
from scout.core.domains import DomainTree
from scout.core import feeds as feedlib
from scout.core.feeds import FeedError, FeedRegistry, FeedSet, ResolvedFeed
from scout.core.http import Http
from scout.core.item import Item, record_key, utcnow
from scout.core.plugin import CheckResult, Context, Format, Source, Stage
from scout.core.sourcedb import LogEntry, SourceDB
from scout.core import notify as notifylib
from scout.core import paths
from scout.core.store import DROPPED, FeedItemRow, Store

log = logging.getLogger("scout.pipeline")

# Keys the core reads from a plugin entry; everything else goes to the plugin's Params.
CORE_KEYS = frozenset({"use", "name", "every", "min", "max"})
TOP_LEVEL_KEYS = frozenset({"device", "contact", "solver", "sources_dir", "plugins_dir",
                            "feeds_dir", "profiles_dir", "personal_dir", "domains", "auth", "edit_interests",
                            "sources", "stages", "formats", "notifiers", "jobs",
                            "playbooks_dir", "planner"})
RETIRED_KEYS = frozenset({"profile", "default_feed", "cors_origins"})     # no longer used; ignored with a warning
DEFAULT_EVERY = "24h"


class ConfigError(Exception):
    pass


def env(name: str, default: str | None = None) -> str | None:
    """$SCOUT_<name>, or `default`."""
    return os.environ.get(f"SCOUT_{name}", default)


@dataclass
class PluginSpec:
    kind: str
    use: str
    name: str
    params: dict[str, Any]
    every: str | None = None
    min: str | None = None
    max: str | None = None


@dataclass
class Config:
    path: Path
    base: Path                       # config paths like "config/x.yaml" resolve against this
    device: str = "auto"
    contact: str = ""
    solver: str | None = None        # FlareSolverr endpoint; only sources that ask for it use it
    sources_dir: Path = Path("sources")   # concrete providers, one folder each
    plugins_dir: Path = Path("plugins")   # connectors/, stages/, formats/
    feeds_dir: Path = Path("config/feeds")        # one YAML file per feed
    profiles_dir: Path = Path("config/profiles")  # one YAML file per person
    domains: Path = Path("config/domains.yaml")   # the topic vocabulary
    personal_dir: Path | None = None              # private, gitignored: personal/profiles and personal/feeds override config/
    playbooks_dir: Path = Path("config/playbooks")  # how kinds of goals are usually reached, step by step
    planner: PluginSpec | None = None             # turns a goal and a playbook into paths; default beam
    auth: str = "tokens"                          # tokens: API calls need a bearer token; none: open (one local user)
    edit_interests: bool = True                   # whether the web page may create, change and delete feeds and profiles
    data_dir: Path = Path("data")
    sources: list[PluginSpec] = field(default_factory=list)
    stages: list[PluginSpec] = field(default_factory=list)
    formats: list[PluginSpec] = field(default_factory=list)
    notifiers: list[PluginSpec] = field(default_factory=list)
    jobs: dict[str, str] = field(default_factory=dict)

    def plugin_specs(self, kind: str) -> list[PluginSpec] | None:
        """The configured entries of a registry kind (stage -> stages ...), or None if it has no list."""
        if kind == "planner":
            return [self.planner] if self.planner else []
        return getattr(self, f"{kind}s", None) if kind != "source" else self.sources

    @classmethod
    def load(cls, path: str | Path | None = None, data_dir: str | Path | None = None) -> Config:
        path = Path(path or paths.default_config()).resolve()
        try:
            raw = yaml.safe_load(path.read_text()) or {}
        except FileNotFoundError:
            raise ConfigError(f"config file not found: {path} (run `scout init` to create one)") from None
        except yaml.YAMLError as exc:
            raise ConfigError(f"{path}: invalid YAML: {exc}") from None
        return cls.from_dict(raw, path=path, data_dir=data_dir)

    @classmethod
    def from_dict(cls, raw: dict[str, Any], path: Path, data_dir: str | Path | None = None) -> Config:
        if not isinstance(raw, dict):
            raise ConfigError(f"{path}: top level must be a mapping")
        retired = sorted(set(raw) & RETIRED_KEYS)
        if retired:
            log.warning("%s: ignoring %s, which no longer do anything", path, ", ".join(retired))
        unknown = set(raw) - TOP_LEVEL_KEYS - RETIRED_KEYS
        if unknown:
            raise ConfigError(f"{path}: unknown top-level keys: {', '.join(sorted(unknown))}")
        device = str(raw.get("device", "auto"))
        if device not in ("auto", "cuda", "cpu"):
            raise ConfigError(f"device must be auto, cuda or cpu, not {device!r}")
        def folder(name: str, key: str, default: str) -> Path:
            p = Path(env(name) or raw.get(key) or default)
            p = p if p.is_absolute() else path.parent.parent / p
            if not p.exists() and key in ("sources_dir", "plugins_dir") and paths.bundled(default):
                return paths.bundled(default)              # an installed scout: the plugins inside the package
            return p

        auth = str(env("AUTH") or raw.get("auth", "tokens"))
        if auth not in ("tokens", "none"):
            raise ConfigError(f"auth must be tokens or none, not {auth!r}")
        sources_dir = folder("SOURCES", "sources_dir", "sources")
        plugins_dir = folder("PLUGINS", "plugins_dir", "plugins")
        registry.use_plugins_dir(plugins_dir)
        registry.use_sources_dir(sources_dir)
        return cls(
            sources_dir=sources_dir, plugins_dir=plugins_dir, auth=auth,
            edit_interests=bool(raw.get("edit_interests", True)),
            feeds_dir=folder("FEEDS", "feeds_dir", "config/feeds"),
            profiles_dir=folder("PROFILES", "profiles_dir", "config/profiles"),
            domains=folder("DOMAINS", "domains", "config/domains.yaml"),
            personal_dir=folder("PERSONAL", "personal_dir", "personal"),
            playbooks_dir=folder("PLAYBOOKS", "playbooks_dir", "config/playbooks"),
            planner=_spec("planner", raw.get("planner") or "beam"),
            path=path,
            # /config/pipeline.yaml -> "/", ./config/pipeline.yaml -> "."
            base=path.parent.parent,
            device=device,
            contact=str(env("CONTACT") or raw.get("contact") or ""),
            solver=env("SOLVER") or raw.get("solver") or None,
            data_dir=Path(data_dir or env("DATA") or path.parent.parent / "data"),
            sources=[_spec("source", e) for e in raw.get("sources") or []],
            stages=[_spec("stage", e) for e in raw.get("stages") or []],
            formats=[_spec("format", e) for e in raw.get("formats") or []],
            notifiers=[_spec("notifier", e) for e in raw.get("notifiers") or []],
            jobs={k: str(v) for k, v in (raw.get("jobs") or {}).items()},
        )

    def resolve(self, value: str | Path) -> Path:
        p = Path(value)
        return p if p.is_absolute() else self.base / p

    @property
    def db_path(self) -> Path:
        return self.data_dir / "scout.db"


def _spec(kind: str, entry: Any) -> PluginSpec:
    if isinstance(entry, str):
        entry = {"use": entry}
    if not isinstance(entry, dict) or "use" not in entry:
        raise ConfigError(f"each {kind} entry needs a 'use' key, got {entry!r}")
    params = {k: v for k, v in entry.items() if k not in CORE_KEYS}
    return PluginSpec(kind=kind, use=entry["use"], name=str(entry.get("name") or entry["use"]),
                      params=params, every=entry.get("every"), min=entry.get("min"), max=entry.get("max"))


def instantiate(spec: PluginSpec) -> Any:
    """Build a plugin from its spec, rejecting unknown or invalid params."""
    try:
        cls = registry.get(spec.kind, spec.use)
    except KeyError as exc:
        raise ConfigError(str(exc.args[0])) from None
    unknown = set(spec.params) - set(cls.Params.model_fields)
    if unknown:
        raise ConfigError(f"{spec.kind} {spec.name!r}: unknown params: {', '.join(sorted(unknown))}")
    try:
        params = cls.Params.model_validate(spec.params)
    except ValidationError as exc:
        raise ConfigError(f"{spec.kind} {spec.name!r}: {exc}") from None
    plugin = cls(params)
    plugin.instance_name = spec.name
    return plugin


def resolve_device(setting: str) -> str:
    if setting == "cpu":
        return "cpu"
    try:
        import torch
        available = torch.cuda.is_available()
    except Exception:  # torch missing or broken: the ML extra is optional
        available = False
    if setting == "cuda" and not available:
        log.warning("device: cuda requested but CUDA is unavailable; using cpu")
    return "cuda" if available else "cpu"


def load_feeds(config: Config, drafts: list[tuple[str, str, dict]] = ()) -> FeedSet:
    """Read and validate every feed and profile (shared and personal) against the configured sources and the topic
    vocabulary. `drafts` = [(kind, name, body)] are laid over them, to check definitions before they are saved."""
    registry.discover()
    source_domains, aliases = {}, {}
    for spec in config.sources:
        try:
            cls = registry.get("source", spec.use)
        except KeyError:
            continue                     # the pipeline reports unknown sources itself
        source_domains[spec.name] = list(getattr(getattr(cls, "manifest", None), "domains", []) or [])
        aliases[spec.name] = cls.name
    tree = DomainTree.load(config.domains) if config.domains.exists() else None
    try:
        return FeedSet.load(config.feeds_dir, config.profiles_dir, base=config.base, source_domains=source_domains,
                            source_aliases=aliases, tree=tree, personal=config.personal_dir, drafts=drafts)
    except FeedError as exc:
        raise ConfigError(str(exc)) from None


def feed_stages(config: Config, feed: ResolvedFeed, only: tuple[str, ...] | None = None) -> tuple[list[tuple[PluginSpec, Stage]], dict]:
    """The feed-scope stages in config order, each built with the pipeline's defaults overridden by the feed's profile and
    definition, and the effective parameters (what the feed's fingerprint covers). Raises ConfigError for a bad override."""
    registry.discover()
    built, effective = [], {}
    for spec in config.stages:
        try:
            manifest = getattr(registry.get("stage", spec.use), "manifest", None)
        except KeyError:
            continue
        if getattr(manifest, "scope", "corpus") != "feed" or (only and spec.use not in only):
            continue
        if spec.use == "eligibility" and feed.profile is None:
            continue                                  # no profile: nothing to check eligibility against
        params = {**spec.params, **feed.stage_overrides(spec.use)}
        effective[spec.name] = params
        built.append((spec, instantiate(replace(spec, params=params))))
    return built, effective


def feeds_signature(config: Config) -> tuple:
    """What a reader compares to know whether the feeds changed: every feed and profile file, shared and personal."""
    def stamp(*folders: Path | None) -> tuple:
        files = [p for f in folders if f and f.is_dir() for p in sorted(f.glob("*.y*ml"))]
        return tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in files)
    personal = config.personal_dir
    return (stamp(config.feeds_dir, personal and personal / "feeds"),
            stamp(config.profiles_dir, personal and personal / "profiles"))


def feed_registry(config: Config) -> FeedRegistry:
    """The feeds, reloaded whenever a definition file changes (the page saves to personal/)."""
    return FeedRegistry(lambda: load_feeds(config), lambda: feeds_signature(config))


def load_formats(config: Config) -> dict[str, Format]:
    formats: dict[str, Format] = {}
    for spec in config.formats:
        formats[spec.name] = instantiate(spec)
    return formats


@dataclass
class CollectResult:
    source: str
    items: list[Item]
    new: int


class Pipeline:
    """The worker's view of the config: live plugin instances plus the jobs that run them."""

    batch_size = 200                # raw records processed and saved at a time
    FEEDS_EVERY = 60.0              # seconds of corpus work between updates of the feeds in a long run

    def __init__(self, config: Config, store: Store, http: Http | None = None,
                 device: str | None = None):
        self.config = config
        self.store = store
        self.http = http or Http(contact=config.contact, solver=config.solver)
        errors: list[str] = []
        self.sources: dict[str, tuple[PluginSpec, Source]] = {}
        self._builtin: dict[str, Source] = {}
        self.stages: list[tuple[PluginSpec, Stage]] = []
        for spec in config.sources:
            if spec.name in self.sources:
                errors.append(f"duplicate source name {spec.name!r}; give one a 'name'")
                continue
            try:
                self.sources[spec.name] = (spec, instantiate(spec))
            except ConfigError as exc:
                errors.append(str(exc))
        for spec in config.stages:
            try:
                self.stages.append((spec, instantiate(spec)))
            except ConfigError as exc:
                errors.append(str(exc))
        try:
            self.formats = load_formats(config)
        except ConfigError as exc:
            errors.append(str(exc))
        try:
            self.planner = instantiate(config.planner or _spec("planner", "beam"))
        except ConfigError as exc:
            errors.append(str(exc))
        self.notifiers: dict[str, Any] = {}
        for spec in config.notifiers:
            try:
                self.notifiers[spec.name] = instantiate(spec)
            except ConfigError as exc:
                errors.append(str(exc))
        if errors:
            raise ConfigError("\n".join(errors))
        self.device = device or resolve_device(config.device)
        self.feed_registry = feed_registry(config)
        self._work = threading.RLock()        # processing and training never overlap (the feed watcher and the timers share them)

    def context(self, kind: str, name: str, feed: ResolvedFeed | None = None) -> Context:
        return Context(http=self.http, store=self.store, device=self.device,
                       log=logging.getLogger(f"scout.{kind}.{name}"), base=self.config.base,
                       data_dir=self.config.data_dir, profile=feed.description if feed else "",
                       feed=feed.context() if feed else None)

    # -- feeds ------------------------------------------------------------

    def feedset(self) -> FeedSet:
        """Every feed defined in config/feeds and in the page, validated."""
        return self.feed_registry.current()

    @staticmethod
    def _scope(stage: Stage) -> str:
        return getattr(getattr(type(stage), "manifest", None), "scope", "corpus")

    def corpus_stages(self) -> list[tuple[PluginSpec, Stage]]:
        return [(s, p) for s, p in self.stages if self._scope(p) == "corpus"]

    def feed_plan(self, feed: ResolvedFeed) -> tuple[list[tuple[PluginSpec, Stage]], str]:
        """The stages this feed runs, built with the pipeline defaults overridden by its profile and definition,
        and a fingerprint of everything that decides what it shows (when it changes the feed is rebuilt)."""
        built, effective = feed_stages(self.config, feed)
        return built, feed.fingerprint(effective)

    # -- jobs -------------------------------------------------------------

    def collect(self, name: str, dry_run: bool = False) -> CollectResult:
        """Fetch one source and store its native records in its own database (or, dry, just show the items)."""
        if name not in self.sources:
            raise KeyError(f"no source named {name!r} (configured: {', '.join(self.sources) or 'none'})")
        _, plugin = self.sources[name]
        ctx = self.context("source", name)
        run_id = None if dry_run else self.store.start_run(f"source:{name}")
        db = None if dry_run else self.source_db(name)
        items: list[Item] = []
        new = 0
        try:
            fetched_at = utcnow()
            for record in plugin.records(ctx):
                item = plugin.to_item(record)
                items.append(item)
                if db is None:
                    continue
                if db.add(item.source, record_key(item.url, item.title), item.url, record.model_dump(mode="json"),
                          fetched_at, plugin.schema_version, plugin.volatile_fields):
                    new += 1
                else:
                    self.store.touch(item, fetched_at)                # seen again: still live
        except Exception as exc:
            if run_id is not None:
                self.store.finish_run(run_id, ok=False, count=len(items), new=new, error=_brief(exc))
            raise
        if dry_run:
            items = self._dry_run(items)
        else:
            self.store.finish_run(run_id, ok=True, count=len(items), new=new)
        return CollectResult(name, items, new)

    def _dry_run(self, items: list[Item]) -> list[Item]:
        for spec, stage in self.stages:
            if stage.dry_run:
                items = stage.run(items, self.context("stage", spec.name))
        return items

    def source_for(self, name: str) -> Source | None:
        """The configured source called `name`; `ingest` is built in and needs no config entry."""
        if name in self.sources:
            return self.sources[name][1]
        if name == "ingest":
            if "ingest" not in self._builtin:
                cls = registry.get("source", "ingest")
                self._builtin["ingest"] = cls(cls.Params())
            return self._builtin["ingest"]
        return None

    def source_db(self, name: str) -> SourceDB:
        """The database of source entry `name`, laid out after its Record model."""
        plugin = self.source_for(name)
        return self.store.source_db(name, type(plugin).Record if plugin is not None else None)

    def _pending(self, limit: int) -> list[tuple[str, LogEntry]]:
        """Up to `limit` records not yet processed: configured sources in config order, then any other database."""
        files = self.store.source_dbs()
        batch: list[tuple[str, LogEntry]] = []
        for name in [*self.sources, *sorted(n for n in files if n not in self.sources)]:
            if name in files and len(batch) < limit:
                batch += [(name, entry) for entry in self.source_db(name).pending(limit - len(batch))]
        return batch

    def _to_item(self, name: str, entry: LogEntry) -> Item | None:
        plugin = self.source_for(name)
        if plugin is None:
            log.warning("record %s of %r: that source is not configured; skipped", entry.id, name)
            return None
        try:
            return plugin.to_item(plugin.load_record(entry.payload))
        except Exception:
            log.exception("could not map record %s of %s; skipped", entry.id, name)
            return None

    def process(self, rebuild: bool = False) -> int:
        """Run the shared stages over every record not yet processed, then bring the feeds up to date; returns items saved."""
        with self._work:
            return self._process(rebuild)

    def _process(self, rebuild: bool) -> int:
        """Corpus job in batches: each batch is saved before the next starts, so a first run over thousands of postings
        fills the corpus (and, every so often, the feeds) as it goes and a crash loses only the batch in flight."""
        run_id = self.store.start_run("process")
        saved = total = 0
        feeds = None
        try:
            if rebuild:
                self.store.reset_items()
            feeds = self.feedset()
            stages = self.corpus_stages()           # the shared stages run here; each feed's stages in its own job
            last_feeds = time.monotonic()
            first = True
            while True:
                records = self._pending(self.batch_size)
                if not records and not first:
                    break
                first = False
                items = []
                for name, entry in records:
                    item = self._to_item(name, entry)
                    if item is None:
                        continue
                    item.first_seen = item.last_seen = entry.fetched_at
                    item.sightings = [{"source": item.source, "url": item.url, "seen_at": entry.fetched_at,
                                       "key": record_key(item.url, item.title)}]
                    items.append(item)
                saved += self.store.save_items(self.run_stages(items, stages))
                for name in {n for n, _ in records}:
                    self.source_db(name).mark_processed(e.id for n, e in records if n == name)
                total += len(records)
                if records:
                    log.info("processed %d records (%d so far)", len(records), total)
                if feeds and records and time.monotonic() - last_feeds >= self.FEEDS_EVERY:
                    self.process_feeds(feeds)               # show progress; the last batch is followed by a final pass
                    last_feeds = time.monotonic()
                if not records:
                    break
        except Exception as exc:
            self.store.finish_run(run_id, ok=False, count=saved, new=total, error=_brief(exc))
            raise
        self.store.finish_run(run_id, ok=True, count=saved, new=total)
        self.process_feeds(feeds)
        return saved

    def run_stages(self, items: list[Item], stages: list[tuple[PluginSpec, Stage]] | None = None,
                   ctx: Context | None = None) -> list[Item]:
        for spec, stage in self.stages if stages is None else stages:
            try:
                items = stage.run(items, ctx.named(f"scout.stage.{spec.name}") if ctx else self.context("stage", spec.name))
            except Exception:
                # Fail small: a broken stage is skipped, the others still run.
                log.exception("stage %s failed; continuing without it", spec.name)
        return items

    def sync_feeds(self, feeds: FeedSet | None = None) -> dict[str, tuple[list[tuple[PluginSpec, Stage]], str] | Exception]:
        """Make the database match the feed files (add, update, remove) and return each feed's plan, or the error
        that stops it. Cheap; nothing is processed."""
        feeds = feeds if feeds is not None else self.feedset()
        plans: dict[str, tuple[list[tuple[PluginSpec, Stage]], str] | Exception] = {}
        for feed in feeds:
            try:
                plans[feed.name] = self.feed_plan(feed)
            except Exception as exc:                      # an invalid override breaks that feed only
                plans[feed.name] = exc
        fingerprints = {n: p[1] if isinstance(p, tuple) else f"invalid:{p}" for n, p in plans.items()}
        feedlib.sync(self.store, feeds, fingerprints)
        return plans

    def process_feeds(self, feeds: FeedSet | None = None, only: str | None = None, rebuild: bool = False) -> dict[str, int]:
        """Bring every feed (or just `only`) up to date with the corpus. A broken feed is logged and skipped."""
        with self._work:
            return self._process_feeds(feeds, only, rebuild)

    def _process_feeds(self, feeds: FeedSet | None, only: str | None, rebuild: bool) -> dict[str, int]:
        feeds = feeds if feeds is not None else self.feedset()
        if only is not None and feeds.get(only) is None:
            raise KeyError(f"no feed named {only!r} (defined: {', '.join(f.name for f in feeds) or 'none'})")
        plans = self.sync_feeds(feeds)
        saved: dict[str, int] = {}
        for feed in feeds:
            if only is not None and feed.name != only:
                continue
            plan = plans[feed.name]
            run_id = self.store.start_run(f"feed:{feed.name}")
            try:
                if isinstance(plan, Exception):
                    raise plan
                saved[feed.name] = self.run_feed(feed, *plan, rebuild=rebuild)
            except Exception as exc:
                log.exception("feed %s failed; the others continue", feed.name)
                self.store.finish_run(run_id, ok=False, error=_brief(exc))
            else:
                self.store.finish_run(run_id, ok=True, count=saved[feed.name])
        return saved

    def run_feed(self, feed: ResolvedFeed, stages: list[tuple[PluginSpec, Stage]], fingerprint: str,
                 rebuild: bool = False) -> int:
        """One feed's job: take the corpus items changed since its cursor, run its stages on copies, record what it
        decided in `feed_items`. A changed definition (fingerprint) or `rebuild` starts the feed over."""
        record = self.store.get_feed(feed.name)
        fresh = rebuild or record is None or record.processed_hash != fingerprint
        cursor = 0 if fresh else record.cursor
        if fresh:
            self.store.clear_feed_items(feed.name)
        top = self.store.max_rev()                        # read first: anything saved meanwhile is picked up next run
        batch = self.store.items_since(cursor)
        corpus_tags = {i.id: set(i.tags) for i in batch}
        for item in batch:                                # copies of corpus items carry no personal state
            item.clear_personal()
        ctx = self.context("feed", feed.name, feed)
        for _, stage in self.corpus_stages():
            try:
                stage.prepare_feed(ctx)
            except Exception:
                log.exception("preparing feed %s failed in a stage; continuing", feed.name)
        # Even with nothing new the stages run, so rank re-scores the live set for urgency and fresh labels.
        out = self.run_stages(batch, stages, ctx)
        rows, kept = [], set()
        for item in out:
            kept.add(item.id)
            if item.id in corpus_tags:
                rows.append(FeedItemRow(item.id, item.eligibility.get("verdict"), item.eligibility.get("reasons", []),
                                        [t for t in item.tags if t not in corpus_tags[item.id]]).decided(item))
            else:                                         # an older item the ranker re-scored: keep its verdict
                row = self.store.feed_item_row(feed.name, item.id)
                if row is not None:
                    rows.append(row.decided(item))
        for item_id in corpus_tags.keys() - kept:
            rows.append(FeedItemRow(item_id, DROPPED, [ctx.drops.get(item_id, "removed by a stage")]))
        saved = self.store.save_feed_items(feed.name, rows)
        self.store.set_feed_cursor(feed.name, top, fingerprint)
        return saved

    def train(self, only: str | None = None) -> dict[str, Any]:
        """Fit every learning stage: shared ones once, feed ones once per feed from that feed's own labels.
        Reports are keyed by stage name, or `stage@feed` for a feed's."""
        with self._work:
            return self._train(only)

    def _train(self, only: str | None) -> dict[str, Any]:
        run_id = self.store.start_run("train")
        reports: dict[str, Any] = {}
        failed: list[str] = []

        def fit(key: str, stage: Stage, ctx: Context) -> None:
            try:
                reports[key] = stage.fit(ctx)
            except Exception as exc:
                log.exception("fit for %s failed", key)
                reports[key] = {"error": _brief(exc)}
                failed.append(key)

        feeds = self.feedset()
        if only is not None and feeds.get(only) is None:
            self.store.finish_run(run_id, ok=False, error=f"no feed named {only!r}")
            raise KeyError(f"no feed named {only!r} (defined: {', '.join(f.name for f in feeds) or 'none'})")
        for spec, stage in self.corpus_stages():
            if stage.learns() and only is None:
                fit(spec.name, stage, self.context("stage", spec.name))
        for feed in feeds:
            if only is not None and feed.name != only:
                continue
            try:
                stages, _ = self.feed_plan(feed)
            except Exception as exc:
                reports[f"feed:{feed.name}"] = {"error": _brief(exc)}
                failed.append(feed.name)
                continue
            for spec, stage in stages:
                if stage.learns():
                    fit(f"{spec.name}@{feed.name}", stage, self.context("stage", spec.name, feed))
        self.store.finish_run(run_id, ok=not failed, count=len(reports),
                              error=", ".join(failed) or None)
        return reports

    def playbooks(self) -> dict[str, Any]:
        """Every playbook, shared and personal."""
        from scout.core import plans
        try:
            return plans.load_playbooks(self.config.playbooks_dir, self.config.personal_dir)
        except FeedError as exc:
            raise ConfigError(str(exc)) from None

    def notify(self, today: date | None = None) -> int:
        """Send the deadline reminders that are due through every configured notifier; returns how many were sent.
        A reminder counts as sent once one notifier delivered it; with no notifier configured nothing is recorded."""
        if not self.notifiers:
            return 0
        run_id = self.store.start_run("notify")
        sent, errors = 0, []
        for reminder in notifylib.due(self.store, [f.name for f in self.feedset()], today or date.today()):
            delivered = False
            for name, notifier in self.notifiers.items():
                try:
                    notifier.send(reminder.notice(), self.context("notifier", name))
                    delivered = True
                except Exception as exc:
                    log.warning("notifier %s failed: %s", name, exc)
                    errors.append(f"{name}: {_brief(exc)}")
            if delivered:
                self.store.record_notice(reminder.feed, reminder.item.id, reminder.key)
                sent += 1
        self.store.finish_run(run_id, ok=not errors, count=sent, error="; ".join(errors[:3]) or None)
        return sent

    def backup(self) -> Path:
        run_id = self.store.start_run("backup")
        try:
            path = self.store.backup(self.config.data_dir / "backups")
        except Exception as exc:
            self.store.finish_run(run_id, ok=False, error=_brief(exc))
            raise
        self.store.finish_run(run_id, ok=True, count=1)
        return path

    def check(self) -> list[CheckResult]:
        """Live smoke test: every source must return at least one item."""
        results: list[CheckResult] = []
        for name, (_, plugin) in self.sources.items():
            try:
                results += [CheckResult(f"{name}: {r.target}" if r.target != name else name, r.ok, r.detail)
                            for r in plugin.check(self.context("source", name))]
            except Exception as exc:
                results.append(CheckResult(name, False, _brief(exc)))
        return results


def _brief(exc: BaseException) -> str:
    return "".join(traceback.format_exception_only(type(exc), exc)).strip()[:500]
