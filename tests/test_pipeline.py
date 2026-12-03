from pathlib import Path

import pytest

from scout.testing import PIPELINE_YAML, make_http, write_project
from scout.core import registry
from scout.core.pipeline import Config, ConfigError, Pipeline, PluginSpec, instantiate
from scout.core.plugin import Stage
from scout.core.store import FeedQuery, Store


@pytest.fixture
def pipeline(tmp_path, fake_sources, store):
    config = Config.load(write_project(tmp_path), data_dir=tmp_path / "data")
    return Pipeline(config, store, http=make_http(fake_sources), device="cpu")


def load(tmp_path, yaml_text):
    return Config.load(write_project(tmp_path, yaml_text), data_dir=tmp_path / "data")


class TestConfig:
    def test_paths_resolve_against_the_config_parent(self, tmp_path):
        config = load(tmp_path, PIPELINE_YAML)
        assert config.base == tmp_path
        assert config.resolve("config/recurring.yaml") == tmp_path / "config" / "recurring.yaml"
        assert [s.name for s in config.sources] == ["recurring", "greenhouse", "remotive"]
        assert config.sources[2].every == "auto" and config.sources[2].params["items"] == "jobs"

    def test_shipped_config_is_valid(self, tmp_path):
        repo = Path(__file__).resolve().parents[1]
        config = Config.load(repo / "config" / "pipeline.yaml", data_dir=tmp_path)
        pipeline = Pipeline(config, Store(":memory:"), device="cpu")
        assert "greenhouse" in pipeline.sources and [s.name for s, _ in pipeline.stages][:2] == ["normalize", "embed"]
        assert "topics" in [spec.name for spec, _ in pipeline.stages]
        assert set(pipeline.formats) == {"atom", "ics"}

    @pytest.mark.parametrize("yaml_text, message", [
        ("colour: red\n", "unknown top-level keys: colour"),
        ("device: tpu\n", "device must be"),
        ("sources:\n  - use: nonexistent\n", "unknown source 'nonexistent'"),
        ("sources:\n  - use: greenhouse\n", "boards"),
        ("sources:\n  - use: greenhouse\n    boards: [a]\n    colour: red\n", "unknown params: colour"),
        ("sources:\n  - use: codeforces\n  - use: codeforces\n", "duplicate source name"),
        ("stages:\n  - {name: x}\n", "needs a 'use' key"),
        ("sources: [\n", "invalid YAML"),
    ])
    def test_errors(self, tmp_path, yaml_text, message):
        with pytest.raises(ConfigError, match=message):
            Pipeline(load(tmp_path, yaml_text), Store(":memory:"), device="cpu")

    def test_retired_single_person_keys_are_ignored(self, tmp_path):
        config = load(tmp_path, "profile: config/profile.md\ndefault_feed: x\n" + PIPELINE_YAML)
        assert not hasattr(config, "profile") and not hasattr(config, "default_feed")

    def test_missing_file(self, tmp_path):
        with pytest.raises(ConfigError, match="not found"):
            Config.load(tmp_path / "nope.yaml")


class TestJobs:
    def test_collect_appends_raw_and_records_run(self, pipeline, store):
        result = pipeline.collect("greenhouse")
        assert len(result.items) == 2 and result.new == 2
        assert pipeline.collect("greenhouse").new == 0          # unchanged payloads
        runs = store.runs("source:greenhouse")
        assert [(r["ok"], r["count"], r["new"]) for r in runs] == [(1, 2, 0), (1, 2, 2)]

    def test_collecting_again_is_not_new_when_only_volatile_fields_change(self, pipeline, store, fake_sources):
        import json
        from scout.testing import SOURCES
        body = json.loads((SOURCES / "codeforces" / "fixtures" / "contest_list.json").read_text())
        fake_sources.routes["codeforces.com/api/contest.list"] = body
        spec = PluginSpec("source", "codeforces", "codeforces", {})
        pipeline.sources["codeforces"] = (spec, instantiate(spec))
        first = pipeline.collect("codeforces").new
        for c in body["result"]:
            c["relativeTimeSeconds"] += 3600          # an hour later: only the countdown moved
        assert first > 0 and pipeline.collect("codeforces").new == 0

    def test_dry_run_previews_without_storing(self, pipeline, store):
        result = pipeline.collect("greenhouse", dry_run=True)
        assert store.source_dbs() == {} and store.runs("source:greenhouse") == []
        intern = next(i for i in result.items if "Intern" in i.title)
        assert intern.kind == "internship"                   # classify ran (pure stage)...
        assert intern.description.startswith("Join our trading desk")   # ...after normalize
        assert intern.score is None                          # rank did not

    def test_unknown_source(self, pipeline):
        with pytest.raises(KeyError, match="no source named"):
            pipeline.collect("nope")

    def test_failing_source_records_error(self, pipeline, store, fake_sources):
        fake_sources.routes.clear()
        with pytest.raises(RuntimeError):
            pipeline.collect("greenhouse")
        run = store.runs("source:greenhouse")[0]
        assert run["ok"] == 0 and "every target failed" in run["error"]

    def test_process_end_to_end(self, pipeline, store):
        for name in pipeline.sources:
            pipeline.collect(name)
        saved = pipeline.process()
        assert saved > 0 and all(not db.pending() for db in store.source_dbs().values())
        feed = store.feed_view("me", FeedQuery(limit=100))
        titles = {i.title for i in feed}
        assert "Quantitative Trader Intern 2027" in titles
        assert "Senior Software Engineer" not in titles      # eligibility: seniority and location
        assert any(i.source == "recurring" for i in feed)
        assert all(i.score is not None and i.why for i in feed)
        intern = next(i for i in feed if i.title == "Quantitative Trader Intern 2027")
        assert intern.kind == "internship" and intern.country == "NL"
        assert intern.deadline is not None                   # extracted from "Applications close ..."
        assert store.runs("process")[0]["ok"] == 1

    def test_rebuild_from_raw_log_keeps_labels(self, pipeline, store):
        pipeline.collect("greenhouse")
        pipeline.process()
        intern = next(i for i in store.feed_view("me", FeedQuery()) if "Intern" in i.title)
        store.add_label(intern.id, "applied", feed="me")
        before = store.count_items()
        pipeline.process(rebuild=True)
        assert store.count_items() == before
        assert store.get_feed_item("me", intern.id).status == "applied"

    def test_failing_stage_is_skipped(self, pipeline, store, monkeypatch):
        cls = registry.get("stage", "classify")
        monkeypatch.setattr(cls, "run", lambda self, items, ctx: 1 / 0)
        pipeline.collect("greenhouse")
        assert pipeline.process() > 0
        assert store.runs("process")[0]["ok"] == 1

    def test_train_reports_each_learning_stage(self, pipeline):
        reports = pipeline.train()
        assert set(reports) == {"classify", "rank@me"}
        assert reports["rank@me"]["live"] == "rules"

    def test_backup(self, pipeline, tmp_path):
        path = pipeline.backup()
        assert path.exists() and path.parent == tmp_path / "data" / "backups"

    def test_check_reports_each_board(self, pipeline, fake_sources):
        del fake_sources.routes["remotive.com/api/remote-jobs"]
        results = {r.target: r.ok for r in pipeline.check()}
        assert results == {"recurring": True, "greenhouse: janestreet": True,
                           "remotive: https://remotive.com/api/remote-jobs": False}


def test_stage_learns_flag():
    assert registry.get("stage", "rank").learns()
    assert not registry.get("stage", "normalize").learns()
    assert not Stage.learns()


class TestEachSourceHasItsOwnDatabase:
    def test_collect_writes_the_sources_own_file(self, pipeline, store):
        pipeline.collect("greenhouse")
        assert sorted(p.name for p in store.sources_dir.iterdir() if p.suffix == ".db") == ["greenhouse.db"]
        db = store.source_db("greenhouse")
        assert db.count() == 2 and db._query("SELECT board FROM records")[0][0] == "janestreet"   # its own columns

    def test_a_shared_raw_log_from_before_is_split_by_source(self, tmp_path, fake_sources):
        import sqlite3
        from scout.core.store import MIGRATIONS
        path = tmp_path / "data" / "scout.db"
        path.parent.mkdir(parents=True)
        db = sqlite3.connect(path)                                 # a database from before per-source files
        for script in MIGRATIONS:
            db.executescript(script)
        db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")
        db.execute("INSERT INTO raw (source, feed, schema_version, fetched_at, seen_at, hash, payload, processed)"
                   " VALUES ('recurring', 'recurring', 1, '2026-01-01T00:00:00Z', '2026-01-02T00:00:00Z', 'h1', ?, 0)",
                   ('{"title": "Old programme", "kind": "scholarship"}',))
        db.commit(); db.close()
        store = Store(path)
        pipeline = Pipeline(Config.load(write_project(tmp_path), data_dir=tmp_path / "data"), store,
                            http=make_http(fake_sources), device="cpu")
        assert store.legacy_raw() == [] and store.source_db("recurring").count() == 1
        assert pipeline.process() == 1 and store.count_items() == 1

    def test_an_unplugged_source_leaves_the_rest_working(self, tmp_path, fake_sources, store):
        config = Config.load(write_project(tmp_path), data_dir=tmp_path / "data")
        Pipeline(config, store, http=make_http(fake_sources), device="cpu").collect("greenhouse")
        config.sources = [s for s in config.sources if s.name != "greenhouse"]       # its entry removed from the config
        pipeline = Pipeline(config, store, http=make_http(fake_sources), device="cpu")
        pipeline.collect("recurring")
        assert pipeline.process() > 0
        assert {i.source.split(":")[0] for i in store.all_items()} == {"recurring"}


class TestTheRenameFromOpp:
    def test_old_environment_names_still_work(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv("OPP_CONTACT", "old@example.org")
        monkeypatch.delenv("SCOUT_CONTACT", raising=False)
        assert load(tmp_path, PIPELINE_YAML.replace("contact: test@example.com\n", "")).contact == "old@example.org"
        assert "OPP_CONTACT is the old name" in caplog.text
        monkeypatch.setenv("SCOUT_CONTACT", "new@example.org")
        assert load(tmp_path, PIPELINE_YAML.replace("contact: test@example.com\n", "")).contact == "new@example.org"

    def test_an_opp_database_is_taken_over_as_scout_db(self, tmp_path):
        old = Store(tmp_path / "opp.db")
        old.set_meta("k", 1)
        old.close()
        assert Store(tmp_path / "scout.db").get_meta("k") == 1 and not (tmp_path / "opp.db").exists()
