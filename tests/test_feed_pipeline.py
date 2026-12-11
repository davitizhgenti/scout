"""Several feeds over one corpus: each decides for itself, none leaks into another."""

from datetime import timedelta

import pytest

from scout.core.item import utcnow
from scout.core.pipeline import Config, Pipeline
from scout.core.store import FeedQuery, Store
from scout.testing import PIPELINE_YAML, REPO, TODAY, make_http, make_item, write_project

STAGES = """
stages:
  - use: normalize
  - use: match
  - use: eligibility
    countries: [NL, DE]
  - use: goals
  - use: rank
  - use: rerank
formats: [atom, ics]
"""

PROFILES = {"georgian": "eligibility: {citizenship: GE}\n", "european": "eligibility: {citizenship: EU}\n"}
FEEDS = {
    "quant": "profile: georgian\ninterests: {topics: [finance.quant]}\n",
    "ml": "profile: european\ninterests: {topics: [cs.ml]}\n",
    "everything-eu": "profile: european\n",
}


def corpus_item(title, topics, description="", **kw):
    item = make_item(title, description=description, kind="internship", days=30, **kw)
    item.topics = list(topics)
    item.first_seen = item.last_seen = utcnow()
    return item


@pytest.fixture
def pipeline(tmp_path, fake_sources):
    yaml_text = PIPELINE_YAML.split("stages:")[0] + STAGES
    cfg = Config.load(write_project(tmp_path, yaml_text, feeds=False), data_dir=tmp_path / "data")
    cfg.domains.write_text((REPO / "config" / "domains.yaml").read_text())          # so unknown topics are caught
    for folder, files in ((cfg.profiles_dir, PROFILES), (cfg.feeds_dir, FEEDS)):
        folder.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (folder / f"{name}.yaml").write_text(text)
    store = Store(":memory:")
    store.save_items([
        corpus_item("Quant Trader", ["finance.quant"], "Market making internship."),
        corpus_item("ML Researcher", ["cs.ml"], "Deep learning research."),
        corpus_item("Quant ML Hybrid", ["finance.quant", "cs.ml"], "Machine learning for trading."),
        corpus_item("EU Only Analyst", ["finance.quant", "cs.ml"], "Open to EU citizens only.", eligibility={"citizenship": "EU"}, country="NL", remote=False),
    ])
    return Pipeline(cfg, store, http=make_http(fake_sources), device="cpu")


def titles(store, feed, **q):
    return sorted(i.title for i in store.feed_view(feed, FeedQuery(limit=50, today=TODAY, **q)))


class TestEachFeedDecidesForItself:
    def test_topics_route_items_to_their_feeds(self, pipeline):
        pipeline.process_feeds()
        assert titles(pipeline.store, "quant") == ["Quant ML Hybrid", "Quant Trader"]
        assert titles(pipeline.store, "ml") == ["EU Only Analyst", "ML Researcher", "Quant ML Hybrid"]
        assert len(titles(pipeline.store, "everything-eu")) == 4          # no interests: everything passes

    def test_the_same_item_gets_a_different_verdict_per_profile(self, pipeline):
        pipeline.process_feeds()
        in_ml = {i.title: i for i in pipeline.store.feed_view("ml", FeedQuery(limit=50, today=TODAY))}
        assert in_ml["EU Only Analyst"].eligibility["verdict"] == "eligible"
        assert "EU Only Analyst" not in titles(pipeline.store, "quant")      # a Georgian passport rules it out

    def test_a_dropped_item_keeps_the_reason(self, pipeline):
        pipeline.process_feeds()
        reasons = dict(pipeline.store._query(
            "SELECT items.title, fi.reasons FROM feed_items fi JOIN items ON items.id = fi.item_id"
            " WHERE fi.feed = 'quant' AND fi.verdict = 'dropped'"))
        assert "no interest matched" in reasons["ML Researcher"] and "cs.ml" in reasons["ML Researcher"]
        assert "eligibility" in reasons["EU Only Analyst"]

    def test_the_match_gate_is_explained_in_the_score(self, pipeline):
        pipeline.process_feeds()
        item = next(i for i in pipeline.store.feed_view("quant", FeedQuery(limit=50, today=TODAY)) if i.title == "Quant Trader")
        assert item.why["match"] == "topic finance.quant" and item.why["rules"]["topic"] > 0

    def test_the_corpus_stays_free_of_personal_state(self, pipeline):
        pipeline.process_feeds()
        columns = {c[1] for c in pipeline.store._query("PRAGMA table_info(items)")}
        assert not columns & {"score", "why", "explore", "status", "serves", "position", "slot"}


class TestFeedsDoNotLeak:
    def test_a_label_in_one_feed_leaves_the_others_alone(self, pipeline):
        store = pipeline.store
        pipeline.process_feeds()
        victim = next(i for i in store.feed_view("quant", FeedQuery(limit=50, today=TODAY)) if i.title == "Quant ML Hybrid")
        store.add_label(victim.id, "dismissed", utcnow(), feed="quant")
        pipeline.process_feeds(rebuild=True)                      # a rebuild must restore, per feed, what was decided
        status = {f: {i.title: i.status for i in store.feed_view(f, FeedQuery(limit=50, today=TODAY, status=None))} for f in ("quant", "ml")}
        assert status["quant"].get("Quant ML Hybrid", "dismissed") == "dismissed"
        assert status["ml"]["Quant ML Hybrid"] == "new"

    def test_an_up_vote_changes_only_its_own_feeds_scores(self, pipeline):
        store = pipeline.store
        pipeline.process_feeds()
        score = lambda feed: {i.title: i.score for i in store.feed_view(feed, FeedQuery(limit=50, today=TODAY))}
        ml_before, quant_before = score("ml"), score("quant")
        liked = next(i for i in store.feed_view("quant", FeedQuery(limit=50, today=TODAY)) if i.title == "Quant Trader")
        store.add_label(liked.id, "up", utcnow(), feed="quant")
        pipeline.process_feeds()
        assert score("ml") == ml_before
        assert score("quant")["Quant Trader"] != quant_before["Quant Trader"]


class TestJobs:
    def test_nothing_new_changes_nothing(self, pipeline):
        pipeline.process_feeds()
        before = titles(pipeline.store, "ml")
        assert pipeline.process_feeds() and titles(pipeline.store, "ml") == before

    def test_only_what_changed_is_reprocessed(self, pipeline):
        store = pipeline.store
        pipeline.process_feeds()
        cursor = store.get_feed("quant").cursor
        assert cursor == store.max_rev() > 0
        store.save_items([corpus_item("Another Quant Role", ["finance.quant"], "Derivatives.")])
        saved = pipeline.process_feeds(only="quant")
        assert "Another Quant Role" in titles(store, "quant") and store.get_feed("quant").cursor > cursor
        assert saved["quant"] >= 1

    def test_changing_a_feed_rebuilds_it(self, pipeline):
        pipeline.process_feeds()
        assert "ML Researcher" not in titles(pipeline.store, "quant")
        (pipeline.config.feeds_dir / "quant.yaml").write_text(
            "profile: georgian\ninterests: {topics: [finance.quant, cs.ml]}\n")
        pipeline.feed_registry.reset()
        pipeline.process_feeds()
        assert "ML Researcher" in titles(pipeline.store, "quant")

    def test_a_broken_feed_does_not_stop_the_others(self, pipeline):
        (pipeline.config.feeds_dir / "quant.yaml").write_text(
            "profile: georgian\nranking: {no_such_param: 1}\n")
        pipeline.feed_registry.reset()
        saved = pipeline.process_feeds()
        assert "quant" not in saved and "ml" in saved and titles(pipeline.store, "ml")
        runs = {r["job"]: r for r in pipeline.store._query("SELECT job, ok, error FROM runs WHERE job LIKE 'feed:%'")}
        assert runs["feed:quant"]["ok"] == 0 and "no_such_param" in runs["feed:quant"]["error"]
        assert runs["feed:ml"]["ok"] == 1

    def test_an_unknown_feed_is_an_error(self, pipeline):
        with pytest.raises(KeyError, match="no feed named 'nope'"):
            pipeline.process_feeds(only="nope")

    def test_process_runs_the_shared_stages_then_every_feed(self, pipeline, fake_sources):
        for name in pipeline.sources:
            pipeline.collect(name)
        pipeline.process()
        assert {f.name for f in pipeline.store.list_feeds()} == {"quant", "ml", "everything-eu"}
        assert pipeline.store._query("SELECT count(*) FROM feed_items WHERE feed = 'everything-eu'")[0][0] > 4

    def test_training_is_per_feed(self, pipeline):
        reports = pipeline.train()
        assert {"rank@quant", "rank@ml", "rank@everything-eu"} <= set(reports)
        assert set(pipeline.train(only="ml")) == {"rank@ml"}
        with pytest.raises(KeyError):
            pipeline.train(only="nope")
