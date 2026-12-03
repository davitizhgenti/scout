"""One SQLite file per source: what that source fetched, in the source's own shape.

    data/sources/<instance>.db
      log       every distinct version of every record the source fetched (the raw log); each is processed once
      records   the latest record of each posting, with one column per top-level field of the source's schema.py,
                so any SQLite tool can query it:  sqlite3 data/sources/greenhouse.db 'select title from records'

The core reads pending records from here, maps them with the source's `to_item()`, and keeps only what it derives (items,
feeds, labels) in its own database. A source's data lives and dies with its file: delete the folder and the file, and
nothing else needs to change; `scout process --all` rebuilds every item from these files.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import types
import typing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

from pydantic import BaseModel

from scout.core.item import parse_datetime, to_iso, utcnow

# Columns of `records` that the engine owns; a source's own fields never start with an underscore.
FIXED = ("_source", "_key", "_url", "_version", "_first_seen", "_last_seen", "_record")
SQL_TYPES = {str: "TEXT", int: "INTEGER", float: "REAL", bool: "INTEGER", date: "TEXT", datetime: "TEXT"}

LOG = """
CREATE TABLE IF NOT EXISTS log (
    id INTEGER PRIMARY KEY,
    hash TEXT NOT NULL UNIQUE,              -- identity of this version of the record (volatile fields left out)
    item_source TEXT NOT NULL,              -- the Item.source it maps to, e.g. greenhouse:imc
    key TEXT NOT NULL,                      -- the posting: its URL, or title:<title> when it has none
    url TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    fetched_at TEXT NOT NULL,
    seen_at TEXT NOT NULL,
    processed INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS log_pending ON log(processed, id);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


@dataclass
class LogEntry:
    id: int
    item_source: str
    fetched_at: datetime
    payload: dict[str, Any]
    schema_version: int


@dataclass
class SourceRecord:
    """The latest native record of one posting."""
    instance: str
    item_source: str
    key: str
    url: str
    record: dict[str, Any]
    schema_version: int
    first_seen: datetime
    last_seen: datetime


def columns(record: type[BaseModel] | None) -> dict[str, str]:
    """{field: SQL type} for the top-level scalar fields of a Record model (lists and nested objects stay in _record)."""
    out = {}
    for name, f in (record.model_fields.items() if record else ()):
        kind = f.annotation
        if typing.get_origin(kind) in (typing.Union, types.UnionType):
            args = [a for a in typing.get_args(kind) if a is not type(None)]
            kind = args[0] if len(args) == 1 else None
        if kind in SQL_TYPES and not name.startswith("_"):
            out[name] = SQL_TYPES[kind]
    return out


def _scalar(value: Any) -> Any:
    if isinstance(value, bool):
        return int(value)
    return value if isinstance(value, (str, int, float)) or value is None else json.dumps(value, default=str)


class SourceDB:
    """Thread-safe, like the Store: one connection guarded by a lock."""

    def __init__(self, path: str | Path, instance: str, record: type[BaseModel] | None = None):
        self.path, self.instance = str(path), instance
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._db.execute("PRAGMA busy_timeout = 10000")
        if self.path != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")
        with self._tx() as db:
            for statement in LOG.split(";"):
                if statement.strip():
                    db.execute(statement)
        self._columns: dict[str, str] = {}
        self.use_schema(record)

    # -- plumbing ---------------------------------------------------------

    class _Tx:
        def __init__(self, sdb: SourceDB):
            self.sdb = sdb

        def __enter__(self) -> sqlite3.Connection:
            self.sdb._lock.acquire()
            self.sdb._db.execute("BEGIN IMMEDIATE")
            return self.sdb._db

        def __exit__(self, exc_type, *_):
            try:
                self.sdb._db.execute("ROLLBACK" if exc_type else "COMMIT")
            finally:
                self.sdb._lock.release()

    def _tx(self) -> SourceDB._Tx:
        return SourceDB._Tx(self)

    def _query(self, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, tuple(args)).fetchall()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def backup(self, target: str | Path) -> None:
        with self._lock:
            self._db.execute("VACUUM INTO ?", (str(target),))

    # -- the records table follows the source's schema ---------------------

    def use_schema(self, record: type[BaseModel] | None) -> None:
        """Lay out `records` for this Record model. When the model's fields changed since the table was built, the
        table is rebuilt from the log (the latest version of each posting), so it always matches schema.py."""
        wanted = columns(record) if record is not None else None
        stored = self._query("SELECT value FROM meta WHERE key = 'columns'")
        current = json.loads(stored[0][0]) if stored else None
        if wanted is None:                                  # opened without the source's code: keep what is there
            wanted = current if current is not None else {}
        if current == wanted:
            self._columns = wanted
            return
        self._columns = wanted
        with self._tx() as db:
            db.execute("DROP TABLE IF EXISTS records")
            data = "".join(f', "{c}" {t}' for c, t in wanted.items())
            db.execute("CREATE TABLE records (_source TEXT NOT NULL, _key TEXT NOT NULL, _url TEXT NOT NULL,"
                       " _version INTEGER NOT NULL, _first_seen TEXT NOT NULL, _last_seen TEXT NOT NULL,"
                       f" _record TEXT NOT NULL{data}, PRIMARY KEY (_source, _key))")
            db.execute("CREATE INDEX records_last_seen ON records(_last_seen)")
            db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('columns', ?)", (json.dumps(wanted),))
            for r in db.execute("SELECT * FROM log ORDER BY id").fetchall():
                self._upsert(db, r["item_source"], r["key"], r["url"], json.loads(r["payload"]), r["schema_version"],
                             r["fetched_at"], r["seen_at"])

    def _upsert(self, db: sqlite3.Connection, item_source: str, key: str, url: str, record: dict[str, Any],
                version: int, first: str, last: str) -> None:
        names = list(self._columns)
        values = {"s": item_source, "k": key, "u": url, "v": version, "f": first, "l": last,
                  "r": json.dumps(record, sort_keys=True, ensure_ascii=False, default=str),
                  **{f"c{i}": _scalar(record.get(c)) for i, c in enumerate(names)}}
        cols = "".join(f', "{c}"' for c in names)
        marks = "".join(f", :c{i}" for i in range(len(names)))
        sets = "".join(f', "{c}" = :c{i}' for i, c in enumerate(names))
        db.execute(f"INSERT INTO records (_source, _key, _url, _version, _first_seen, _last_seen, _record{cols})"
                   f" VALUES (:s, :k, :u, :v, :f, :l, :r{marks})"
                   f" ON CONFLICT(_source, _key) DO UPDATE SET _url = :u, _version = :v, _record = :r,"
                   f" _last_seen = max(_last_seen, :l){sets}", values)

    # -- writing ------------------------------------------------------------

    def add(self, item_source: str, key: str, url: str, record: dict[str, Any], fetched_at: datetime | None = None,
            schema_version: int = 1, volatile: frozenset[str] = frozenset()) -> bool:
        """Store a native `record` of the posting `key` (its URL, or `title:<title>`). An identical record is stored once;
        seeing it again only refreshes when it was seen. Returns True when the record is new."""
        fetched = to_iso(fetched_at or utcnow())
        body = json.dumps(record, sort_keys=True, ensure_ascii=False, default=str)
        stable = json.dumps({k: v for k, v in record.items() if k not in volatile}, sort_keys=True,
                            ensure_ascii=False, default=str) if volatile else body
        digest = hashlib.sha1(f"{self.instance}\n{item_source}\n{url}\n{stable}".encode()).hexdigest()
        with self._tx() as db:
            self._upsert(db, item_source, key, url, record, schema_version, fetched, fetched)
            if db.execute("SELECT 1 FROM log WHERE hash = ?", (digest,)).fetchone() is None:
                db.execute("INSERT INTO log (hash, item_source, key, url, schema_version, fetched_at, seen_at, payload)"
                           " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (digest, item_source, key, url, schema_version, fetched, fetched, body))
                return True
            db.execute("UPDATE log SET seen_at = ? WHERE hash = ?", (fetched, digest))
            return False

    def adopt(self, digest: str, item_source: str, key: str, url: str, record: dict[str, Any], schema_version: int,
              fetched_at: str, seen_at: str, processed: bool) -> None:
        """Take over a row of the raw log every source used to share, keeping its identity, times and state."""
        with self._tx() as db:
            self._upsert(db, item_source, key, url, record, schema_version, fetched_at, seen_at)
            db.execute("INSERT OR IGNORE INTO log (hash, item_source, key, url, schema_version, fetched_at, seen_at, processed,"
                       " payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (digest, item_source, key, url, schema_version, fetched_at, seen_at, int(processed),
                        json.dumps(record, sort_keys=True, ensure_ascii=False, default=str)))

    def pending(self, limit: int | None = None) -> list[LogEntry]:
        sql = "SELECT id, item_source, schema_version, fetched_at, payload FROM log WHERE processed = 0 ORDER BY id"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [LogEntry(r["id"], r["item_source"], parse_datetime(r["fetched_at"]), json.loads(r["payload"]),
                         r["schema_version"]) for r in self._query(sql)]

    def mark_processed(self, ids: Iterable[int]) -> None:
        with self._tx() as db:
            db.executemany("UPDATE log SET processed = 1 WHERE id = ?", [(i,) for i in ids])

    def reset(self) -> None:
        """Queue every record for processing again (the items are being rebuilt)."""
        with self._tx() as db:
            db.execute("UPDATE log SET processed = 0")

    # -- reading ------------------------------------------------------------

    def latest(self, item_source: str, key: str) -> SourceRecord | None:
        rows = self._query("SELECT * FROM records WHERE _source = ? AND _key = ?", (item_source, key))
        return self._row(rows[0]) if rows else None

    def list(self, limit: int = 50, offset: int = 0, q: str | None = None) -> list[SourceRecord]:
        sql, args = "SELECT * FROM records", []
        if q:
            sql += " WHERE _record LIKE ? ESCAPE '\\'"
            args.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        sql += " ORDER BY _last_seen DESC, _url LIMIT ? OFFSET ?"
        return [self._row(r) for r in self._query(sql, [*args, limit, offset])]

    def count(self) -> int:
        return self._query("SELECT count(*) FROM records")[0][0]

    def _row(self, r: sqlite3.Row) -> SourceRecord:
        return SourceRecord(self.instance, r["_source"], r["_key"], r["_url"], json.loads(r["_record"]), r["_version"],
                            parse_datetime(r["_first_seen"]), parse_datetime(r["_last_seen"]))
