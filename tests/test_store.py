from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

from opp.testing import TODAY, make_item
from opp.core.store import MIGRATIONS, FeedQuery, Store, fts_query

T0 = datetime(2026, 10, 24, 6, 0, tzinfo=timezone.utc)


def saved(store: Store, *items):
    for item in items:
        item.first_seen = item.first_seen or T0
        item.last_seen = item.last_seen or T0
        item.sightings = item.sightings or [{"source": item.source, "url": item.url, "seen_at": T0}]
    store.save_items(items)
    return items


def test_migrations_are_idempotent(tmp_path):
    path = tmp_path / "x.db"
    Store(path).close()
    s = Store(path)
    assert s._query("PRAGMA user_version")[0][0] == len(MIGRATIONS)
    assert s._query("PRAGMA journal_mode")[0][0] == "wal"


def test_migration_2_clears_derived_data_but_keeps_labels_and_vectors(tmp_path):
    import sqlite3
    from opp.core.store import MIGRATIONS
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)                  # a genuine schema-version-1 database
    db.executescript(MIGRATIONS[0])
    db.execute("PRAGMA user_version = 1")
    db.executescript("""
        INSERT INTO items (id, url, title, source) VALUES ('a', 'https://x', 'T', 's');
        INSERT INTO raw (source, fetched_at, seen_at, hash, payload) VALUES ('s', 'now', 'now', 'h', '{}');
        INSERT INTO labels (item_id, label, at) VALUES ('a', 'up', '2026-01-01T00:00:00Z');
        INSERT INTO vectors (item_id, model, vec) VALUES ('a', 'm', x'00');
    """)
    db.commit(); db.close()
    s = Store(path)
    assert s.count_items() == 0 and s._query("SELECT count(*) FROM raw")[0][0] == 0
    assert [lab.label for lab in s.labels()] == ["up"] and s.vector_ids("m") == {"a"}


def test_migration_3_rekeys_records_and_schedules_a_rebuild(tmp_path):
    import sqlite3
    from opp.core.store import MIGRATIONS
    path = tmp_path / "v2.db"
    db = sqlite3.connect(path)
    for script in MIGRATIONS[:2]:
        db.executescript(script)
    db.execute("PRAGMA user_version = 2")
    db.executescript("""
        INSERT INTO raw (source, feed, schema_version, fetched_at, seen_at, hash, payload, processed)
            VALUES ('s', 'f', 1, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 'h', '{}', 1);
        INSERT INTO items (id, url, title, source) VALUES ('a', 'https://x', 'T', 's');
        INSERT INTO sightings (item_id, source, url, seen_at) VALUES ('a', 's', 'https://x', '2026-01-01T00:00:00Z');
        INSERT INTO source_records VALUES ('s', 'https://x', 'f', '{}', 1, 'now', 'now');
    """)
    db.commit(); db.close()
    s = Store(path)
    assert s.count_items() == 0 and s._query("SELECT count(*) FROM sightings")[0][0] == 0
    assert [r.id for r in s.pending_raw()] == [1]            # the raw log survives and is queued for rebuilding
    assert s.count_source_records("f") == 0 and "key" in [c[1] for c in s._query("PRAGMA table_info(source_records)")]


def test_records_without_a_url_do_not_overwrite_each_other(store):
    a, b = make_item("Programme A", url="", source="recurring"), make_item("Programme B", url="", source="recurring")
    store.add_raw("recurring", a, {"title": "Programme A"}, T0)
    store.add_raw("recurring", b, {"title": "Programme B"}, T0)
    assert store.count_source_records("recurring") == 2
    assert store.source_record("recurring", "title:programme a").record == {"title": "Programme A"}
    assert store.source_record("recurring", "title:programme b").record == {"title": "Programme B"}


def test_sightings_remember_their_record_key(store):
    item = make_item("Programme A", url="", source="recurring")
    saved(store, item)
    assert store.sightings(item.id)[0]["record_key"] == "title:programme a"
    keyed = make_item("Keyed", url="https://example.com/k")
    saved(store, keyed)
    assert store.sightings(keyed.id)[0]["record_key"] == "https://example.com/k"


def test_raw_identical_record_is_stored_once(store):
    item, record = make_item(), {"native": "record", "n": 1}
    assert store.add_raw("greenhouse", item, record, T0) is True
    assert store.add_raw("greenhouse", item, record, T0 + timedelta(hours=6)) is False
    assert len(store.pending_raw()) == 1
    assert store.add_raw("greenhouse", item, {**record, "n": 2}, T0) is True


def test_volatile_fields_do_not_make_a_record_new(store):
    item = make_item()
    assert store.add_raw("cf", item, {"id": 1, "countdown": -100}, T0, volatile=frozenset({"countdown"})) is True
    assert store.add_raw("cf", item, {"id": 1, "countdown": -50}, T0, volatile=frozenset({"countdown"})) is False
    assert store.source_record(item.source, item.url).record["countdown"] == -50     # latest value still kept
    assert store.add_raw("cf", item, {"id": 2, "countdown": -50}, T0, volatile=frozenset({"countdown"})) is True


def test_raw_keeps_the_native_record_and_its_feed(store):
    item = make_item()
    store.add_raw("greenhouse", item, {"id": 7, "extra": [1, 2]}, T0, schema_version=3)
    raw = store.pending_raw()[0]
    assert (raw.feed, raw.source, raw.schema_version) == ("greenhouse", item.source, 3)
    assert raw.payload == {"id": 7, "extra": [1, 2]}


def test_source_records_hold_the_latest_record_per_posting(store):
    item = make_item()
    store.add_raw("greenhouse", item, {"v": 1}, T0)
    store.add_raw("greenhouse", item, {"v": 2}, T0 + timedelta(days=1))
    other = make_item("Other", url="https://example.com/other")
    store.add_raw("greenhouse", other, {"v": "x"}, T0)
    rec = store.source_record(item.source, item.url)
    assert rec.record == {"v": 2} and rec.first_seen == T0 and rec.last_seen == T0 + timedelta(days=1)
    assert store.count_source_records("greenhouse") == 2 and store.count_source_records("lever") == 0
    assert [r.url for r in store.source_records("greenhouse", q="x")] == [other.url]
    assert len(store.source_records("greenhouse", limit=1, offset=1)) == 1


def test_seeing_raw_again_refreshes_last_seen(store):
    item = make_item()
    saved(store, item)
    store.add_raw("g", item, {"a": 1}, T0)
    store.add_raw("g", item, {"a": 1}, T0 + timedelta(days=1))
    assert store.get_item(item.id).last_seen == T0 + timedelta(days=1)


def test_pending_and_processed(store):
    store.add_raw("s", make_item("A"), {"title": "A"}, T0)
    store.add_raw("s", make_item("B"), {"title": "B"}, T0)
    pending = store.pending_raw()
    assert [r.payload["title"] for r in pending] == ["A", "B"]
    store.mark_processed([pending[0].id])
    assert [r.payload["title"] for r in store.pending_raw()] == ["B"]


def test_save_keeps_status_and_earliest_first_seen(store):
    item = make_item()
    saved(store, item)
    store.add_label(item.id, "saved")
    again = make_item(description="new text")
    again.first_seen = T0 + timedelta(days=3)
    again.last_seen = T0 + timedelta(days=3)
    saved(store, again)
    got = store.get_item(item.id)
    assert got.status == "saved"
    assert got.first_seen == T0
    assert got.last_seen == T0 + timedelta(days=3)
    assert got.description == "new text"


def test_rebuild_restores_status_from_labels(store):
    item = make_item()
    saved(store, item)
    store.add_label(item.id, "applied")
    store.add_label(item.id, "up")     # not a status label
    store.reset_items()
    assert store.get_item(item.id) is None
    saved(store, make_item())
    assert store.get_item(item.id).status == "applied"


def test_round_trip_preserves_fields(store):
    item = make_item(days=10, level=["bachelor"], eligibility={"year_min": 2}, tags=["quant"],
                     remote=False, score=0.5, why={"relevance": 0.1}, explore=True)
    item.simhash = 2 ** 63 + 5
    saved(store, item)
    got = store.get_item(item.id)
    for field in ("deadline", "level", "eligibility", "tags", "remote", "score", "why", "explore", "simhash"):
        assert getattr(got, field) == getattr(item, field), field


def test_unknown_label_rejected(store):
    with pytest.raises(ValueError):
        store.add_label("x", "love")


def test_sightings_and_counts(store):
    item = make_item()
    item.sightings = [{"source": "greenhouse:test", "url": item.url, "seen_at": T0},
                      {"source": "remotive", "url": "https://remotive.com/x", "seen_at": T0}]
    saved(store, item)
    assert store.sources_for([item.id]) == {item.id: ["greenhouse:test", "remotive"]}
    assert store.item_counts_by_source() == {"greenhouse": 1, "remotive": 1}
    assert len(store.sightings(item.id)) == 2


class TestFeed:
    @pytest.fixture
    def items(self, store):
        return saved(
            store,
            make_item("Quant Trader Intern", kind="internship", score=0.9, days=5),
            make_item("Market making competition", kind="competition", score=0.7, days=40, tags=["eligible"]),
            make_item("Scholarship for masters", kind="scholarship", score=0.5),
            make_item("Expired thing", kind="event", score=0.95, days=-1),
        )

    def titles(self, store, **kw):
        return [i.title for i in store.feed(FeedQuery(**kw))]

    def test_default_is_score_order_without_expired(self, store, items):
        assert self.titles(store) == ["Quant Trader Intern", "Market making competition", "Scholarship for masters"]

    def test_filters(self, store, items):
        assert self.titles(store, kinds=["competition", "scholarship"]) == [
            "Market making competition", "Scholarship for masters"]
        assert self.titles(store, min_score=0.6) == ["Quant Trader Intern", "Market making competition"]
        assert self.titles(store, due_within=30) == ["Quant Trader Intern"]
        assert self.titles(store, q="market making") == ["Market making competition"]
        assert self.titles(store, limit=1) == ["Quant Trader Intern"]
        assert self.titles(store, tags=["eligible", "for_you"]) == ["Market making competition"]
        assert self.titles(store, not_tags=["eligible"]) == ["Quant Trader Intern", "Scholarship for masters"]
        assert self.titles(store, since=T0) == []
        assert len(self.titles(store, since=T0 - timedelta(seconds=1))) == 3

    def test_sort_by_deadline_puts_unknown_last(self, store, items):
        assert self.titles(store, sort="deadline") == [
            "Quant Trader Intern", "Market making competition", "Scholarship for masters"]

    def test_status_filter_includes_expired_and_dismissed_hidden(self, store, items):
        store.add_label(items[0].id, "dismissed")
        assert "Quant Trader Intern" not in self.titles(store)
        assert self.titles(store, status="dismissed") == ["Quant Trader Intern"]
        assert "Expired thing" in self.titles(store, status="new")

    def test_fts_query_is_safe(self, store, items):
        assert fts_query('market "OR" (making*') == '"market" "OR" "making"'
        assert self.titles(store, q='"; DROP TABLE items; --') == []


def test_vectors_round_trip(store):
    v = np.arange(4, dtype=np.float32)
    store.put_vectors("m", {"a": v})
    assert np.array_equal(store.get_vectors(["a", "b"], "m")["a"], v)
    assert store.vector_ids("m") == {"a"} and store.vector_ids("other") == set()


def test_runs_and_meta(store):
    run = store.start_run("process")
    store.finish_run(run, ok=True, count=3, new=2)
    failed = store.start_run("process")
    store.finish_run(failed, ok=False, error="boom")
    runs = store.runs("process")
    assert [r["ok"] for r in runs] == [0, 1]
    assert store.last_success("process") is not None
    store.set_meta("k", {"a": 1})
    assert store.get_meta("k") == {"a": 1} and store.get_meta("missing", 5) == 5


def test_backup_keeps_the_newest(store, tmp_path):
    for day in range(4):
        store.backup(tmp_path / "b", keep=2, today=date(2026, 1, 1) + timedelta(days=day))
    names = sorted(p.name for p in (tmp_path / "b").iterdir())
    assert names == ["opp-2026-01-03.db", "opp-2026-01-04.db"]
    assert Store(tmp_path / "b" / names[-1]).count_items() == 0


def test_today_is_injectable(store):
    saved(store, make_item(days=1))
    assert store.feed(FeedQuery(today=TODAY + timedelta(days=5))) == []
