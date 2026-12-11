"""The regression oracle: the shipped profile plus one broad feed over recorded sources must produce exactly the feed
recorded in tests/golden/single_feed.json: verdicts, reasons, goals served, scores, and the composed order with its
slots. Regenerate it (REGENERATE_GOLDEN=1) only for an intended change, and read the diff."""

import json
import os
from pathlib import Path

import pytest
import yaml

from scout.core.api import item_summary
from scout.core.pipeline import Config, Pipeline
from scout.core.store import FeedQuery, Store
from scout.testing import REPO, FakeWeb, make_http, write_project
from tests.golden.single_feed_inputs import FROZEN, fixture_sources, freeze_clock, normalise, pipeline_yaml

GOLDEN = Path(__file__).parent / "golden" / "single_feed.json"

PROFILE = (REPO / "config/profiles/me.yaml").read_text()   # the shipped template profile
# The single-person engine's profile text and taxonomy, frozen here, are now simply this feed's interests.
_TAXONOMY = yaml.safe_load((Path(__file__).parent / "golden" / "taxonomy.yaml").read_text())
FEED = yaml.safe_dump({
    "title": "Everything, as the single-person engine ranked it",
    "profile": "me",
    "interests": {"description": (Path(__file__).parent / "golden" / "profile.md").read_text(),
                  "keywords": _TAXONOMY["tiers"], "orgs": _TAXONOMY["orgs"]},
}, sort_keys=False)


def build(tmp_path, monkeypatch, batch_size=None):
    freeze_clock(monkeypatch)
    _, routes, env = fixture_sources()
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    cfg = Config.load(write_project(tmp_path, pipeline_yaml(), feeds=False), data_dir=tmp_path / "data")
    for folder, text, name in ((cfg.profiles_dir, PROFILE, "me"), (cfg.feeds_dir, FEED, "everything")):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.yaml").write_text(text)
    store = Store(tmp_path / "data/scout.db")
    pipeline = Pipeline(cfg, store, http=make_http(FakeWeb(routes)), device="cpu")
    for name in pipeline.sources:
        pipeline.collect(name)
    if batch_size:
        pipeline.batch_size = batch_size
    pipeline.process()
    return pipeline, store


@pytest.fixture
def built(tmp_path, monkeypatch):
    return build(tmp_path, monkeypatch)


def view(store, feed="everything"):
    items = store.feed_view(feed, FeedQuery(limit=500, today=FROZEN))
    sources = store.sources_for(i.id for i in items)
    return normalise([{**item_summary(i, sources.get(i.id, [])), "verdict": i.eligibility.get("verdict"),
                       "reasons": i.eligibility.get("reasons", [])} for i in items])


def test_one_feed_reproduces_the_recorded_feed(built):
    _, store = built
    if os.environ.get("REGENERATE_GOLDEN"):
        GOLDEN.write_text(json.dumps(view(store), indent=1, ensure_ascii=False, sort_keys=True) + "\n")
    assert view(store) == json.loads(GOLDEN.read_text())


def test_the_corpus_carries_no_personal_state(built):
    _, store = built
    columns = {c[1] for c in store._query("PRAGMA table_info(items)")}
    assert not columns & {"score", "why", "explore", "status", "serves", "position", "slot"}
    assert all("verdict" not in i.eligibility for i in store.items_since(0))


def test_running_again_changes_nothing(built):
    pipeline, store = built
    before = view(store)
    pipeline.process()
    pipeline.process_feeds()
    assert view(store) == before


def test_rebuilding_a_feed_gives_the_same_feed(built):
    pipeline, store = built
    before = view(store)
    pipeline.process_feeds(only="everything", rebuild=True)
    assert view(store) == before


def test_dropped_items_can_be_explained(built):
    _, store = built
    dropped = store._query("SELECT item_id, reasons FROM feed_items WHERE feed = 'everything' AND verdict = 'dropped'")
    assert all(json.loads(r["reasons"])[0] for r in dropped)


def test_a_feed_can_be_processed_on_its_own(built, capsys):
    from scout import cli
    pipeline, store = built
    before = view(store)
    assert cli.cmd_process(pipeline.config, type("A", (), {"feed": "everything", "all": True})()) == 0
    assert view(store) == before
    assert cli.cmd_process(pipeline.config, type("A", (), {"feed": "nope", "all": False})()) == 2
    assert "no feed named 'nope'" in capsys.readouterr().err


@pytest.mark.parametrize("batch", [1, 5, 7])
def test_processing_in_small_batches_gives_the_same_feed(tmp_path, monkeypatch, batch):
    """Saving after every few records must not change what the feed shows."""
    _, store = build(tmp_path, monkeypatch, batch_size=batch)
    assert view(store) == json.loads(GOLDEN.read_text())


def test_each_batch_is_saved_before_the_next_starts(tmp_path, monkeypatch):
    pipeline, store = build(tmp_path, monkeypatch)
    pipeline.process(rebuild=True)
    seen = []
    real = store.save_items
    store.save_items = lambda items: seen.append(store.count_items()) or real(items)
    pipeline.batch_size = 10
    pipeline.process(rebuild=True)
    assert len(seen) > 2 and seen == sorted(seen) and seen[0] < seen[-1]       # the corpus grew batch by batch


def test_a_crash_midway_keeps_what_was_already_saved(tmp_path, monkeypatch):
    pipeline, store = build(tmp_path, monkeypatch)
    pipeline.batch_size = 10
    calls = {"n": 0}
    real = pipeline.run_stages

    def flaky(items, *a, **k):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("disk full")
        return real(items, *a, **k)
    store.reset_items()
    pipeline.run_stages = flaky
    with pytest.raises(RuntimeError):
        pipeline.process()
    assert 0 < store.count_items() and any(db.pending() for db in store.source_dbs().values())
    pipeline.run_stages = real
    pipeline.process()                                                          # picks up where it stopped
    assert view(store) == json.loads(GOLDEN.read_text())
