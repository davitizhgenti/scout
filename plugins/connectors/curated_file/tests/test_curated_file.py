from datetime import date

import pytest

from scout.core import registry
from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import REPO

SAMPLE = "plugins/connectors/curated_file/fixtures/sample.yaml"


def recurring(**params):
    """Configured the way pipeline.yaml does: `use: curated_file` named `recurring`."""
    return instantiate(PluginSpec("source", "curated_file", "recurring", {"file": SAMPLE, **params}))


@pytest.fixture
def feed(ctx, monkeypatch):
    cls = registry.get("source", "recurring")
    monkeypatch.setattr(cls, "today", staticmethod(lambda: date(2026, 10, 24)))
    f = recurring()
    ctx = ctx.__class__(**{**ctx.__dict__, "base": REPO})
    return f, {r.title: f.to_item(r) for r in f.records(ctx)}


def test_firm_entry(feed):
    item = feed[1]["Firm Scholarship"]
    assert item.deadline == date(2099, 11, 30) and item.tags == [] and item.source == "recurring"
    assert item.level == ["bachelor"] and item.description == "Needs a top-10% record."


def test_past_deadline_rolls_forward_and_is_flagged(feed):
    old = feed[1]["Old Programme"]
    assert old.deadline == date(2027, 1, 15) and old.tags == ["estimated", "to_confirm"]


def test_roll_forward_can_be_turned_off(ctx, monkeypatch):
    cls = registry.get("source", "recurring")
    monkeypatch.setattr(cls, "today", staticmethod(lambda: date(2026, 10, 24)))
    f = recurring(roll_forward=False)
    ctx = ctx.__class__(**{**ctx.__dict__, "base": REPO})
    old = next(f.to_item(r) for r in f.records(ctx) if r.title == "Old Programme")
    assert old.deadline == date(2001, 1, 15) and old.tags == []      # has a URL and a deadline: nothing to confirm


def test_unconfirmed_entry(feed):
    entry = feed[1]["Unconfirmed Programme"]
    assert entry.url == "" and entry.tags == ["to_confirm"] and "winter" in entry.description


def test_leap_day_rolls_to_the_28th():
    import importlib
    module = importlib.import_module("scout_plugins.connectors.curated_file.plugin")
    assert module.roll_forward(date(2024, 2, 29), date(2025, 1, 1)) == date(2025, 2, 28)


def test_unknown_fields_and_kinds_are_rejected(tmp_path, ctx):
    bad = tmp_path / "bad.yaml"
    bad.write_text("- title: X\n  colour: red\n")
    with pytest.raises(RuntimeError, match="every target failed"):
        list(recurring(file=str(bad)).records(ctx))
    assert "colour" in recurring(file=str(bad)).check(ctx)[0].detail
    bad.write_text("- title: X\n  kind: gig\n")
    assert "kind must be one of" in recurring(file=str(bad)).check(ctx)[0].detail


def test_your_own_extra_file_is_read_when_it_exists(tmp_path, ctx):
    from scout_plugins.connectors.curated_file.reader import YamlListReader
    (tmp_path / "shared.yaml").write_text("- title: Shared\n")
    reader = YamlListReader("shared.yaml", label="x", also=("mine.yaml",))
    assert [e["title"] for e in reader.read("x", ctx.__class__(**{**ctx.__dict__, "base": tmp_path}))] == ["Shared"]
    (tmp_path / "mine.yaml").write_text("- title: Mine\n")
    assert [e["title"] for e in reader.read("x", ctx.__class__(**{**ctx.__dict__, "base": tmp_path}))] == ["Shared", "Mine"]
