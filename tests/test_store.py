from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

from scout.testing import TODAY, make_item
from scout.core.sourcedb import SourceDB
from scout.core.store import SCHEMA_VERSION, FeedItemRow, FeedQuery, Store, fts_query

T0 = datetime(2026, 10, 24, 6, 0, tzinfo=timezone.utc)


def saved(store: Store, *items):
    for item in items:
        item.first_seen = item.first_seen or T0
        item.last_seen = item.last_seen or T0
        item.sightings = item.sightings or [{"source": item.source, "url": item.url, "seen_at": T0}]
    store.save_items(items)
    return items


def test_opening_twice_changes_nothing(tmp_path):
    path = tmp_path / "x.db"
    Store(path).close()
    s = Store(path)
    assert s._query("PRAGMA user_version")[0][0] == SCHEMA_VERSION and not s.rebuilt
    assert s._query("PRAGMA journal_mode")[0][0] == "wal"


def test_a_database_from_before_the_baseline_is_rebuilt_keeping_what_cannot_be_derived(tmp_path):
    import sqlite3
    path = tmp_path / "data" / "scout.db"
    path.parent.mkdir()
    db = sqlite3.connect(path)                  # an old schema: per-person columns on items, labels without feeds
    db.executescript("""
        CREATE TABLE items (id TEXT PRIMARY KEY, url TEXT, title TEXT, source TEXT, score REAL);
        INSERT INTO items VALUES ('a', 'https://x', 'T', 's', 0.5);
        CREATE TABLE labels (id INTEGER PRIMARY KEY, item_id TEXT, label TEXT, at TEXT);
        INSERT INTO labels (item_id, label, at) VALUES ('a', 'applied', '2026-01-01T00:00:00Z');
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO meta VALUES ('admin_token_hash', '"h"'), ('rev', '7');
        CREATE TABLE feeds (name TEXT PRIMARY KEY, token_hash TEXT, created TEXT);
        INSERT INTO feeds VALUES ('me', 'th', '2026-01-01T00:00:00Z');
        PRAGMA user_version = 5;
    """)
    db.commit(); db.close()
    source = SourceDB(path.parent / "sources" / "s.db", "s")
    source.add("s", "k", "https://x", {"title": "T"}, T0, 1, frozenset())
    source.mark_processed([e.id for e in source.pending(10)])
    source.close()
    s = Store(path)
    assert s.rebuilt and s._query("PRAGMA user_version")[0][0] == SCHEMA_VERSION
    assert s.count_items() == 0 and "score" not in [c[1] for c in s._query("PRAGMA table_info(items)")]
    assert [(lab.item_id, lab.label, lab.feed) for lab in s.labels()] == [("a", "applied", "")]
    assert s.get_meta("admin_token_hash") == "h" and s.get_meta("rev") is None
    assert s.feed_for_token_hash("th") == "me"
    assert len(s.source_db("s").pending(10)) == 1               # what the source fetched comes back on the next process


def test_sightings_remember_their_record_key(store):
    item = make_item("Programme A", url="", source="recurring")
    saved(store, item)
    assert store.sightings(item.id)[0]["record_key"] == "title:programme a"
    keyed = make_item("Keyed", url="https://example.com/k")
    saved(store, keyed)
    assert store.sightings(keyed.id)[0]["record_key"] == "https://example.com/k"


def test_save_keeps_status_and_earliest_first_seen(store):
    item = make_item()
    saved(store, item)
    store.add_label(item.id, "saved")
    again = make_item(description="new text")
    again.first_seen = T0 + timedelta(days=3)
    again.last_seen = T0 + timedelta(days=3)
    saved(store, again)
    got = store.get_item(item.id)
    assert got.status == "new"                      # status is per feed, never on the corpus item
    assert got.first_seen == T0
    assert got.last_seen == T0 + timedelta(days=3)
    assert got.description == "new text"


def test_round_trip_preserves_fields(store):
    item = make_item(days=10, level=["bachelor"], eligibility={"year_min": 2}, tags=["quant"],
                     remote=False)
    item.simhash = 2 ** 63 + 5
    saved(store, item)
    got = store.get_item(item.id)
    for field in ("deadline", "level", "eligibility", "tags", "remote", "simhash"):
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


class TestFeedView:
    @pytest.fixture
    def items(self, store):
        items = saved(
            store,
            make_item("Quant Trader Intern", kind="internship", score=0.9, days=5),
            make_item("Market making competition", kind="competition", score=0.7, days=40, tags=["eligible"]),
            make_item("Scholarship for masters", kind="scholarship", score=0.5),
            make_item("Expired thing", kind="event", score=0.95, days=-1),
        )
        store.upsert_feed("f", "F", {}, "h")
        store.save_feed_items("f", [FeedItemRow(i.id, score=i.score) for i in items])
        return items

    def titles(self, store, **kw):
        return [i.title for i in store.feed_view("f", FeedQuery(**kw))]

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
        store.add_label(items[0].id, "dismissed", feed="f")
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


def test_backup_copies_every_database_and_keeps_the_newest(store, tmp_path):
    store.source_db("greenhouse").add("greenhouse:x", "https://x", "https://x", {"title": "T"}, T0)
    for day in range(4):
        store.backup(tmp_path / "b", keep=2, today=date(2026, 1, 1) + timedelta(days=day))
    assert sorted(p.name for p in (tmp_path / "b").iterdir()) == ["2026-01-03", "2026-01-04"]
    copy = tmp_path / "b" / "2026-01-04"
    assert Store(copy / "scout.db").count_items() == 0
    assert SourceDB(copy / "sources" / "greenhouse.db", "greenhouse").count() == 1


def test_today_is_injectable(store):
    saved(store, make_item(days=1))
    assert store.corpus(FeedQuery(today=TODAY + timedelta(days=5))) == []
