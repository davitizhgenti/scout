"""The fixed input for the single-feed regression oracle: every source's recorded fixtures, replayed
offline, through the shipped stage configuration, with the clock frozen."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml

from scout.testing import REPO, FakeWeb, make_http, write_project

FROZEN = date(2026, 11, 15)
SOLVER_OR_LOCAL = {"sirop_search", "mailbox", "push", "html_list", "json_api", "rss", "curated_file"}


def fixture_sources() -> tuple[list[dict], dict[str, str], dict[str, str]]:
    """(pipeline source entries, web routes, environment) built from the plugins' own fixture recipes."""
    from scout.core import registry
    registry.discover()
    entries, routes, env = [], {}, {}
    for name in registry.names("source"):
        m = getattr(registry.get("source", name), "manifest", None)
        if m is None or m.kind != "source" or m.name in SOLVER_OR_LOCAL or not m.fixtures.routes:
            continue
        folder = Path(registry.get("source", name).folder)
        for route, file in m.fixtures.routes.items():
            routes[route] = (folder / "fixtures" / file).read_text()
        env.update(m.fixtures.env)
        entries.append({"use": name, **m.fixtures.params})
    entries.append({"use": "curated_file", "name": "recurring", "file": "config/recurring.yaml"})
    return entries, routes, env


def stage_entries() -> list[dict]:
    """The shipped stages, without the parts that need model downloads."""
    stages = yaml.safe_load((REPO / "config/pipeline.yaml").read_text())["stages"]
    out = []
    for s in stages:
        if s["use"] in ("embed", "match"):         # no models; and the single-person engine had no relevance gate
            continue
        s = dict(s)
        if s["use"] == "extract":
            s.pop("model", None)
        if s["use"] == "classify":
            s["model"] = None
        out.append(s)
    return out


def pipeline_yaml() -> str:
    sources, _, _ = fixture_sources()
    return yaml.safe_dump({"contact": "test@example.com", "sources": sources,
                           "stages": stage_entries(), "formats": ["atom", "ics"]}, sort_keys=False)


def freeze_clock(monkeypatch) -> None:
    from scout.core import registry
    registry.discover()
    for kind, name in (("stage", "eligibility"), ("stage", "rank"), ("stage", "rerank"), ("stage", "extract"),
                       ("source", "curated_file")):
        monkeypatch.setattr(registry.get(kind, name), "today", staticmethod(lambda: FROZEN))


def normalise(items: list[dict]) -> list[dict]:
    """The comparable shape of a feed: what a person sees, in the order they see it."""
    keep = ("id", "title", "org", "kind", "country", "remote", "deadline", "starts", "level", "verdict", "reasons",
            "tags", "score", "explore", "serves", "position", "slot", "status", "sources")
    rows = [{k: i.get(k) for k in keep} for i in items]
    for r in rows:
        r["tags"] = sorted(r["tags"] or [])
        r["sources"] = sorted(r["sources"] or [])
    return sorted(rows, key=lambda r: (r["position"] is None, r["position"] or 0, -(r["score"] or 0), r["id"]))
