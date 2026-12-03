"""Each source's own database: the raw log of what it fetched, and its latest records in the source's own shape."""

import sqlite3
from datetime import datetime, timedelta, timezone

from pydantic import Field

from scout.core.plugin import Record
from scout.core.sourcedb import SourceDB, columns
from scout.testing import make_item

T0 = datetime(2026, 6, 1, tzinfo=timezone.utc)


class Job(Record):
    title: str = Field(description="Title")
    id: int | None = Field(None, description="Id")
    remote: bool = Field(False, description="Remote")
    tags: list[str] = Field([], description="Tags (kept only in _record)")


def add(db, title="A", url=None, record=None, at=T0, **kw):
    url = f"https://example.com/{title.lower()}" if url is None else url
    key = url or f"title:{title.lower()}"
    return db.add("greenhouse:x", key, url, record if record is not None else {"title": title}, at, **kw)


def test_an_identical_record_is_stored_once():
    db = SourceDB(":memory:", "greenhouse")
    assert add(db, record={"title": "A", "n": 1}) is True
    assert add(db, record={"title": "A", "n": 1}, at=T0 + timedelta(hours=6)) is False
    assert len(db.pending()) == 1
    assert add(db, record={"title": "A", "n": 2}) is True


def test_volatile_fields_do_not_make_a_record_new():
    db = SourceDB(":memory:", "codeforces")
    volatile = frozenset({"countdown"})
    assert add(db, record={"id": 1, "countdown": -100}, volatile=volatile) is True
    assert add(db, record={"id": 1, "countdown": -50}, volatile=volatile) is False
    assert db.latest("greenhouse:x", "https://example.com/a").record["countdown"] == -50     # the latest value is kept
    assert add(db, record={"id": 2, "countdown": -50}, volatile=volatile) is True


def test_records_holds_the_latest_record_of_each_posting():
    db = SourceDB(":memory:", "greenhouse")
    add(db, record={"v": 1})
    add(db, record={"v": 2}, at=T0 + timedelta(days=1))
    add(db, "Other", record={"v": "x"})
    rec = db.latest("greenhouse:x", "https://example.com/a")
    assert rec.record == {"v": 2} and rec.first_seen == T0 and rec.last_seen == T0 + timedelta(days=1)
    assert rec.instance == "greenhouse" and db.count() == 2
    assert [r.url for r in db.list(q="x")] == ["https://example.com/other"]
    assert len(db.list(limit=1, offset=1)) == 1


def test_records_without_a_url_do_not_overwrite_each_other():
    db = SourceDB(":memory:", "recurring")
    add(db, "Programme A", url="")
    add(db, "Programme B", url="")
    assert db.count() == 2 and db.latest("greenhouse:x", "title:programme a").record == {"title": "Programme A"}


def test_pending_and_processed_keep_the_native_record():
    db = SourceDB(":memory:", "greenhouse")
    add(db, "A", record={"title": "A", "extra": [1, 2]}, schema_version=3)
    add(db, "B")
    pending = db.pending()
    assert [e.payload["title"] for e in pending] == ["A", "B"]
    assert pending[0].payload == {"title": "A", "extra": [1, 2]} and pending[0].schema_version == 3
    db.mark_processed([pending[0].id])
    assert [e.payload["title"] for e in db.pending()] == ["B"]
    db.reset()
    assert len(db.pending()) == 2


def test_records_has_a_column_per_scalar_field_of_the_schema(tmp_path):
    assert columns(Job) == {"title": "TEXT", "id": "INTEGER", "remote": "INTEGER"}
    db = SourceDB(tmp_path / "jobs.db", "jobs", Job)
    add(db, record={"title": "Quant", "id": 7, "remote": True, "tags": ["a"]})
    db.close()
    plain = sqlite3.connect(tmp_path / "jobs.db")                   # any SQLite tool can read it
    assert plain.execute("SELECT title, id, remote, _url FROM records").fetchall() == [("Quant", 7, 1, "https://example.com/a")]


def test_a_changed_schema_rebuilds_records_from_the_log(tmp_path):
    db = SourceDB(tmp_path / "jobs.db", "jobs", Job)
    add(db, record={"title": "Quant", "id": 7, "salary": 100})
    add(db, record={"title": "Quant", "id": 7, "salary": 120}, at=T0 + timedelta(days=1))

    class Richer(Job):
        salary: int | None = Field(None, description="Salary")

    db.use_schema(Richer)
    assert db._query("SELECT title, salary FROM records")[0][:] == ("Quant", 120)          # the latest version
    reopened = SourceDB(tmp_path / "jobs.db", "jobs")                                        # without the code: as it is
    assert "salary" in reopened._query("SELECT * FROM records")[0].keys()


def test_the_store_finds_records_across_sources_and_never_creates_files_to_read(store):
    store.source_db("lever").add("lever:acme", "https://x", "https://x", {"text": "Role"}, T0)
    assert store.find_record("lever:acme", "https://x").instance == "lever"
    assert store.find_record("nobody", "https://x") is None
    assert store.count_source_records("greenhouse") == 0 and store.source_records("greenhouse") == []
    assert not (store.sources_dir / "greenhouse.db").exists() and (store.sources_dir / "lever.db").exists()


def test_seeing_a_record_again_keeps_its_item_live(store):
    item = make_item()
    item.first_seen = item.last_seen = T0
    item.sightings = [{"source": item.source, "url": item.url, "seen_at": T0}]
    store.save_items([item])
    store.touch(item, T0 + timedelta(days=1))
    assert store.get_item(item.id).last_seen == T0 + timedelta(days=1)
