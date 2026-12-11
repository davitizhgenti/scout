"""Everything the engine knows about its plugins, sources and items, assembled for the API and the CLI.

Kept apart from the HTTP layer so it can be tested and reused without a web server.
"""

from __future__ import annotations

import os
import re
from typing import Any

from pydantic import BaseModel, TypeAdapter

from scout.core import registry
from scout.core.item import Item, to_iso
from scout.core.pipeline import Config, PluginSpec
from scout.core.store import FeedQuery, Store
from scout.core.vocab import vocabularies

EMPTY_RUNS_FLAG = 3
SAMPLE = 500       # records looked at for fill rates


def type_name(annotation: Any) -> str:
    if annotation is None or annotation is type(None):
        return "none"
    name = getattr(annotation, "__name__", None)
    if name and not getattr(annotation, "__args__", None):
        return name
    text = str(annotation).replace("typing.", "").replace("datetime.", "").replace("<class '", "").replace("'>", "")
    text = re.sub(r"\b(?:scout_sources|scout_plugins)(?:\.\w+)*\.(\w+)", r"\1", text)   # nested schema classes by name
    return text.replace("NoneType", "none")


def model_rows(model: type[BaseModel]) -> list[tuple[str, str, str, str]]:
    return [(name, type_name(f.annotation), "yes" if f.is_required() else "no", f.description or "")
            for name, f in model.model_fields.items()]


def users_of(connector: str) -> list[str]:
    return [n for n in registry.names("source")
            if getattr(registry.get("source", n), "manifest", None) and registry.get("source", n).manifest.connector == connector]


def is_empty(value: Any) -> bool:
    """None, empty text and empty containers count as missing; False and 0 are real values."""
    return value is None or value == "" or value == [] or value == {}


def fill_rates(model: type[BaseModel], records: list[dict]) -> dict[str, float]:
    """Share of records in which each declared field has a value."""
    if not records:
        return {name: 0.0 for name in model.model_fields}
    return {name: round(sum(not is_empty(r.get(name)) for r in records) / len(records), 3)
            for name in model.model_fields}


class Catalog:
    """Sources (the code that exists) joined with their configured instances (what runs) and the data stored."""

    def __init__(self, config: Config, store: Store):
        self.config, self.store = config, store

    # -- sources ----------------------------------------------------------

    def plugin_names(self, category: str | None = None) -> list[str]:
        """Registered sources with a manifest; `category` narrows to "source" (real sites) or "connector"."""
        names = [n for n in registry.names("source") if getattr(registry.get("source", n), "manifest", None)]
        return [n for n in names if category is None or registry.get("source", n).manifest.kind == category]

    def instances(self, plugin: str) -> list[PluginSpec]:
        """Configured entries using this plugin; the push connector's built-in `ingest` is always present."""
        found = [s for s in self.config.sources if registry.canonical("source", s.use) == plugin]
        if plugin == registry.canonical("source", "ingest") and not found:
            found = [PluginSpec(kind="source", use="push", name="ingest", params={})]
        return found

    def health(self, name: str, counts: dict[str, int] | None = None) -> dict[str, Any]:
        """How one configured source entry is doing. `flagged`: its last few runs all failed or found nothing."""
        runs = self.store.runs(f"source:{name}", limit=EMPTY_RUNS_FLAG)
        return {
            "last_success": to_iso(self.store.last_success(f"source:{name}")),
            "last_count": runs[0]["count"] if runs else None,
            "last_error": runs[0]["error"] if runs and not runs[0]["ok"] else None,
            "flagged": len(runs) == EMPTY_RUNS_FLAG and all(not r["ok"] or not r["count"] for r in runs),
            "items": (counts if counts is not None else self.store.item_counts_by_source()).get(name, 0),
        }

    def instance_status(self, spec: PluginSpec) -> dict[str, Any]:
        return {"name": spec.name, "every": spec.every, "params": spec.params, **self.health(spec.name),
                "records": self.store.count_source_records(spec.name)}

    def summary(self, plugin: str) -> dict[str, Any]:
        cls = registry.get("source", plugin)
        m = cls.manifest
        specs = self.instances(plugin)
        return {
            "name": plugin, "category": m.kind, "connector": m.connector, "aliases": m.aliases,
            "title": m.title, "description": m.description, "access": m.access,
            "homepage": m.homepage, "status": m.status, "requires_solver": m.requires_solver,
            "auth_env": m.auth_env, "auth_ok": all(os.environ.get(e) for e in m.auth_env),
            "default_every": m.default_every, "kinds": m.kinds, "schema_version": cls.schema_version,
            "fields": len(cls.Record.model_fields), "configured": [s.name for s in specs],
            "records": sum(self.store.count_source_records(s.name) for s in specs),
        }

    def detail(self, plugin: str) -> dict[str, Any]:
        cls = registry.get("source", plugin)
        specs = self.instances(plugin)
        sample = [r.record for s in specs for r in self.store.source_records(s.name, limit=SAMPLE)]
        rates = fill_rates(cls.Record, sample)
        return {
            **self.summary(plugin),
            "manifest": cls.manifest.model_dump(mode="json"),
            "record_schema": cls.Record.model_json_schema(),
            "params_schema": cls.Params.model_json_schema(),
            "fields_table": [{"field": n, "type": t, "required": r == "yes", "description": d, "fill_rate": rates[n]}
                             for n, t, r, d in model_rows(cls.Record)],
            "sample_size": len(sample),
            "example_record": sample[0] if sample else None,
            "instances": [self.instance_status(s) for s in specs],
        }

    def records(self, plugin: str, instance: str | None, q: str | None, limit: int, offset: int) -> dict[str, Any]:
        names = [s.name for s in self.instances(plugin)]
        if instance is not None:
            if instance not in names:
                raise KeyError(f"{instance!r} is not a configured instance of {plugin} ({', '.join(names) or 'none'})")
            names = [instance]
        rows = [r for n in names for r in self.store.source_records(n, limit=limit + offset, q=q)]
        rows.sort(key=lambda r: r.last_seen, reverse=True)
        total = sum(self.store.count_source_records(n) for n in names)
        return {"total": total, "offset": offset, "count": len(rows[offset:offset + limit]), "records": [
            {"instance": r.instance, "item_source": r.item_source, "url": r.url, "schema_version": r.schema_version,
             "first_seen": to_iso(r.first_seen), "last_seen": to_iso(r.last_seen), "record": r.record}
            for r in rows[offset:offset + limit]]}

    # -- connectors, stages, formats ----------------------------------------

    def plugins(self, kind: str | None = None) -> dict[str, list[dict[str, Any]]]:
        """Every reusable plugin with its manifest and parameters; connectors also list their users."""
        out: dict[str, list[dict[str, Any]]] = {}
        groups = {folder: (registry.REGISTRY_KIND[k], self.plugin_names("connector") if k == "connector"
                           else registry.names(registry.REGISTRY_KIND[k]))
                  for k, (folder, _) in registry.PLUGIN_KINDS.items() if k != "source"}
        for group, (registry_kind, names) in groups.items():
            if kind and kind != group:
                continue
            entries = []
            for name in names:
                cls = registry.get(registry_kind, name)
                if not getattr(cls, "manifest", None):
                    continue
                entry = {**cls.manifest.model_dump(mode="json", exclude={"fixtures"}),
                         "params_schema": cls.Params.model_json_schema()}
                if group == "connectors":
                    entry["used_by"] = users_of(name)
                    entry["configured"] = [s.name for s in self.instances(name)]
                specs = self.config.plugin_specs(registry_kind) if registry_kind != "source" else None
                if specs is not None:
                    entry["enabled"] = any(registry.canonical(registry_kind, s.use) == name for s in specs)
                entries.append(entry)
            out[group] = entries
        return out

    # -- items ------------------------------------------------------------

    def plugin_of(self, instance: str) -> str:
        """The plugin an instance name belongs to (instances may be renamed with `name:`)."""
        spec = next((s for s in self.config.sources if s.name == instance), None)
        return registry.canonical("source", spec.use if spec else instance)

    def source_card(self, instance: str) -> dict[str, Any] | None:
        plugin = self.plugin_of(instance)
        try:
            m = registry.get("source", plugin).manifest
        except KeyError:
            return None
        return {"plugin": plugin, "instance": instance, "title": m.title, "homepage": m.homepage,
                "access": m.access, "terms": m.terms} if m else None

    def item(self, item_id: str, feed: str | None = None, corpus: bool = False) -> dict[str, Any] | None:
        """One item with every source's native record. `feed` shows it as that feed sees it (verdict, score,
        status, its labels); `corpus` shows only what is true of the opportunity itself."""
        item = self.store.get_feed_item(feed, item_id) if feed else self.store.get_item(item_id)
        if item is None:
            return None
        sightings = []
        for s in self.store.sightings(item_id):
            rec = self.store.find_record(s["source"], s["record_key"])
            sightings.append({**{k: v for k, v in s.items() if k != "record_key"}, "instance": rec.instance if rec else None,
                              "source_info": self.source_card(rec.instance) if rec else None,
                              "schema_version": rec.schema_version if rec else None,
                              "record_last_seen": to_iso(rec.last_seen) if rec else None,
                              "record": rec.record if rec else None})
        data = item.to_dict()
        data.pop("sightings", None)
        data["simhash"] = f"{item.simhash:016x}" if item.simhash is not None else None
        data["sources"] = sorted({s["source"] for s in sightings})
        data["sightings"] = sightings
        data["labels"] = [{"label": lab.label, "at": to_iso(lab.at)} for lab in self.store.labels(item_id, feed=feed or "")]
        data["has_embedding"] = self.store.has_vector(item_id)
        data["feed"] = feed
        if corpus:
            for personal in ("score", "why", "explore", "status", "labels", "feed"):
                data.pop(personal, None)
        return data

    # -- the whole data model ---------------------------------------------

    def schema(self) -> dict[str, Any]:
        return {
            "item": TypeAdapter(Item).json_schema(),
            "vocabularies": vocabularies(),
            "sources": {n: {"title": registry.get("source", n).manifest.title,
                            "access": registry.get("source", n).manifest.access,
                            "schema_version": registry.get("source", n).schema_version,
                            "record_schema": registry.get("source", n).Record.model_json_schema()}
                        for n in self.plugin_names()},
        }

    def totals(self) -> dict[str, int]:
        return {"items": self.store.count_items(), "visible": self.store.count_corpus(FeedQuery())}
