"""SQLite storage: the raw log, items, sightings, labels, vectors, runs, FTS5 search."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator

import numpy as np

from opp.core.item import Item, make_id, parse_date, parse_datetime, record_key, to_iso, utcnow

MIGRATIONS: list[str] = [
    # 1: initial schema
    """
    CREATE TABLE raw (
        id INTEGER PRIMARY KEY,
        source TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        seen_at TEXT NOT NULL,
        hash TEXT NOT NULL UNIQUE,
        payload TEXT NOT NULL,
        processed INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX raw_pending ON raw(processed, id);

    CREATE TABLE items (
        id TEXT PRIMARY KEY,
        url TEXT NOT NULL, title TEXT NOT NULL, source TEXT NOT NULL,
        org TEXT, kind TEXT, description TEXT NOT NULL DEFAULT '',
        location TEXT, country TEXT, remote INTEGER,
        deadline TEXT, starts TEXT,
        level TEXT NOT NULL DEFAULT '[]', eligibility TEXT NOT NULL DEFAULT '{}',
        tags TEXT NOT NULL DEFAULT '[]', simhash TEXT,
        score REAL, why TEXT NOT NULL DEFAULT '{}', explore INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'new',
        first_seen TEXT, last_seen TEXT
    );
    CREATE INDEX items_score ON items(score);
    CREATE INDEX items_deadline ON items(deadline);
    CREATE INDEX items_first_seen ON items(first_seen);

    CREATE TABLE sightings (
        item_id TEXT NOT NULL, source TEXT NOT NULL, url TEXT NOT NULL, seen_at TEXT NOT NULL,
        PRIMARY KEY (item_id, source, url)
    );
    CREATE TABLE labels (
        id INTEGER PRIMARY KEY, item_id TEXT NOT NULL, label TEXT NOT NULL, at TEXT NOT NULL
    );
    CREATE INDEX labels_item ON labels(item_id, id);
    CREATE TABLE vectors (
        item_id TEXT NOT NULL, model TEXT NOT NULL, vec BLOB NOT NULL,
        PRIMARY KEY (item_id, model)
    );
    CREATE TABLE runs (
        id INTEGER PRIMARY KEY, job TEXT NOT NULL, started TEXT NOT NULL, finished TEXT,
        ok INTEGER, count INTEGER, new INTEGER, error TEXT
    );
    CREATE INDEX runs_job ON runs(job, id);
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE VIRTUAL TABLE items_fts USING fts5(id UNINDEXED, title, org, description);
    """,
    # 2: the raw log holds each source's NATIVE record; the latest one per posting is queryable.
    # Everything derived from the old (already mapped) raw rows is cleared: re-collect to refill.
    # Labels and vectors are kept (item IDs are unchanged).
    """
    DELETE FROM raw;
    DELETE FROM items;
    DELETE FROM items_fts;
    DELETE FROM sightings;
    ALTER TABLE raw ADD COLUMN feed TEXT NOT NULL DEFAULT '';
    ALTER TABLE raw ADD COLUMN schema_version INTEGER NOT NULL DEFAULT 1;
    CREATE TABLE source_records (
        item_source TEXT NOT NULL, url TEXT NOT NULL, feed TEXT NOT NULL,
        record TEXT NOT NULL, schema_version INTEGER NOT NULL DEFAULT 1,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
        PRIMARY KEY (item_source, url)
    );
    CREATE INDEX source_records_feed ON source_records(feed, last_seen);
    """,
    # 3: native records are keyed by `key` (URL, or the title for URL-less entries) instead of the URL
    # alone, which made hand-written entries without a URL overwrite each other. Sightings carry the
    # key of their record. Items are rebuilt from the raw log; records are refilled by the next collect.
    """
    DELETE FROM items;
    DELETE FROM items_fts;
    DELETE FROM sightings;
    UPDATE raw SET processed = 0;
    DROP TABLE source_records;
    CREATE TABLE source_records (
        item_source TEXT NOT NULL, key TEXT NOT NULL, url TEXT NOT NULL, feed TEXT NOT NULL,
        record TEXT NOT NULL, schema_version INTEGER NOT NULL DEFAULT 1,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
        PRIMARY KEY (item_source, key)
    );
    CREATE INDEX source_records_feed ON source_records(feed, last_seen);
    ALTER TABLE sightings ADD COLUMN record_key TEXT NOT NULL DEFAULT '';
    """,
    # 4: feeds. The shared corpus (items) gains topics and a revision counter; everything personal
    # (verdict, score, status, labels) gets a home per feed. Additive: the old per-person columns
    # stay until the pipeline and API have switched over, and labels written so far have feed ''.
    """
    ALTER TABLE items ADD COLUMN topics TEXT NOT NULL DEFAULT '[]';
    ALTER TABLE items ADD COLUMN rev INTEGER NOT NULL DEFAULT 0;
    UPDATE items SET rev = rowid;
    CREATE INDEX items_rev ON items(rev);
    ALTER TABLE labels ADD COLUMN feed TEXT NOT NULL DEFAULT '';
    CREATE INDEX labels_feed ON labels(feed, item_id, id);
    CREATE TABLE feeds (
        name TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '',
        definition TEXT NOT NULL DEFAULT '{}', definition_hash TEXT NOT NULL DEFAULT '',
        token_hash TEXT, cursor INTEGER NOT NULL DEFAULT 0, processed_hash TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL, updated TEXT NOT NULL
    );
    CREATE UNIQUE INDEX feeds_token ON feeds(token_hash) WHERE token_hash IS NOT NULL;
    CREATE TABLE feed_items (
        feed TEXT NOT NULL, item_id TEXT NOT NULL,
        verdict TEXT, reasons TEXT NOT NULL DEFAULT '[]', tags TEXT NOT NULL DEFAULT '[]',
        score REAL, why TEXT NOT NULL DEFAULT '{}', explore INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'new', first_matched TEXT NOT NULL, updated TEXT NOT NULL,
        PRIMARY KEY (feed, item_id)
    );
    CREATE INDEX feed_items_score ON feed_items(feed, score);
    CREATE INDEX feed_items_item ON feed_items(item_id);
    """,
    # 5: feeds and profiles made in the web page. Files in config/feeds stay the versionable source; these are the
    # ones edited in the page. Additive.
    """
    CREATE TABLE feed_defs (
        kind TEXT NOT NULL CHECK (kind IN ('feed', 'profile')), name TEXT NOT NULL,
        body TEXT NOT NULL, updated TEXT NOT NULL,
        PRIMARY KEY (kind, name)
    );
    """,
]

STATUS_LABELS = frozenset({"new", "saved", "applied", "dismissed"})      # "new" puts an item back as if untouched (undo)
LABELS = frozenset({"up", "down"}) | STATUS_LABELS

_ITEM_COLUMNS = ("id", "url", "title", "source", "org", "kind", "description", "location",
                 "country", "remote", "deadline", "starts", "level", "eligibility", "tags", "topics",
                 "simhash", "score", "why", "explore", "status", "first_seen", "last_seen")
_JSON_COLUMNS = ("level", "eligibility", "tags", "topics", "why")
DROPPED = "dropped"                 # feed_items.verdict of an item a feed's stages rejected (kept so it can be explained)


@dataclass
class RawRecord:
    id: int
    source: str                 # the Item.source string the record maps to
    fetched_at: datetime
    payload: dict[str, Any]     # the source's native record (schema_version 0: an already mapped Item)
    feed: str = ""              # name of the configured source that produced it
    schema_version: int = 1


@dataclass
class SourceRecord:
    item_source: str
    key: str
    url: str
    feed: str
    record: dict[str, Any]
    schema_version: int
    first_seen: datetime
    last_seen: datetime


@dataclass
class FeedQuery:
    kinds: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)   # any of these
    topics: list[str] = field(default_factory=list)  # any of these topics or anything below them
    not_tags: list[str] = field(default_factory=list)   # none of these
    min_score: float | None = None
    due_within: int | None = None
    since: datetime | None = None
    status: str | None = None
    q: str | None = None
    sort: str = "score"             # score | deadline | newest
    limit: int = 50
    offset: int = 0
    source: str | None = None       # an Item.source ("greenhouse:imc") or its plugin prefix ("greenhouse")
    everything: bool = False        # include dismissed and expired items (no status given)
    explore: bool | None = None     # None: both
    today: date | None = None       # injectable for tests
    feeds: list[str] = field(default_factory=list)      # combined view: only these feeds' decisions
    verdicts: list[str] = field(default_factory=list)   # combined view: items some feed judged one of these


@dataclass
class Label:
    item_id: str
    label: str
    at: datetime
    feed: str = ""


@dataclass
class FeedRecord:
    """A feed as the database knows it: the definition (from its YAML files), its token and how far it has processed."""
    name: str
    title: str
    definition: dict[str, Any]
    definition_hash: str
    token_hash: str | None
    cursor: int                  # the item revision it has processed up to
    processed_hash: str          # the definition hash that processing was done with
    created: datetime
    updated: datetime


@dataclass
class Membership:
    """One feed's standing of an item that feed keeps."""
    feed: str
    verdict: str | None
    reasons: list[str]
    score: float | None
    status: str
    match: str | None            # which of the feed's interests let it in


@dataclass
class Combined:
    """An item kept by at least one feed, once, with every feed that keeps it."""
    item: Item
    score: float | None          # the best of the feeds' scores
    feeds: list[Membership]


@dataclass
class FeedItemRow:
    """What a feed decided about one corpus item. A dropped item keeps a row so it can be explained."""
    item_id: str
    verdict: str | None = None
    reasons: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)     # tags this feed added (verdict, for_you ...), not the source's
    score: float | None = None
    why: dict[str, Any] = field(default_factory=dict)
    explore: bool = False

    @property
    def dropped(self) -> bool:
        return self.verdict == DROPPED


class Store:
    """Thread-safe: one connection guarded by a lock (the API serves from a thread pool)."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._db.execute("PRAGMA busy_timeout = 10000")
        if self.path != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = NORMAL")
        self._migrate()

    # -- plumbing ---------------------------------------------------------

    def _migrate(self) -> None:
        with self._tx():
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
                for statement in _split_sql(script):
                    self._db.execute(statement)
                self._db.execute(f"PRAGMA user_version = {number}")

    class _Tx:
        def __init__(self, store: Store):
            self.store = store

        def __enter__(self) -> sqlite3.Connection:
            self.store._lock.acquire()
            self.store._db.execute("BEGIN IMMEDIATE")
            return self.store._db

        def __exit__(self, exc_type, *_):
            try:
                self.store._db.execute("ROLLBACK" if exc_type else "COMMIT")
            finally:
                self.store._lock.release()

    def _tx(self) -> Store._Tx:
        return Store._Tx(self)

    def _query(self, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, tuple(args)).fetchall()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- raw log ----------------------------------------------------------

    def add_raw(self, feed: str, item: Item, record: dict[str, Any], fetched_at: datetime | None = None,
                schema_version: int = 1, volatile: frozenset[str] = frozenset()) -> bool:
        """Append a source's native `record`, which maps to `item`. Identical records are stored
        once; seeing one again only refreshes `last_seen`. The latest record per posting is also
        kept in `source_records`. Returns True when the record is new."""
        fetched = to_iso(fetched_at or utcnow())
        body = json.dumps(record, sort_keys=True, ensure_ascii=False, default=str)
        stable = json.dumps({k: v for k, v in record.items() if k not in volatile}, sort_keys=True,
                            ensure_ascii=False, default=str) if volatile else body
        digest = hashlib.sha1(f"{feed}\n{item.source}\n{item.url}\n{stable}".encode()).hexdigest()
        with self._tx() as db:
            db.execute(
                "INSERT INTO source_records (item_source, key, url, feed, record, schema_version, first_seen, last_seen)"
                " VALUES (:s, :k, :u, :f, :r, :v, :at, :at)"
                " ON CONFLICT(item_source, key) DO UPDATE SET record = :r, feed = :f, schema_version = :v,"
                " url = :u, last_seen = :at",
                {"s": item.source, "k": record_key(item.url, item.title), "u": item.url, "f": feed,
                 "r": body, "v": schema_version, "at": fetched})
            if db.execute("SELECT 1 FROM raw WHERE hash = ?", (digest,)).fetchone() is None:
                db.execute("INSERT INTO raw (source, feed, schema_version, fetched_at, seen_at, hash, payload)"
                           " VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (item.source, feed, schema_version, fetched, fetched, digest, body))
                return True
            db.execute("UPDATE raw SET seen_at = ? WHERE hash = ?", (fetched, digest))
            # Dedup may have merged the record into another item, so follow sightings too.
            db.execute(
                "UPDATE items SET last_seen = max(coalesce(last_seen, ''), :at) WHERE id = :id"
                " OR id IN (SELECT item_id FROM sightings WHERE source = :source AND url = :url)",
                {"at": fetched, "id": item.id, "source": item.source, "url": item.url})
            db.execute("UPDATE sightings SET seen_at = max(seen_at, ?) WHERE source = ? AND url = ?",
                       (fetched, item.source, item.url))
            return False

    def pending_raw(self, limit: int | None = None) -> list[RawRecord]:
        sql = ("SELECT id, source, feed, schema_version, fetched_at, payload FROM raw"
               " WHERE processed = 0 ORDER BY id")
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [RawRecord(r["id"], r["source"], parse_datetime(r["fetched_at"]), json.loads(r["payload"]),
                          r["feed"], r["schema_version"]) for r in self._query(sql)]

    # -- native source records --------------------------------------------

    def source_record(self, item_source: str, key: str) -> SourceRecord | None:
        """The latest native record for a sighting: `key` is the sighting's record_key."""
        rows = self._query("SELECT * FROM source_records WHERE item_source = ? AND key = ?", (item_source, key))
        return _row_to_source_record(rows[0]) if rows else None

    def source_records(self, feed: str, limit: int = 50, offset: int = 0, q: str | None = None) -> list[SourceRecord]:
        sql, args = "SELECT * FROM source_records WHERE feed = ?", [feed]
        if q:
            sql += " AND record LIKE ? ESCAPE '\\'"
            args.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        sql += " ORDER BY last_seen DESC, url LIMIT ? OFFSET ?"
        return [_row_to_source_record(r) for r in self._query(sql, [*args, limit, offset])]

    def count_source_records(self, feed: str) -> int:
        return self._query("SELECT count(*) FROM source_records WHERE feed = ?", (feed,))[0][0]

    def mark_processed(self, raw_ids: Iterable[int]) -> None:
        with self._tx() as db:
            db.executemany("UPDATE raw SET processed = 1 WHERE id = ?", [(i,) for i in raw_ids])

    def reset_items(self) -> None:
        """Forget derived state so `items` can be rebuilt from the raw log.
        Labels and vectors are kept: both are keyed by stable item IDs."""
        with self._tx() as db:
            db.execute("DELETE FROM items")
            db.execute("DELETE FROM items_fts")
            db.execute("DELETE FROM sightings")
            db.execute("DELETE FROM feed_items")
            db.execute("UPDATE feeds SET cursor = 0, processed_hash = ''")      # every feed reprocesses
            db.execute("UPDATE raw SET processed = 0")

    # -- items ------------------------------------------------------------

    def save_items(self, items: Iterable[Item]) -> int:
        """Upsert items. An existing row keeps its status and earliest first_seen;
        new rows take their status from labels (so a rebuild restores it)."""
        count = 0
        with self._tx() as db:
            for item in items:
                row = _item_to_row(item)
                existing = db.execute("SELECT status, first_seen, last_seen FROM items WHERE id = ?",
                                      (item.id,)).fetchone()
                if existing:
                    row["status"] = existing["status"]
                    row["first_seen"] = _min_text(existing["first_seen"], row["first_seen"])
                    row["last_seen"] = _max_text(existing["last_seen"], row["last_seen"])
                else:
                    row["status"] = self._status_from_labels(db, item.id) or item.status
                row["rev"] = self._next_rev(db)
                columns = ", ".join((*_ITEM_COLUMNS, "rev"))
                marks = ", ".join(f":{c}" for c in (*_ITEM_COLUMNS, "rev"))
                db.execute(f"INSERT OR REPLACE INTO items ({columns}) VALUES ({marks})", row)
                db.execute("DELETE FROM items_fts WHERE id = ?", (item.id,))
                db.execute("INSERT INTO items_fts (id, title, org, description) VALUES (?, ?, ?, ?)",
                           (item.id, item.title, item.org or "", item.description))
                for s in item.sightings:
                    url = s.get("url") or item.url
                    db.execute(
                        "INSERT INTO sightings (item_id, source, url, seen_at, record_key) VALUES (?, ?, ?, ?, ?)"
                        " ON CONFLICT DO UPDATE SET seen_at = max(seen_at, excluded.seen_at),"
                        " record_key = CASE WHEN excluded.record_key != '' THEN excluded.record_key ELSE record_key END",
                        (item.id, s["source"], url, to_iso(parse_datetime(s.get("seen_at"))) or to_iso(utcnow()),
                         s.get("key") or record_key(url, item.title)),
                    )
                count += 1
        return count

    @staticmethod
    def _next_rev(db: sqlite3.Connection) -> int:
        """The next item revision. Feeds remember the last one they processed, so they can ask for what changed."""
        row = db.execute("SELECT value FROM meta WHERE key = 'rev'").fetchone()
        rev = (json.loads(row["value"]) if row else (db.execute("SELECT coalesce(max(rev), 0) FROM items").fetchone()[0])) + 1
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('rev', ?)", (json.dumps(rev),))
        return rev

    def max_rev(self) -> int:
        row = self._query("SELECT value FROM meta WHERE key = 'rev'")
        return json.loads(row[0][0]) if row else self._query("SELECT coalesce(max(rev), 0) FROM items")[0][0]

    def items_since(self, rev: int, limit: int | None = None) -> list[Item]:
        """Corpus items saved after revision `rev`, oldest change first."""
        sql = "SELECT * FROM items WHERE rev > ? ORDER BY rev" + (f" LIMIT {int(limit)}" if limit else "")
        return [_row_to_item(r) for r in self._query(sql, (rev,))]

    @staticmethod
    def _status_from_labels(db: sqlite3.Connection, item_id: str, feed: str = "") -> str | None:
        marks = ", ".join("?" * len(STATUS_LABELS))
        row = db.execute(
            f"SELECT label FROM labels WHERE item_id = ? AND feed = ? AND label IN ({marks}) ORDER BY id DESC LIMIT 1",
            (item_id, feed, *STATUS_LABELS),
        ).fetchone()
        return row["label"] if row else None

    def get_item(self, item_id: str) -> Item | None:
        rows = self._query("SELECT * FROM items WHERE id = ?", (item_id,))
        return _row_to_item(rows[0]) if rows else None

    def get_items(self, ids: Iterable[str]) -> list[Item]:
        ids = list(ids)
        out: list[Item] = []
        for chunk in _chunks(ids, 500):
            marks = ", ".join("?" * len(chunk))
            out += [_row_to_item(r) for r in self._query(f"SELECT * FROM items WHERE id IN ({marks})", chunk)]
        return out

    def all_items(self, active_only: bool = False, today: date | None = None) -> list[Item]:
        sql = "SELECT * FROM items"
        args: list[Any] = []
        if active_only:
            sql += " WHERE status != 'dismissed' AND (deadline IS NULL OR deadline >= ?)"
            args.append((today or date.today()).isoformat())
        return [_row_to_item(r) for r in self._query(sql, args)]

    def count_items(self) -> int:
        return self._query("SELECT count(*) FROM items")[0][0]

    def _feed_where(self, q: FeedQuery) -> tuple[str, list[Any]]:
        today = q.today or date.today()
        where: list[str] = []
        args: list[Any] = []
        if q.status:
            where.append("status = ?")
            args.append(q.status)
        elif not q.everything:
            where.append("status != 'dismissed' AND (deadline IS NULL OR deadline >= ?)")
            args.append(today.isoformat())
        if q.kinds:
            where.append(f"kind IN ({', '.join('?' * len(q.kinds))})")
            args += q.kinds
        if q.tags:
            where.append(f"EXISTS (SELECT 1 FROM json_each(items.tags) WHERE value IN ({', '.join('?' * len(q.tags))}))")
            args += q.tags
        if q.not_tags:
            where.append(f"NOT EXISTS (SELECT 1 FROM json_each(items.tags) WHERE value IN "
                         f"({', '.join('?' * len(q.not_tags))}))")
            args += q.not_tags
        if q.min_score is not None:
            where.append("score >= ?")
            args.append(q.min_score)
        if q.due_within is not None:
            where.append("deadline IS NOT NULL AND deadline BETWEEN ? AND ?")
            args += [today.isoformat(), (today + timedelta(days=q.due_within)).isoformat()]
        if q.since is not None:
            where.append("first_seen > ?")
            args.append(to_iso(q.since))
        if q.explore is not None:
            where.append("explore = ?")
            args.append(int(q.explore))
        if q.source:
            where.append("(source = :s OR source LIKE :p OR id IN (SELECT item_id FROM sightings "
                         "WHERE source = :s OR source LIKE :p))".replace(":s", "?").replace(":p", "?"))
            args += [q.source, q.source + ":%", q.source, q.source + ":%"]
        if q.q:
            match = fts_query(q.q)
            if match:
                where.append("id IN (SELECT id FROM items_fts WHERE items_fts MATCH ?)")
                args.append(match)
        return (" AND ".join(where) or "1"), args

    def feed(self, q: FeedQuery) -> list[Item]:
        where, args = self._feed_where(q)
        order = {"deadline": "deadline IS NULL, deadline, score DESC",
                 "newest": "first_seen DESC, score DESC"}.get(q.sort, "score IS NULL, score DESC, first_seen DESC")
        sql = f"SELECT * FROM items WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?"
        return [_row_to_item(r) for r in self._query(sql, [*args, q.limit, q.offset])]

    def count_feed(self, q: FeedQuery) -> int:
        where, args = self._feed_where(q)
        return self._query(f"SELECT count(*) FROM items WHERE {where}", args)[0][0]

    def _corpus_where(self, q: FeedQuery) -> tuple[str, list[Any]]:
        """Filters over the shared items, with no feed's opinion in them."""
        where, args = [], []
        if not q.everything:
            where.append("(deadline IS NULL OR deadline >= ?)")
            args.append((q.today or date.today()).isoformat())
        if q.kinds:
            where.append(f"kind IN ({', '.join('?' * len(q.kinds))})")
            args += q.kinds
        if q.topics:
            clauses = " OR ".join("value = ? OR value LIKE ?" for _ in q.topics)
            where.append(f"EXISTS (SELECT 1 FROM json_each(items.topics) WHERE {clauses})")
            for t in q.topics:
                args += [t, t + ".%"]
        if q.source:
            where.append("(source = ? OR source LIKE ? OR id IN (SELECT item_id FROM sightings WHERE source = ? OR source LIKE ?))")
            args += [q.source, q.source + ":%", q.source, q.source + ":%"]
        if q.since is not None:
            where.append("first_seen > ?")
            args.append(to_iso(q.since))
        if q.q:
            match = fts_query(q.q)
            if match:
                where.append("id IN (SELECT id FROM items_fts WHERE items_fts MATCH ?)")
                args.append(match)
        return (" AND ".join(where) or "1"), args

    def corpus(self, q: FeedQuery) -> list[Item]:
        """The shared items, newest first (or by deadline): facts about the opportunities, whoever they suit."""
        where, args = self._corpus_where(q)
        order = "deadline IS NULL, deadline, first_seen DESC" if q.sort == "deadline" else "first_seen DESC, id"
        return [_row_to_item(r) for r in self._query(
            f"SELECT * FROM items WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?", [*args, q.limit, q.offset])]

    def count_corpus(self, q: FeedQuery) -> int:
        where, args = self._corpus_where(q)
        return self._query(f"SELECT count(*) FROM items WHERE {where}", args)[0][0]

    def search_ids(self, text: str) -> list[str]:
        match = fts_query(text)
        if not match:
            return []
        return [r[0] for r in self._query("SELECT id FROM items_fts WHERE items_fts MATCH ? ORDER BY rank", (match,))]

    # -- sightings --------------------------------------------------------

    def sightings(self, item_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self._query(
            "SELECT source, url, seen_at, record_key FROM sightings WHERE item_id = ? ORDER BY seen_at", (item_id,))]

    def sources_for(self, ids: Iterable[str]) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for chunk in _chunks(list(ids), 500):
            marks = ", ".join("?" * len(chunk))
            for r in self._query(f"SELECT DISTINCT item_id, source FROM sightings WHERE item_id IN ({marks})"
                                 " ORDER BY item_id, source", chunk):
                out.setdefault(r["item_id"], []).append(r["source"])
        return out

    def item_counts_by_source(self) -> dict[str, int]:
        """Distinct items per plugin name (the part of `source` before ':')."""
        rows = self._query(
            "SELECT CASE WHEN instr(source, ':') > 0 THEN substr(source, 1, instr(source, ':') - 1)"
            " ELSE source END AS plugin, count(DISTINCT item_id) FROM sightings GROUP BY plugin")
        return {r[0]: r[1] for r in rows}

    # -- labels -----------------------------------------------------------

    def add_label(self, item_id: str, label: str, at: datetime | None = None, feed: str = "") -> None:
        """Record feedback. Labels belong to one feed: what you tell one feed never changes another."""
        if label not in LABELS:
            raise ValueError(f"unknown label {label!r}")
        with self._tx() as db:
            db.execute("INSERT INTO labels (item_id, label, at, feed) VALUES (?, ?, ?, ?)",
                       (item_id, label, to_iso(at or utcnow()), feed))
            if label in STATUS_LABELS:
                db.execute("UPDATE feed_items SET status = ? WHERE feed = ? AND item_id = ?", (label, feed, item_id))
                if not feed:                                   # legacy single-person mode
                    db.execute("UPDATE items SET status = ? WHERE id = ?", (label, item_id))

    def labels(self, item_id: str | None = None, feed: str = "") -> list[Label]:
        sql, args = "SELECT item_id, label, at, feed FROM labels WHERE feed = ?", [feed]
        if item_id is not None:
            sql, args = sql + " AND item_id = ?", [feed, item_id]
        return [Label(r["item_id"], r["label"], parse_datetime(r["at"]), r["feed"])
                for r in self._query(sql + " ORDER BY id", args)]

    def latest_labels(self, feed: str = "") -> dict[str, Label]:
        """The most recent label per item, in one feed."""
        return {lab.item_id: lab for lab in self.labels(feed=feed)}

    # -- feeds ------------------------------------------------------------

    def upsert_feed(self, name: str, title: str, definition: dict[str, Any], definition_hash: str,
                    now: datetime | None = None) -> FeedRecord:
        """Create a feed or update its definition. Its token, cursor and processed hash are kept."""
        at = to_iso(now or utcnow())
        with self._tx() as db:
            db.execute(
                "INSERT INTO feeds (name, title, definition, definition_hash, created, updated) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(name) DO UPDATE SET title = excluded.title, definition = excluded.definition,"
                " definition_hash = excluded.definition_hash, updated = excluded.updated",
                (name, title, json.dumps(definition, sort_keys=True, default=str), definition_hash, at, at))
        return self.get_feed(name)

    def get_feed(self, name: str) -> FeedRecord | None:
        rows = self._query("SELECT * FROM feeds WHERE name = ?", (name,))
        return _row_to_feed(rows[0]) if rows else None

    def list_feeds(self) -> list[FeedRecord]:
        return [_row_to_feed(r) for r in self._query("SELECT * FROM feeds ORDER BY name")]

    def prune_feeds(self, keep: Iterable[str]) -> list[str]:
        """Remove feeds that are no longer defined, with their per-feed items. Labels are kept: they are
        your feedback, and re-adding the feed brings its history back."""
        keep = set(keep)
        gone = [f.name for f in self.list_feeds() if f.name not in keep]
        with self._tx() as db:
            for name in gone:
                db.execute("DELETE FROM feed_items WHERE feed = ?", (name,))
                db.execute("DELETE FROM feeds WHERE name = ?", (name,))
        return gone

    def set_feed_token_hash(self, name: str, token_hash: str | None) -> None:
        with self._tx() as db:
            if db.execute("UPDATE feeds SET token_hash = ? WHERE name = ?", (token_hash, name)).rowcount == 0:
                raise KeyError(f"no feed {name!r}")

    def feed_for_token_hash(self, token_hash: str) -> str | None:
        rows = self._query("SELECT name FROM feeds WHERE token_hash = ?", (token_hash,))
        return rows[0][0] if rows else None

    def set_feed_cursor(self, name: str, cursor: int, processed_hash: str) -> None:
        with self._tx() as db:
            db.execute("UPDATE feeds SET cursor = ?, processed_hash = ? WHERE name = ?", (cursor, processed_hash, name))

    # -- feeds and profiles made in the page -----------------------------------------------------

    def feeds_version(self) -> int:
        """Bumped whenever a stored feed or profile changes, so readers know to reload."""
        return self.get_meta("feeds.version", 0)

    def save_feed_def(self, kind: str, name: str, body: dict[str, Any], now: datetime | None = None) -> None:
        with self._tx() as db:
            db.execute("INSERT OR REPLACE INTO feed_defs (kind, name, body, updated) VALUES (?, ?, ?, ?)",
                       (kind, name, json.dumps(body, ensure_ascii=False), to_iso(now or utcnow())))
        self.set_meta("feeds.version", self.feeds_version() + 1)

    def delete_feed_def(self, kind: str, name: str) -> bool:
        with self._tx() as db:
            gone = db.execute("DELETE FROM feed_defs WHERE kind = ? AND name = ?", (kind, name)).rowcount > 0
        if gone:
            self.set_meta("feeds.version", self.feeds_version() + 1)
        return gone

    def list_feed_defs(self, kind: str) -> dict[str, dict[str, Any]]:
        return {r["name"]: json.loads(r["body"]) for r in
                self._query("SELECT name, body FROM feed_defs WHERE kind = ? ORDER BY name", (kind,))}

    def adopt_legacy_labels(self, feed: str) -> int:
        """Labels written before feeds existed have feed ''. They were this operator's: give them to `feed`."""
        with self._tx() as db:
            return db.execute("UPDATE labels SET feed = ? WHERE feed = ''", (feed,)).rowcount

    # -- per-feed items ---------------------------------------------------

    def save_feed_items(self, feed: str, rows: Iterable[FeedItemRow], now: datetime | None = None) -> int:
        """Upsert what a feed decided. An existing row keeps its status and `first_matched`; a new row takes its
        status from the feed's latest status label, so rebuilding a feed never forgets what was saved or applied."""
        at = to_iso(now or utcnow())
        count = 0
        with self._tx() as db:
            for r in rows:
                existing = db.execute("SELECT status, first_matched FROM feed_items WHERE feed = ? AND item_id = ?",
                                      (feed, r.item_id)).fetchone()
                status = existing["status"] if existing else (self._status_from_labels(db, r.item_id, feed) or "new")
                db.execute(
                    "INSERT OR REPLACE INTO feed_items (feed, item_id, verdict, reasons, tags, score, why, explore, status,"
                    " first_matched, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (feed, r.item_id, r.verdict, json.dumps(r.reasons, ensure_ascii=False),
                     json.dumps(r.tags, ensure_ascii=False), r.score, json.dumps(r.why, ensure_ascii=False, default=str),
                     int(r.explore), status, existing["first_matched"] if existing else at, at))
                count += 1
        return count

    def clear_feed_items(self, feed: str) -> None:
        with self._tx() as db:
            db.execute("DELETE FROM feed_items WHERE feed = ?", (feed,))

    _VIEW = ("SELECT items.*, fi.verdict AS fi_verdict, fi.reasons AS fi_reasons, fi.tags AS fi_tags, fi.score AS fi_score,"
             " fi.why AS fi_why, fi.explore AS fi_explore, fi.status AS fi_status FROM feed_items fi"
             " JOIN items ON items.id = fi.item_id WHERE fi.feed = ?")

    def get_feed_item(self, feed: str, item_id: str, include_dropped: bool = False) -> Item | None:
        sql = self._VIEW + " AND fi.item_id = ?" + ("" if include_dropped else f" AND fi.verdict IS NOT '{DROPPED}'")
        rows = self._query(sql, (feed, item_id))
        return _row_to_view(rows[0]) if rows else None

    def feed_item_row(self, feed: str, item_id: str) -> FeedItemRow | None:
        rows = self._query("SELECT * FROM feed_items WHERE feed = ? AND item_id = ?", (feed, item_id))
        if not rows:
            return None
        r = rows[0]
        return FeedItemRow(r["item_id"], r["verdict"], json.loads(r["reasons"]), json.loads(r["tags"]), r["score"],
                           json.loads(r["why"]), bool(r["explore"]))

    def active_feed_items(self, feed: str, today: date | None = None) -> list[Item]:
        """Every item the feed keeps that you have not dismissed and that has not expired: the pool the ranker re-scores."""
        sql = (self._VIEW + f" AND fi.verdict IS NOT '{DROPPED}' AND fi.status != 'dismissed'"
               " AND (items.deadline IS NULL OR items.deadline >= ?)")
        return [_row_to_view(r) for r in self._query(sql, (feed, (today or date.today()).isoformat()))]

    def _combined_where(self, q: FeedQuery) -> tuple[str, list[Any]]:
        where, args = self._view_where(q)
        if q.feeds:
            where += f" AND fi.feed IN ({', '.join('?' * len(q.feeds))})"
            args += q.feeds
        if q.verdicts:
            where += f" AND fi.verdict IN ({', '.join('?' * len(q.verdicts))})"
            args += q.verdicts
        return where, args

    def combined_view(self, q: FeedQuery) -> list[Combined]:
        """Every item some feed keeps, once, best score first, with the feeds that keep it (restricted to `q.feeds`
        when given). Dismissed and expired items are left out unless asked for, as in one feed's view."""
        where, args = self._combined_where(q)
        order = {"deadline": "items.deadline IS NULL, items.deadline, best DESC",
                 "newest": "items.first_seen DESC, best DESC",
                 "fit": "vrank, best IS NULL, best DESC, items.first_seen DESC",     # what you can apply to first, then the best match
                 }.get(q.sort, "best IS NULL, best DESC, items.first_seen DESC")
        verdict_rank = "min(CASE fi.verdict WHEN 'eligible' THEN 0 WHEN 'needs_visa' THEN 2 ELSE 1 END)"
        rows = self._query(f"SELECT items.*, max(fi.score) AS best, {verdict_rank} AS vrank FROM feed_items fi JOIN items ON items.id = fi.item_id"
                           f" WHERE {where} GROUP BY items.id ORDER BY {order}, items.id LIMIT ? OFFSET ?",
                           [*args, q.limit, q.offset])
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        members: dict[str, list[Membership]] = {i: [] for i in ids}
        feed_filter = f" AND feed IN ({', '.join('?' * len(q.feeds))})" if q.feeds else ""
        for chunk in _chunks(ids, 500):
            marks = ", ".join("?" * len(chunk))
            for m in self._query(f"SELECT item_id, feed, verdict, reasons, score, status, why FROM feed_items"
                                 f" WHERE item_id IN ({marks}) AND verdict IS NOT '{DROPPED}'{feed_filter}"
                                 f" ORDER BY score IS NULL, score DESC, feed", [*chunk, *q.feeds]):
                members[m["item_id"]].append(Membership(m["feed"], m["verdict"], json.loads(m["reasons"]), m["score"],
                                                        m["status"], (json.loads(m["why"]) or {}).get("match")))
        out = []
        for r in rows:
            d = dict(r)
            best = d.pop("best")
            d.pop("vrank")
            out.append(Combined(_row_to_item(d), best, members[r["id"]]))
        return out

    def count_combined(self, q: FeedQuery) -> int:
        where, args = self._combined_where(q)
        return self._query(f"SELECT count(DISTINCT items.id) FROM feed_items fi JOIN items ON items.id = fi.item_id"
                           f" WHERE {where}", args)[0][0]

    def feeds_keeping(self, item_id: str) -> list[str]:
        """The feeds that currently keep this item."""
        return [r[0] for r in self._query(
            f"SELECT feed FROM feed_items WHERE item_id = ? AND verdict IS NOT '{DROPPED}' ORDER BY feed", (item_id,))]

    def feed_item_counts(self, feed: str) -> dict[str, int]:
        rows = self._query("SELECT coalesce(verdict, 'unrated'), count(*) FROM feed_items WHERE feed = ? GROUP BY 1", (feed,))
        return {r[0]: r[1] for r in rows}

    def _view_where(self, q: FeedQuery) -> tuple[str, list[Any]]:
        today = q.today or date.today()
        where, args = [f"fi.verdict IS NOT '{DROPPED}'"], []
        if q.status:
            where.append("fi.status = ?")
            args.append(q.status)
        elif not q.everything:
            where.append("fi.status != 'dismissed' AND (items.deadline IS NULL OR items.deadline >= ?)")
            args.append(today.isoformat())
        if q.kinds:
            where.append(f"items.kind IN ({', '.join('?' * len(q.kinds))})")
            args += q.kinds
        if q.tags:
            marks = ", ".join("?" * len(q.tags))
            where.append(f"(EXISTS (SELECT 1 FROM json_each(items.tags) WHERE value IN ({marks}))"
                         f" OR EXISTS (SELECT 1 FROM json_each(fi.tags) WHERE value IN ({marks})))")
            args += q.tags * 2
        if q.not_tags:
            marks = ", ".join("?" * len(q.not_tags))
            where.append(f"NOT EXISTS (SELECT 1 FROM json_each(items.tags) WHERE value IN ({marks}))"
                         f" AND NOT EXISTS (SELECT 1 FROM json_each(fi.tags) WHERE value IN ({marks}))")
            args += q.not_tags * 2
        if q.topics:
            clauses = " OR ".join("value = ? OR value LIKE ?" for _ in q.topics)
            where.append(f"EXISTS (SELECT 1 FROM json_each(items.topics) WHERE {clauses})")
            for t in q.topics:
                args += [t, t + ".%"]
        if q.min_score is not None:
            where.append("fi.score >= ?")
            args.append(q.min_score)
        if q.due_within is not None:
            where.append("items.deadline IS NOT NULL AND items.deadline BETWEEN ? AND ?")
            args += [today.isoformat(), (today + timedelta(days=q.due_within)).isoformat()]
        if q.since is not None:
            where.append("items.first_seen > ?")
            args.append(to_iso(q.since))
        if q.explore is not None:
            where.append("fi.explore = ?")
            args.append(int(q.explore))
        if q.source:
            where.append("(items.source = ? OR items.source LIKE ? OR items.id IN (SELECT item_id FROM sightings"
                         " WHERE source = ? OR source LIKE ?))")
            args += [q.source, q.source + ":%", q.source, q.source + ":%"]
        if q.q:
            match = fts_query(q.q)
            if match:
                where.append("items.id IN (SELECT id FROM items_fts WHERE items_fts MATCH ?)")
                args.append(match)
        return " AND ".join(where), args

    def feed_view(self, feed: str, q: FeedQuery) -> list[Item]:
        """The feed's ranked items: corpus facts plus this feed's verdict, tags, score, status."""
        where, args = self._view_where(q)
        order = {"deadline": "items.deadline IS NULL, items.deadline, fi.score DESC",
                 "newest": "items.first_seen DESC, fi.score DESC"}.get(
                     q.sort, "fi.score IS NULL, fi.score DESC, items.first_seen DESC")
        sql = f"{self._VIEW} AND {where} ORDER BY {order} LIMIT ? OFFSET ?"
        return [_row_to_view(r) for r in self._query(sql, [feed, *args, q.limit, q.offset])]

    def count_feed_view(self, feed: str, q: FeedQuery) -> int:
        where, args = self._view_where(q)
        return self._query(f"SELECT count(*) FROM feed_items fi JOIN items ON items.id = fi.item_id"
                           f" WHERE fi.feed = ? AND {where}", [feed, *args])[0][0]

    # -- vectors ----------------------------------------------------------

    def put_vectors(self, model: str, vectors: dict[str, np.ndarray]) -> None:
        with self._tx() as db:
            db.executemany(
                "INSERT OR REPLACE INTO vectors (item_id, model, vec) VALUES (?, ?, ?)",
                [(k, model, np.asarray(v, dtype=np.float32).tobytes()) for k, v in vectors.items()],
            )

    def get_vectors(self, ids: Iterable[str], model: str) -> dict[str, np.ndarray]:
        out: dict[str, np.ndarray] = {}
        for chunk in _chunks(list(ids), 500):
            marks = ", ".join("?" * len(chunk))
            for r in self._query(f"SELECT item_id, vec FROM vectors WHERE model = ? AND item_id IN ({marks})",
                                 [model, *chunk]):
                out[r["item_id"]] = np.frombuffer(r["vec"], dtype=np.float32)
        return out

    def has_vector(self, item_id: str) -> bool:
        return bool(self._query("SELECT 1 FROM vectors WHERE item_id = ? LIMIT 1", (item_id,)))

    def vector_ids(self, model: str) -> set[str]:
        return {r[0] for r in self._query("SELECT item_id FROM vectors WHERE model = ?", (model,))}

    # -- runs and meta ----------------------------------------------------

    def start_run(self, job: str) -> int:
        with self._tx() as db:
            return db.execute("INSERT INTO runs (job, started) VALUES (?, ?)",
                              (job, to_iso(utcnow()))).lastrowid

    def finish_run(self, run_id: int, ok: bool, count: int = 0, new: int = 0, error: str | None = None) -> None:
        with self._tx() as db:
            db.execute("UPDATE runs SET finished = ?, ok = ?, count = ?, new = ?, error = ? WHERE id = ?",
                       (to_iso(utcnow()), int(ok), count, new, error, run_id))

    def runs(self, job: str, limit: int = 10) -> list[dict[str, Any]]:
        return [dict(r) for r in self._query(
            "SELECT * FROM runs WHERE job = ? AND finished IS NOT NULL ORDER BY id DESC LIMIT ?", (job, limit))]

    def last_success(self, job: str) -> datetime | None:
        rows = self._query("SELECT max(finished) FROM runs WHERE job = ? AND ok = 1", (job,))
        return parse_datetime(rows[0][0])

    def get_meta(self, key: str, default: Any = None) -> Any:
        rows = self._query("SELECT value FROM meta WHERE key = ?", (key,))
        return json.loads(rows[0][0]) if rows else default

    def set_meta(self, key: str, value: Any) -> None:
        with self._tx() as db:
            db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                       (key, json.dumps(value, default=str)))

    # -- maintenance ------------------------------------------------------

    def backup(self, directory: str | Path, keep: int = 14, today: date | None = None) -> Path:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"opp-{(today or date.today()).isoformat()}.db"
        target.unlink(missing_ok=True)
        with self._lock:
            self._db.execute("VACUUM INTO ?", (str(target),))
        for old in sorted(directory.glob("opp-*.db"))[:-keep]:
            old.unlink()
        return target


# -- helpers ----------------------------------------------------------------

def fts_query(text: str) -> str:
    """Turn free text into a safe FTS5 query: every word must match."""
    return " ".join(f'"{t}"' for t in re.findall(r"\w+", text))


def _row_to_feed(row: sqlite3.Row) -> FeedRecord:
    return FeedRecord(row["name"], row["title"], json.loads(row["definition"]), row["definition_hash"], row["token_hash"],
                      row["cursor"], row["processed_hash"], parse_datetime(row["created"]), parse_datetime(row["updated"]))


def _row_to_view(row: sqlite3.Row) -> Item:
    """A corpus item with one feed's decisions laid over it: score, why, explore and status come from the feed,
    its tags are added to the item's, and its verdict and reasons join the item's eligibility facts."""
    d = dict(row)
    verdict, reasons = d.pop("fi_verdict"), json.loads(d.pop("fi_reasons"))
    feed_tags = json.loads(d.pop("fi_tags"))
    d["score"], d["why"] = d.pop("fi_score"), d.pop("fi_why")
    d["explore"], d["status"] = d.pop("fi_explore"), d.pop("fi_status")
    item = _row_to_item_dict(d)
    item.tags = list(dict.fromkeys([*item.tags, *feed_tags]))
    if verdict and verdict != DROPPED:
        item.eligibility = {**item.eligibility, "verdict": verdict, "reasons": reasons}
    return item


def _row_to_source_record(row: sqlite3.Row) -> SourceRecord:
    return SourceRecord(row["item_source"], row["key"], row["url"], row["feed"], json.loads(row["record"]),
                        row["schema_version"], parse_datetime(row["first_seen"]), parse_datetime(row["last_seen"]))


def _split_sql(script: str) -> Iterator[str]:
    for statement in script.split(";"):
        if statement.strip():
            yield statement


def _chunks(seq: list, size: int) -> Iterator[list]:
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def _min_text(a: str | None, b: str | None) -> str | None:
    return min(x for x in (a, b) if x) if (a or b) else None


def _max_text(a: str | None, b: str | None) -> str | None:
    return max(x for x in (a, b) if x) if (a or b) else None


def _item_to_row(item: Item) -> dict[str, Any]:
    d = item.to_dict()
    row = {c: d.get(c) for c in _ITEM_COLUMNS}
    for c in _JSON_COLUMNS:
        row[c] = json.dumps(row[c], ensure_ascii=False, default=str)
    row["remote"] = None if item.remote is None else int(item.remote)
    row["explore"] = int(item.explore)
    row["simhash"] = None if item.simhash is None else f"{item.simhash:016x}"
    return row


def _row_to_item(row: sqlite3.Row) -> Item:
    return _row_to_item_dict(dict(row))


def _row_to_item_dict(d: dict[str, Any]) -> Item:
    for c in _JSON_COLUMNS:
        d[c] = json.loads(d[c]) if d[c] else ({} if c in ("eligibility", "why") else [])
    d["remote"] = None if d["remote"] is None else bool(d["remote"])
    d["explore"] = bool(d["explore"])
    d["simhash"] = None if d["simhash"] is None else int(d["simhash"], 16)
    d["deadline"] = parse_date(d["deadline"])
    d["starts"] = parse_date(d["starts"])
    return Item.from_dict(d)
