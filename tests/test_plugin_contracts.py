"""One contract per plugin kind. It runs for every folder in sources/ and plugins/, so a new plugin
is checked the moment it is added and cannot be inconsistent with the others."""

from __future__ import annotations

import ast
import dataclasses
import importlib
import logging
from pathlib import Path

import pytest

from scout.core import registry
from scout.core.docgen import render_readme

from scout.core.item import Item
from scout.core.pipeline import PluginSpec, instantiate
from scout.core.plugin import Context, FeedContext, Format, Source, Stage
from scout.core.store import Store
from scout.testing import PLUGINS, REPO, SOURCES, FakeSolver, FakeWeb, make_http, make_item

FOLDER_KINDS = [(SOURCES, "source"), (PLUGINS / "connectors", "connector"), (PLUGINS / "stages", "stage"),
                (PLUGINS / "formats", "format")]
FOLDERS = [pytest.param(folder, kind, id=f"{kind}:{folder.name}")
           for root, kind in FOLDER_KINDS if root.is_dir()
           for folder in sorted(p for p in root.iterdir() if (p / "plugin.py").is_file())]
REGISTRY_KIND = {"source": "source", "connector": "source", "stage": "stage", "format": "format"}
RECORD_KINDS = ("source", "connector")


def loaded(folder: Path, kind: str):
    registry.discover()
    assert folder.name not in registry.load_errors, f"failed to load: {registry.load_errors.get(folder.name)}"
    cls = registry.get(REGISTRY_KIND[kind], folder.name)
    assert cls.folder == folder and cls.manifest.kind == kind
    return cls


# -- every kind ---------------------------------------------------------------------------

@pytest.mark.parametrize("folder, kind", FOLDERS)
def test_standard_files(folder, kind):
    required = ["plugin.yaml", "plugin.py", "README.md"] + (["schema.py"] if kind in RECORD_KINDS else [])
    for name in required:
        assert (folder / name).is_file(), f"{name} is missing"
    if kind in RECORD_KINDS:
        assert (folder / "fixtures").is_dir(), "fixtures/ is missing"
    assert list((folder / "tests").glob("test_*.py")), "tests/ needs at least one test"


@pytest.mark.parametrize("folder, kind", FOLDERS)
def test_loads_with_its_manifest(folder, kind):
    cls = loaded(folder, kind)
    assert cls.manifest.name == folder.name and cls.manifest.title


@pytest.mark.parametrize("folder, kind", FOLDERS)
def test_readme_is_up_to_date(folder, kind):
    assert (folder / "README.md").read_text() == render_readme(loaded(folder, kind)), "run `scout docs`"


@pytest.mark.parametrize("folder, kind", FOLDERS)
def test_every_parameter_is_documented(folder, kind):
    """What a user can put in pipeline.yaml must be explained: the README and the API show it."""
    cls = loaded(folder, kind)
    undocumented = [f for f, info in cls.Params.model_fields.items() if not info.description]
    assert not undocumented, f"parameters without a description (Field(description=...)): {undocumented}"


# -- sources and connectors: native records ------------------------------------------------

RECORD_FOLDERS = [p for p in FOLDERS if p.values[1] in RECORD_KINDS]


@pytest.mark.parametrize("folder, kind", RECORD_FOLDERS)
def test_every_native_field_is_documented(folder, kind):
    cls = loaded(folder, kind)
    assert issubclass(cls, Source) and cls.Record.model_json_schema()["properties"]
    undocumented = [f for f, info in cls.Record.model_fields.items() if not info.description]
    assert not undocumented, f"fields without a description in schema.py: {undocumented}"


@pytest.mark.parametrize("folder, kind", RECORD_FOLDERS)
def test_replays_offline_into_valid_items(folder, kind, tmp_path, monkeypatch):
    cls = loaded(folder, kind)
    recipe = cls.manifest.fixtures
    if not (recipe.routes or recipe.solver_pages or recipe.replay):
        pytest.skip("push or email: covered by its own tests")
    for key, value in recipe.env.items():
        monkeypatch.setenv(key, value)
    web = FakeWeb({route: (folder / "fixtures" / file).read_text() for route, file in recipe.routes.items()})
    http = make_http(web)
    if recipe.solver_pages:
        web.routes["contract.solver"] = FakeSolver([(folder / "fixtures" / f).read_text() for f in recipe.solver_pages])
        http.solver = "http://contract.solver:8191/v1"
    ctx = Context(http=http, store=Store(":memory:"), device="cpu", log=logging.getLogger("contract"),
                  base=REPO, data_dir=tmp_path)
    feed = instantiate(PluginSpec("source", folder.name, folder.name, dict(recipe.params)))
    records = list(feed.records(ctx))
    assert records, "the recorded fixtures produced no records"
    for record in records:
        assert isinstance(record, cls.Record)
        assert not (record.model_extra or {}), f"undeclared fields in fixtures: {sorted(record.model_extra)}"
        item = feed.to_item(record)
        assert isinstance(item, Item) and item.id and item.title and item.source
        assert item.source.startswith(folder.name)
        assert item.kind is None or not cls.manifest.kinds or item.kind in cls.manifest.kinds
        assert feed.to_item(feed.load_record(record.model_dump(mode="json"))).to_dict() == item.to_dict(), \
            "to_item must be deterministic and survive a JSON round trip of the record"


@pytest.mark.parametrize("folder, kind", [p for p in FOLDERS if p.values[1] == "source"])
def test_a_source_declares_and_uses_a_connector(folder, kind):
    cls = loaded(folder, kind)
    connector = cls.manifest.connector
    assert connector, "plugin.yaml must name the connector the source reads with (`connector:`)"
    assert registry.get("source", connector).manifest.kind == "connector"
    used = {node.attr for node in ast.walk(ast.parse((folder / "plugin.py").read_text()))
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute) and node.value.attr == "connector"}
    provided = set(registry.get("source", connector).manifest.provides)
    assert used and used <= provided, f"plugin.py should use what {connector} provides ({sorted(provided)}), uses {sorted(used)}"


@pytest.mark.parametrize("folder, kind", [p for p in FOLDERS if p.values[1] == "connector"])
def test_a_connector_provides_what_it_declares(folder, kind):
    cls = loaded(folder, kind)
    modules = [importlib.import_module(f"{registry.PLUGINS_PACKAGE}.connectors.{folder.name}.{p.stem}")
               for p in folder.glob("*.py")]
    missing = [name for name in cls.manifest.provides if not any(hasattr(m, name) for m in modules)]
    assert not missing, f"plugin.yaml `provides` lists what no module defines: {missing}"


# -- stages: they change only what they declare ---------------------------------------------

def sample_items() -> list[Item]:
    return [make_item("Quantitative Trader Intern", description="Apply by 30 November 2099. Bachelor students. "
                      "Market making in options.", location="Amsterdam", days=None),
            make_item("Summer School in Finance", url="https://example.org/school?utm_source=x",
                      description="<p>Open to all nationalities.</p>", source="rss:feed")]


@pytest.mark.parametrize("folder, kind", [p for p in FOLDERS if p.values[1] == "stage"])
def test_a_stage_changes_only_the_fields_it_declares(folder, kind, make_ctx):
    ctx = make_ctx(base=REPO)               # paths such as config/domains.yaml resolve like in a real run
    cls = loaded(folder, kind)
    m = cls.manifest
    assert issubclass(cls, Stage) and m.learns == cls.learns(), "`learns` must match whether the stage has fit()"
    if m.needs_ml:
        pytest.skip("needs the ml extra and model downloads")
    personal = {"score", "why", "explore", "status"}
    if m.scope == "corpus":
        assert not personal & set(m.writes), f"a shared stage must not write personal fields {sorted(personal & set(m.writes))}"
    else:       # a feed stage works for one feed: run it as that feed, as the pipeline does
        ctx = dataclasses.replace(ctx, feed=FeedContext("sample", description="Quantitative trading internships in Europe",
                                                        topics=("finance",), keywords={"A": ("market making",)}, has_profile=True))
    stage = cls(cls.Params(**m.sample_params))
    before = sample_items()
    after = stage.run([Item.from_dict(i.to_dict()) for i in before], ctx)
    if not (m.drops_items or m.adds_items):
        assert len(after) == len(before), "a stage that neither drops nor adds items must return them all"
    pairs = zip(before, after) if len(after) == len(before) else \
        ((b, a) for b in before for a in after if a.id == b.id)
    for b, a in pairs:
        old, new = b.to_dict(), a.to_dict()
        changed = {k for k in old if old[k] != new[k]}
        assert changed <= set(m.writes), f"changed {sorted(changed - set(m.writes))}, not declared in `writes`"


# -- formats ------------------------------------------------------------------------------

@pytest.mark.parametrize("folder, kind", [p for p in FOLDERS if p.values[1] == "format"])
def test_a_format_renders(folder, kind):
    cls = loaded(folder, kind)
    assert issubclass(cls, Format) and cls.media_type == cls.manifest.media_type
    items = sample_items()
    items[0].deadline = items[0].deadline or __import__("datetime").date(2099, 1, 1)
    out = cls(cls.Params()).render(items)
    assert isinstance(out, str) and out.strip()


# -- generated docs -------------------------------------------------------------------------

def test_generated_docs_are_up_to_date():
    """Every plugin README and docs/schema.md match the code. Fix with `scout docs`."""
    from scout.core import docgen
    registry.discover()
    assert [p.relative_to(REPO) for p in docgen.stale(REPO) if p.is_relative_to(REPO)] == []
