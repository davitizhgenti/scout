"""SQLite storage for what the core derives: items, sightings, labels, feeds, vectors, runs, FTS5 search.

What each source fetched lives in that source's own file (scout.core.sourcedb), beside this one in `sources/`."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator

import numpy as np

from scout.core import vocab
from scout.core.item import STATUSES, Item, make_id, parse_date, parse_datetime, record_key, to_iso, utcnow
from scout.core.sourcedb import SourceDB, SourceRecord

# The schema. Version 6 is the baseline: a database from before it (versions 1-5) is rebuilt on open, keeping what
# cannot be re-derived (labels, feed tokens, meta); items come back from the sources' own databases on the next
# `process`. Later changes are appended to MIGRATIONS and applied in order.
BASELINE_VERSION = 6
BASELINE = """
CREATE TABLE items (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL, title TEXT NOT NULL, source TEXT NOT NULL,
    org TEXT, kind TEXT, description TEXT NOT NULL DEFAULT '',
    location TEXT, country TEXT, remote INTEGER,
    deadline TEXT, starts TEXT,
    level TEXT NOT NULL DEFAULT '[]', eligibility TEXT NOT NULL DEFAULT '{}',
    tags TEXT NOT NULL DEFAULT '[]', topics TEXT NOT NULL DEFAULT '[]', simhash TEXT,
    first_seen TEXT, last_seen TEXT, rev INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX items_deadline ON items(deadline);
CREATE INDEX items_first_seen ON items(first_seen);
CREATE INDEX items_rev ON items(rev);
CREATE VIRTUAL TABLE items_fts USING fts5(id UNINDEXED, title, org, description);

CREATE TABLE sightings (
    item_id TEXT NOT NULL, source TEXT NOT NULL, url TEXT NOT NULL, seen_at TEXT NOT NULL,
    record_key TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (item_id, source, url)
);
CREATE TABLE labels (
    id INTEGER PRIMARY KEY, item_id TEXT NOT NULL, label TEXT NOT NULL, at TEXT NOT NULL,
    feed TEXT NOT NULL DEFAULT ''
);
CREATE INDEX labels_feed ON labels(feed, item_id, id);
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
    serves TEXT NOT NULL DEFAULT '[]', position INTEGER, slot TEXT,
    status TEXT NOT NULL DEFAULT 'new', first_matched TEXT NOT NULL, updated TEXT NOT NULL,
    PRIMARY KEY (feed, item_id)
);
CREATE INDEX feed_items_score ON feed_items(feed, score);
CREATE INDEX feed_items_position ON feed_items(feed, position);
CREATE INDEX feed_items_item ON feed_items(item_id);
CREATE TABLE feed_defs (
    kind TEXT NOT NULL CHECK (kind IN ('feed', 'profile')), name TEXT NOT NULL,
    body TEXT NOT NULL, updated TEXT NOT NULL,
    PRIMARY KEY (kind, name)
);

CREATE TABLE digests (
    id INTEGER PRIMARY KEY, scope TEXT NOT NULL, period TEXT NOT NULL,
    created TEXT NOT NULL, done_at TEXT,
    UNIQUE (scope, period)
);
CREATE TABLE impressions (
    digest_id INTEGER NOT NULL, feed TEXT NOT NULL, item_id TEXT NOT NULL,
    position INTEGER NOT NULL, slot TEXT, propensity REAL, score REAL, shown_at TEXT NOT NULL,
    PRIMARY KEY (digest_id, item_id)
);
CREATE INDEX impressions_feed ON impressions(feed, item_id);
"""
MIGRATIONS: list[str] = [          # changes after the baseline: MIGRATIONS[0] takes version 6 to 7, and so on
    # 7: feeds and profiles edited in the page are files in personal/ now; the monthly check-in; sent notifications
    """
    DROP TABLE feed_defs;
    CREATE TABLE checkins (id INTEGER PRIMARY KEY, scope TEXT NOT NULL, at TEXT NOT NULL, answer TEXT NOT NULL);
    CREATE TABLE notices (
        feed TEXT NOT NULL, item_id TEXT NOT NULL, key TEXT NOT NULL, sent_at TEXT NOT NULL,
        PRIMARY KEY (feed, item_id, key)
    );
    """,
    # 8: paths you chose to follow; a replanned path points at the one it replaced
    """
    CREATE TABLE plans (
        id INTEGER PRIMARY KEY, profile TEXT NOT NULL, goal TEXT NOT NULL, playbook TEXT NOT NULL,
        steps TEXT NOT NULL, score REAL, status TEXT NOT NULL
            CHECK (status IN ('following', 'replanned', 'done', 'abandoned')),
        replanned_from INTEGER, note TEXT NOT NULL DEFAULT '', created TEXT NOT NULL
    );
    CREATE INDEX plans_goal ON plans(profile, goal, status);
    """,
    # 9: the page is a continuous list, so an impression no longer belongs to a digest: every time an item is shown in
    # a feed is a row of its own (digest_id is kept for the API's digest only)
    """
    CREATE TABLE impressions_new (
        digest_id INTEGER, feed TEXT NOT NULL, item_id TEXT NOT NULL, position INTEGER NOT NULL, slot TEXT,
        propensity REAL, score REAL, shown_at TEXT NOT NULL,
        PRIMARY KEY (feed, item_id, shown_at)
    );
    INSERT OR IGNORE INTO impressions_new SELECT digest_id, feed, item_id, position, slot, propensity, score, shown_at
        FROM impressions;
    DROP TABLE impressions;
    ALTER TABLE impressions_new RENAME TO impressions;
    CREATE INDEX impressions_feed ON impressions(feed, item_id);
    CREATE INDEX impressions_digest ON impressions(digest_id);
    """,
]
SCHEMA_VERSION = BASELINE_VERSION + len(MIGRATIONS)
_KEPT_ON_REBUILD = ("labels", "meta")          # tables copied whole across a rebuild of a pre-baseline database

STATUS_LABELS = frozenset(STATUSES)      # labels that set an item's status in a feed ("new" puts it back: undo)

_ITEM_COLUMNS = ("id", "url", "title", "source", "org", "kind", "description", "location",
                 "country", "remote", "deadline", "starts", "level", "eligibility", "tags", "topics",
                 "simhash", "first_seen", "last_seen")
_JSON_COLUMNS = ("level", "eligibility", "tags", "topics")
DROPPED = "dropped"                 # feed_items.verdict of an item a feed's stages rejected (kept so it can be explained)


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
    statuses: list[str] = field(default_factory=list)   # any of these (instead of one); expired items are left out unless `everything`
    closed: bool | None = None      # True: only items whose deadline has passed; False: only open ones; None: either (with statuses)
    q: str | None = None
    sort: str = "score"             # score | deadline | newest | digest (the composed order)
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
    serves: list[str] = field(default_factory=list)
    position: int | None = None
    slot: str | None = None

    @property
    def dropped(self) -> bool:
        return self.verdict == DROPPED

    def decided(self, item: Item) -> FeedItemRow:
        """This row with the scoring and list decisions the feed's stages made about `item`."""
        self.score, self.why, self.explore = item.score, item.why, item.explore
        self.serves, self.position, self.slot = item.serves, item.position, item.slot
        return self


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
        self._sources: dict[str, SourceDB] = {}
        self.rebuilt = False          # True when a database from before the baseline schema was rebuilt on open
        self._migrate()
        if self.rebuilt:
            for source in self.source_dbs().values():     # items come back from what the sources fetched
                source.reset()

    # -- plumbing ---------------------------------------------------------

    def _migrate(self) -> None:
        with self._tx() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version < BASELINE_VERSION:
                kept = _rebuild(db) if version else {}
                for statement in _split_sql(BASELINE):
                    db.execute(statement)
                _restore(db, kept)
                version = BASELINE_VERSION
                db.execute(f"PRAGMA user_version = {version}")
                self.rebuilt = bool(kept)
            for number, script in enumerate(MIGRATIONS[version - BASELINE_VERSION:], start=version + 1):
                for statement in _split_sql(script):
                    db.execute(statement)
                db.execute(f"PRAGMA user_version = {number}")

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
            for source in self._sources.values():
                source.close()
            self._db.close()

    # -- the sources' own databases ----------------------------------------------------------------

    @property
    def sources_dir(self) -> Path | None:
        """Where the per-source files live: `sources/` beside this database (None in memory)."""
        return None if self.path == ":memory:" else Path(self.path).parent / "sources"

    def source_db(self, instance: str, record: type | None = None) -> SourceDB:
        """The database of one configured source entry, created on first use. Given the source's Record model, its
        `records` table follows that model's fields."""
        with self._lock:
            db = self._sources.get(instance)
            if db is None:
                path = ":memory:" if self.sources_dir is None else self.sources_dir / f"{instance}.db"
                db = self._sources[instance] = SourceDB(path, instance, record)
            elif record is not None:
                db.use_schema(record)
            return db

    def source_dbs(self) -> dict[str, SourceDB]:
        """Every source database: the ones open and every file in sources/."""
        if self.sources_dir is not None and self.sources_dir.is_dir():
            for path in sorted(self.sources_dir.glob("*.db")):
                self.source_db(path.stem)
        return dict(self._sources)

    def _existing(self, instance: str) -> SourceDB | None:
        """The source's database if it has one; reading never creates a file."""
        if instance in self._sources or (self.sources_dir is not None and (self.sources_dir / f"{instance}.db").is_file()):
            return self.source_db(instance)
        return None

    def source_records(self, instance: str, limit: int = 50, offset: int = 0, q: str | None = None) -> list[SourceRecord]:
        """The latest native record of each posting one source entry fetched, most recently seen first."""
        db = self._existing(instance)
        return db.list(limit, offset, q) if db else []

    def count_source_records(self, instance: str) -> int:
        db = self._existing(instance)
        return db.count() if db else 0

    def find_record(self, item_source: str, key: str) -> SourceRecord | None:
        """The latest native record behind a sighting, from whichever source database holds it."""
        for db in self.source_dbs().values():
            found = db.latest(item_source, key)
            if found is not None:
                return found
        return None

    def touch(self, item: Item, seen_at: datetime) -> None:
        """A source reported a known record again: it is still live. Dedup may have merged it into another item, so
        sightings are followed too."""
        at = to_iso(seen_at)
        with self._tx() as db:
            db.execute("UPDATE items SET last_seen = max(coalesce(last_seen, ''), :at) WHERE id = :id"
                       " OR id IN (SELECT item_id FROM sightings WHERE source = :source AND url = :url)",
                       {"at": at, "id": item.id, "source": item.source, "url": item.url})
            db.execute("UPDATE sightings SET seen_at = max(seen_at, ?) WHERE source = ? AND url = ?",
                       (at, item.source, item.url))

    def reset_items(self) -> None:
        """Forget derived state so `items` can be rebuilt from the sources' databases.
        Labels and vectors are kept: both are keyed by stable item IDs."""
        with self._tx() as db:
            db.execute("DELETE FROM items")
            db.execute("DELETE FROM items_fts")
            db.execute("DELETE FROM sightings")
            db.execute("DELETE FROM feed_items")
            db.execute("UPDATE feeds SET cursor = 0, processed_hash = ''")      # every feed reprocesses
        for source in self.source_dbs().values():
            source.reset()

    # -- items ------------------------------------------------------------

    def save_items(self, items: Iterable[Item]) -> int:
        """Upsert corpus items. An existing row keeps its earliest first_seen. Status lives per feed, in feed_items."""
        count = 0
        with self._tx() as db:
            for item in items:
                row = _item_to_row(item)
                existing = db.execute("SELECT first_seen, last_seen FROM items WHERE id = ?", (item.id,)).fetchone()
                if existing:
                    row["first_seen"] = _min_text(existing["first_seen"], row["first_seen"])
                    row["last_seen"] = _max_text(existing["last_seen"], row["last_seen"])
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
            sql += " WHERE deadline IS NULL OR deadline >= ?"
            args.append((today or date.today()).isoformat())
        return [_row_to_item(r) for r in self._query(sql, args)]

    def count_items(self) -> int:
        return self._query("SELECT count(*) FROM items")[0][0]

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

    def bm25(self, text: str, ids: Iterable[str]) -> dict[str, float]:
        """BM25 relevance of each of these items to free text (any word may match; titles count double), from the
        full-text index. Higher is better; items matching no word are left out."""
        terms = list(dict.fromkeys(t.lower() for t in re.findall(r"\w{2,}", text)))[:64]
        wanted = set(ids)
        if not terms or not wanted:
            return {}
        rows = self._query("SELECT id, bm25(items_fts, 0.0, 2.0, 1.0, 1.0) FROM items_fts WHERE items_fts MATCH ?",
                           (" OR ".join(f'"{t}"' for t in terms),))
        return {r[0]: -float(r[1]) for r in rows if r[0] in wanted}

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
        if label not in vocab.LABELS:
            raise ValueError(f"unknown label {label!r}")
        with self._tx() as db:
            db.execute("INSERT INTO labels (item_id, label, at, feed) VALUES (?, ?, ?, ?)",
                       (item_id, label, to_iso(at or utcnow()), feed))
            if label in STATUS_LABELS:
                db.execute("UPDATE feed_items SET status = ? WHERE feed = ? AND item_id = ?", (label, feed, item_id))

    def labels(self, item_id: str | None = None, feed: str = "") -> list[Label]:
        sql, args = "SELECT item_id, label, at, feed FROM labels WHERE feed = ?", [feed]
        if item_id is not None:
            sql, args = sql + " AND item_id = ?", [feed, item_id]
        return [Label(r["item_id"], r["label"], parse_datetime(r["at"]), r["feed"])
                for r in self._query(sql + " ORDER BY id", args)]

    def latest_labels(self, feed: str = "") -> dict[str, Label]:
        """The most recent label per item, in one feed."""
        return {lab.item_id: lab for lab in self.labels(feed=feed)}

    def shown_unlabelled(self, feed: str, before: datetime) -> list[str]:
        """Items a digest of this feed showed before `before` that got no label in the feed since: a quiet no."""
        return [r[0] for r in self._query(
            "SELECT DISTINCT i.item_id FROM impressions i WHERE i.feed = ? AND i.shown_at < ?"
            " AND NOT EXISTS (SELECT 1 FROM labels l WHERE l.feed = i.feed AND l.item_id = i.item_id AND l.at >= i.shown_at)",
            (feed, to_iso(before)))]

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
                    "INSERT OR REPLACE INTO feed_items (feed, item_id, verdict, reasons, tags, score, why, explore,"
                    " serves, position, slot, status, first_matched, updated)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (feed, r.item_id, r.verdict, json.dumps(r.reasons, ensure_ascii=False),
                     json.dumps(r.tags, ensure_ascii=False), r.score, json.dumps(r.why, ensure_ascii=False, default=str),
                     int(r.explore), json.dumps(r.serves), r.position, r.slot, status,
                     existing["first_matched"] if existing else at, at))
                count += 1
        return count

    def clear_feed_items(self, feed: str) -> None:
        with self._tx() as db:
            db.execute("DELETE FROM feed_items WHERE feed = ?", (feed,))

    _VIEW = ("SELECT items.*, fi.verdict AS fi_verdict, fi.reasons AS fi_reasons, fi.tags AS fi_tags, fi.score AS fi_score,"
             " fi.why AS fi_why, fi.explore AS fi_explore, fi.serves AS fi_serves, fi.position AS fi_position,"
             " fi.slot AS fi_slot, fi.status AS fi_status FROM feed_items fi"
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
                           json.loads(r["why"]), bool(r["explore"]), json.loads(r["serves"]), r["position"], r["slot"])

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
        if q.statuses:
            where.append(f"fi.status IN ({', '.join('?' * len(q.statuses))})")
            args += q.statuses
            if q.closed is True:
                where.append("items.deadline IS NOT NULL AND items.deadline < ?")
                args.append(today.isoformat())
            elif q.closed is False or not q.everything:
                where.append("(items.deadline IS NULL OR items.deadline >= ?)")
                args.append(today.isoformat())
        elif q.status:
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
                 "newest": "items.first_seen DESC, fi.score DESC",
                 "digest": "fi.position IS NULL, fi.position, fi.score DESC"}.get(
                     q.sort, "fi.score IS NULL, fi.score DESC, items.first_seen DESC")
        sql = f"{self._VIEW} AND {where} ORDER BY {order} LIMIT ? OFFSET ?"
        return [_row_to_view(r) for r in self._query(sql, [feed, *args, q.limit, q.offset])]

    def count_feed_view(self, feed: str, q: FeedQuery) -> int:
        where, args = self._view_where(q)
        return self._query(f"SELECT count(*) FROM feed_items fi JOIN items ON items.id = fi.item_id"
                           f" WHERE fi.feed = ? AND {where}", [feed, *args])[0][0]

    # -- digests ----------------------------------------------------------

    def create_digest(self, scope: str, period: str, at: datetime | None = None) -> int:
        """A new digest issue for `scope` (a feed or a profile) in `period`; the existing one if already made."""
        with self._tx() as db:
            db.execute("INSERT OR IGNORE INTO digests (scope, period, created) VALUES (?, ?, ?)",
                       (scope, period, to_iso(at or utcnow())))
            return db.execute("SELECT id FROM digests WHERE scope = ? AND period = ?", (scope, period)).fetchone()[0]

    def digest(self, digest_id: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM digests WHERE id = ?", (digest_id,))
        return dict(rows[0]) if rows else None

    def find_digest(self, scope: str, period: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM digests WHERE scope = ? AND period = ?", (scope, period))
        return dict(rows[0]) if rows else None

    def mark_digest_done(self, digest_id: int, at: datetime | None = None) -> None:
        with self._tx() as db:
            db.execute("UPDATE digests SET done_at = coalesce(done_at, ?) WHERE id = ?", (to_iso(at or utcnow()), digest_id))

    def log_impressions(self, digest_id: int, rows: Iterable[tuple[str, str, int, str | None, float | None, float | None]],
                        at: datetime | None = None) -> None:
        """What a digest shows: (feed, item, position, slot, propensity, score) each, logged once."""
        when = to_iso(at or utcnow())
        with self._tx() as db:
            db.executemany("INSERT OR IGNORE INTO impressions (digest_id, feed, item_id, position, slot, propensity, score,"
                           " shown_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [(digest_id, *r, when) for r in rows])

    def log_shown(self, rows: Iterable[tuple[str, str, int, str | None, float | None, float | None]],
                  at: datetime | None = None, quiet_for: timedelta = timedelta(hours=12)) -> int:
        """The page showed these items: (feed, item, position, slot, propensity, score) each. An item already logged for the
        feed within `quiet_for` is not logged again, so reloading the page does not count as seeing it afresh."""
        now = at or utcnow()
        when, cutoff = to_iso(now), to_iso(now - quiet_for)
        logged = 0
        with self._tx() as db:
            for feed, item_id, position, slot, propensity, score in rows:
                if db.execute("SELECT 1 FROM impressions WHERE feed = ? AND item_id = ? AND shown_at >= ? LIMIT 1",
                              (feed, item_id, cutoff)).fetchone():
                    continue
                db.execute("INSERT OR IGNORE INTO impressions (digest_id, feed, item_id, position, slot, propensity, score,"
                           " shown_at) VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)",
                           (feed, item_id, position, slot, propensity, score, when))
                logged += 1
        return logged

    def impressions(self, digest_id: int) -> list[dict[str, Any]]:
        return [dict(r) for r in self._query("SELECT * FROM impressions WHERE digest_id = ? ORDER BY position", (digest_id,))]

    def recently_shown(self, feeds: list[str], since: datetime, slot: str | None = None) -> set[str]:
        """Item ids these feeds showed (optionally in one slot) since `since`."""
        if not feeds:
            return set()
        marks = ", ".join("?" * len(feeds))
        sql = f"SELECT DISTINCT item_id FROM impressions WHERE feed IN ({marks}) AND shown_at >= ?"
        args: list[Any] = [*feeds, to_iso(since)]
        if slot:
            sql += " AND slot = ?"
            args.append(slot)
        return {r[0] for r in self._query(sql, args)}

    def count_new_since(self, feeds: list[str], since: datetime) -> int:
        """Open items these feeds kept that the corpus first saw after `since`: what "N new" counts."""
        return sum(self.count_feed_view(f, FeedQuery(status="new", since=since)) for f in feeds)

    def labelled_since(self, feed: str, item_id: str, since: str) -> str | None:
        """The latest label of an item in a feed given at or after `since` (an ISO time), if any."""
        rows = self._query("SELECT label FROM labels WHERE feed = ? AND item_id = ? AND at >= ? ORDER BY id DESC LIMIT 1",
                           (feed, item_id, since))
        return rows[0][0] if rows else None

    # -- what a person did: metrics, check-ins, notifications ---------------

    def activity(self, feeds: list[str], since: datetime) -> list[dict[str, Any]]:
        """Every label given in these feeds since `since`, with what the feed knew of the item: (feed, item_id, label,
        at, serves, status, deadline), oldest first."""
        if not feeds:
            return []
        marks = ", ".join("?" * len(feeds))
        return [dict(r) for r in self._query(
            f"SELECT l.feed, l.item_id, l.label, l.at, coalesce(fi.serves, '[]') AS serves, fi.status, items.deadline"
            f" FROM labels l LEFT JOIN feed_items fi ON fi.feed = l.feed AND fi.item_id = l.item_id"
            f" LEFT JOIN items ON items.id = l.item_id WHERE l.feed IN ({marks}) AND l.at >= ? ORDER BY l.id",
            [*feeds, to_iso(since)])]

    def first_answers(self, feeds: list[str]) -> list[tuple[str, str]]:
        """(shown_at, first label at) for every item shown in these feeds that got an answer."""
        if not feeds:
            return []
        marks = ", ".join("?" * len(feeds))
        return [(r[0], r[1]) for r in self._query(
            f"SELECT i.shown_at, min(l.at) FROM impressions i"
            f" JOIN labels l ON l.feed = i.feed AND l.item_id = i.item_id AND l.at >= i.shown_at"
            f" WHERE i.feed IN ({marks}) GROUP BY i.feed, i.item_id, i.shown_at", feeds)]

    def saved_past_deadline(self, feeds: list[str], today: date) -> int:
        """Items you saved and never applied to whose deadline has passed."""
        if not feeds:
            return 0
        marks = ", ".join("?" * len(feeds))
        return self._query(f"SELECT count(DISTINCT fi.item_id) FROM feed_items fi JOIN items ON items.id = fi.item_id"
                           f" WHERE fi.feed IN ({marks}) AND fi.status = 'saved' AND items.deadline < ?",
                           [*feeds, today.isoformat()])[0][0]

    def add_checkin(self, scope: str, answer: str, at: datetime | None = None) -> None:
        with self._tx() as db:
            db.execute("INSERT INTO checkins (scope, at, answer) VALUES (?, ?, ?)", (scope, to_iso(at or utcnow()), answer))

    def checkins(self, scope: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self._query("SELECT at, answer FROM checkins WHERE scope = ? ORDER BY id", (scope,))]

    def notice_sent(self, feed: str, item_id: str, key: str) -> bool:
        return bool(self._query("SELECT 1 FROM notices WHERE feed = ? AND item_id = ? AND key = ?", (feed, item_id, key)))

    def record_notice(self, feed: str, item_id: str, key: str, at: datetime | None = None) -> None:
        with self._tx() as db:
            db.execute("INSERT OR IGNORE INTO notices (feed, item_id, key, sent_at) VALUES (?, ?, ?, ?)",
                       (feed, item_id, key, to_iso(at or utcnow())))

    # -- plans ------------------------------------------------------------

    def follow_plan(self, profile: str, goal: str, playbook: str, steps: list[tuple[str, str | None]], score: float,
                    replanned_from: int | None = None, note: str = "", at: datetime | None = None) -> int:
        """Follow a path for a goal; the path followed before for it (if any) is set aside."""
        with self._tx() as db:
            db.execute("UPDATE plans SET status = ? WHERE profile = ? AND goal = ? AND status = 'following'",
                       ("replanned" if replanned_from else "abandoned", profile, goal))
            return db.execute(
                "INSERT INTO plans (profile, goal, playbook, steps, score, status, replanned_from, note, created)"
                " VALUES (?, ?, ?, ?, ?, 'following', ?, ?, ?)",
                (profile, goal, playbook, json.dumps(steps), score, replanned_from, note, to_iso(at or utcnow()))).lastrowid

    def followed_plan(self, profile: str, goal: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM plans WHERE profile = ? AND goal = ? AND status = 'following'"
                           " ORDER BY id DESC LIMIT 1", (profile, goal))
        if not rows:
            return None
        plan = dict(rows[0])
        plan["steps"] = [tuple(s) for s in json.loads(plan["steps"])]
        return plan

    def set_plan_status(self, plan_id: int, status: str) -> bool:
        with self._tx() as db:
            return db.execute("UPDATE plans SET status = ? WHERE id = ?", (status, plan_id)).rowcount > 0

    def statuses(self, feeds: list[str], ids: Iterable[str]) -> dict[str, str]:
        """The status that matters most for each item across these feeds (applied beats saved beats new ...)."""
        ids = list(ids)
        out: dict[str, str] = {}
        if not feeds or not ids:
            return out
        for chunk in _chunks(ids, 400):
            rows = self._query(f"SELECT item_id, status FROM feed_items WHERE feed IN ({', '.join('?' * len(feeds))})"
                               f" AND item_id IN ({', '.join('?' * len(chunk))})", [*feeds, *chunk])
            for r in rows:
                current = out.get(r["item_id"])
                if current is None or vocab.STATUS_ORDER.index(r["status"]) < vocab.STATUS_ORDER.index(current):
                    out[r["item_id"]] = r["status"]
        return out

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

    def last_started(self, job: str) -> datetime | None:
        """When the job was last started, whatever came of it: what decides when it is due again."""
        rows = self._query("SELECT max(started) FROM runs WHERE job = ?", (job,))
        return parse_datetime(rows[0][0])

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
        """A consistent copy of this database and every source's, in `directory/<date>/`; the newest `keep` are kept."""
        directory = Path(directory)
        target = directory / (today or date.today()).isoformat()
        shutil.rmtree(target, ignore_errors=True)
        (target / "sources").mkdir(parents=True)
        with self._lock:
            self._db.execute("VACUUM INTO ?", (str(target / Path(self.path).name),))
        for name, source in self.source_dbs().items():
            source.backup(target / "sources" / f"{name}.db")
        for old in sorted(p for p in directory.iterdir() if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name))[:-keep]:
            shutil.rmtree(old)
        return target


# -- helpers ----------------------------------------------------------------

def _rebuild(db: sqlite3.Connection) -> dict[str, Any]:
    """Read what a pre-baseline database holds that cannot be re-derived, then drop every table."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    kept: dict[str, Any] = {}
    if "labels" in tables:
        cols = {r[1] for r in db.execute("PRAGMA table_info(labels)")}
        feed = "feed" if "feed" in cols else "''"
        kept["labels"] = db.execute(f"SELECT item_id, label, at, {feed} FROM labels ORDER BY id").fetchall()
    if "meta" in tables:
        kept["meta"] = db.execute("SELECT key, value FROM meta WHERE key NOT IN ('rev')").fetchall()
    if "feeds" in tables:
        kept["feeds"] = db.execute("SELECT name, token_hash, created FROM feeds WHERE token_hash IS NOT NULL").fetchall()
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                              " AND name NOT LIKE 'items_fts_%'").fetchall():
        db.execute(f'DROP TABLE IF EXISTS "{name}"')
    return kept


def _restore(db: sqlite3.Connection, kept: dict[str, Any]) -> None:
    db.executemany("INSERT INTO labels (item_id, label, at, feed) VALUES (?, ?, ?, ?)", kept.get("labels", []))
    db.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", kept.get("meta", []))
    db.executemany("INSERT INTO feeds (name, token_hash, created, updated) VALUES (?, ?, ?, ?)",
                   [(n, t, c, c) for n, t, c in kept.get("feeds", [])])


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
    d["score"], d["why"] = d.pop("fi_score"), json.loads(d.pop("fi_why") or "{}")
    d["explore"], d["status"] = bool(d.pop("fi_explore")), d.pop("fi_status")
    d["serves"], d["position"], d["slot"] = json.loads(d.pop("fi_serves")), d.pop("fi_position"), d.pop("fi_slot")
    item = _row_to_item_dict(d)
    item.tags = list(dict.fromkeys([*item.tags, *feed_tags]))
    if verdict and verdict != DROPPED:
        item.eligibility = {**item.eligibility, "verdict": verdict, "reasons": reasons}
    return item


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
    row["simhash"] = None if item.simhash is None else f"{item.simhash:016x}"
    return row


def _row_to_item(row: sqlite3.Row) -> Item:
    return _row_to_item_dict(dict(row))


def _row_to_item_dict(d: dict[str, Any]) -> Item:
    for c in _JSON_COLUMNS:
        d[c] = json.loads(d[c]) if d[c] else ({} if c in ("eligibility", "why") else [])
    d["remote"] = None if d["remote"] is None else bool(d["remote"])
    d["simhash"] = None if d["simhash"] is None else int(d["simhash"], 16)
    d["deadline"] = parse_date(d["deadline"])
    d["starts"] = parse_date(d["starts"])
    return Item.from_dict(d)
