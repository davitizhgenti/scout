"""Manifests: the `plugin.yaml` every plugin folder carries, one model per kind.

    kind: source      a concrete provider in sources/<name>/ (a real site)
    kind: connector   a reusable way of reading data in plugins/connectors/<name>/; it exposes a
                      Reader for sources and registers a generic source plugin for ad-hoc use
    kind: stage       a processing step in plugins/stages/<name>/
    kind: format      a feed renderer in plugins/formats/<name>/
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from opp.core.item import KINDS, Item


class FixtureRecipe(BaseModel):
    """How the shared contract test replays a source or connector offline."""

    routes: dict[str, str] = {}          # "host/path-prefix" -> file in fixtures/
    params: dict[str, Any] = {}          # plugin params to instantiate it with
    env: dict[str, str] = {}             # environment variables it needs
    solver_pages: list[str] = []         # files served, in order, by a fake FlareSolverr
    replay: bool = False                 # replay even without routes (plugins that read local files)


class PluginManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["source", "connector", "stage", "format"]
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


MODELS: dict[str, type[PluginManifest]] = {
    "source": SourceManifest, "connector": SourceManifest, "stage": StageManifest, "format": FormatManifest,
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
