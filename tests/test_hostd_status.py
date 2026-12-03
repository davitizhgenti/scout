"""deploy/hostd/status: the page hostd's menu shows of what the engine is doing. It reads the database and writes nothing."""

import importlib.util
import json
import re
import sqlite3
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

import pytest

from opp.testing import REPO

_spec = importlib.util.spec_from_file_location("hostd_status", REPO / "deploy" / "hostd" / "status" / "status.py")
status = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(status)

NOW = datetime(2026, 11, 16, 12, 0, 0, tzinfo=timezone.utc)   # a Monday
SCHEMA = """
CREATE TABLE runs (id INTEGER PRIMARY KEY, job TEXT NOT NULL, started TEXT NOT NULL, finished TEXT,
                   ok INTEGER, count INTEGER, new INTEGER, error TEXT);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE items (id TEXT PRIMARY KEY);
"""


def iso(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture()
def dbfile(tmp_path):
    path = tmp_path / "opp.db"
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.commit()
    db.close()
    return path


def run(path, job, started, finished=None, ok=1, count=0, new=0, error=None):
    db = sqlite3.connect(path)
    db.execute("INSERT INTO runs (job, started, finished, ok, count, new, error) VALUES (?,?,?,?,?,?,?)",
               (job, iso(started), iso(finished) if finished is not None else None, ok, count, new, error))
    db.commit()
    db.close()


def rows(doc, section):
    return next(s for s in doc["sections"] if s["title"] == section)["rows"]


def test_idle_when_nothing_runs_and_the_worker_is_active(dbfile):
    run(dbfile, "process", 20, 19, new=0)
    doc = status.document(dbfile, now=NOW)
    assert [s["title"] for s in doc["sections"]] == ["Running now", "Next runs", "Counts"]
    assert rows(doc, "Running now") == [{"title": "Idle", "subtitle": "nothing is running"}]
    worker = rows(doc, "Counts")[0]
    assert (worker["title"], worker["value"], worker["tone"]) == ("Worker", "active", "positive")


def test_what_is_running_now_and_for_how_long(dbfile):
    run(dbfile, "source:eurodesk", 2)
    run(dbfile, "process", 1)
    got = rows(status.document(dbfile, now=NOW), "Running now")
    assert [(r["title"], r["subtitle"], r["badge"], r["tone"]) for r in got] == [
        ("Fetching eurodesk", "for 2 min", "running", "positive"), ("Processing", "for 60 s", "running", "positive")]


def test_a_crashed_workers_unfinished_run_is_not_running(dbfile):
    run(dbfile, "source:old", 60 * 24)   # started a day ago, never finished
    assert rows(status.document(dbfile, now=NOW), "Running now")[0]["title"] == "Idle"


def test_next_runs_for_the_scheduled_jobs_and_the_sources(dbfile):
    run(dbfile, "process", 20, 19)
    run(dbfile, "backup", 60 * 8, 60 * 8 - 1)
    run(dbfile, "source:eurodesk", 130, 129, count=463, new=12)
    run(dbfile, "source:eurodesk", 10, 9, count=463, new=0)     # runs every 2 hours
    run(dbfile, "source:sirop_search", 60, 59, ok=0, error="the solver\n did not answer")
    got = {r["title"]: r for r in rows(status.document(dbfile, now=NOW), "Next runs")}
    assert list(got)[:3] == ["Process", "Train", "Backup"]
    assert got["Process"]["value"] == "due"                     # every 15 minutes, the last one 20 ago
    assert re.fullmatch(r"in \d+ h", got["Backup"]["value"])      # 04:00, in the worker's time zone
    assert got["Train"]["subtitle"] == "not run yet" and got["Train"]["value"].startswith("in ")   # Sunday 03:00
    assert got["eurodesk"]["subtitle"] == "9 min ago"
    assert got["eurodesk"]["value"] == "in 2 h"                  # started 10 minutes ago, every 2 hours: 110 minutes left
    assert got["sirop_search"]["subtitle"] == "59 min ago, failed: the solver did not answer"
    assert (got["sirop_search"]["badge"], got["sirop_search"]["tone"]) == ("failed", "danger")
    assert got["sirop_search"]["value"] == ""                    # one run: its spacing is not known yet


def test_an_adaptive_sources_own_interval_is_used(dbfile):
    run(dbfile, "source:auto", 30, 29, new=1)
    db = sqlite3.connect(dbfile)
    db.execute("INSERT INTO meta VALUES ('interval:auto', '21600')")   # six hours, in seconds
    db.commit()
    db.close()
    got = {r["title"]: r for r in rows(status.document(dbfile, now=NOW), "Next runs")}
    assert got["auto"]["value"] == "in 6 h"
    assert got["auto"]["subtitle"] == "29 min ago, 1 new"


def test_counts_and_a_worker_that_has_gone_quiet(dbfile):
    db = sqlite3.connect(dbfile)
    db.executemany("INSERT INTO items VALUES (?)", [(str(i),) for i in range(4812)])
    db.commit()
    db.close()
    run(dbfile, "source:a", 60 * 3, 60 * 3 - 1, new=30)
    run(dbfile, "source:b", 60 * 30, 60 * 30 - 1, new=900)   # more than a day ago: not "new in 24 hours"
    run(dbfile, "source:c", 60 * 3, 60 * 3 - 1, ok=0, error="boom")
    counts = {r["title"]: r for r in rows(status.document(dbfile, now=NOW), "Counts")}
    assert counts["Items stored"]["value"] == "4 812"
    assert counts["New in 24 hours"]["value"] == "30"
    assert (counts["Sources with errors"]["value"], counts["Sources with errors"]["tone"]) == ("1", "warning")
    assert counts["Worker"]["value"] == "quiet for 3 h" and counts["Worker"]["tone"] == "warning"


def test_the_jobs_of_the_config_change_the_schedule(dbfile, tmp_path):
    cfg = tmp_path / "pipeline.yaml"
    cfg.write_text("jobs:\n  process: 1h\n")
    run(dbfile, "process", 20, 19)
    got = {r["title"]: r for r in rows(status.document(dbfile, cfg, now=NOW), "Next runs")}
    assert got["Process"]["value"] == "in 40 min"                # hourly, the last one began 20 minutes ago
    assert status.schedules({"process": "1h", "bogus": "2h"}) == {**status.schedules(None), "process": "1h"}


def test_no_database_yet_is_a_page_not_an_error(tmp_path):
    doc = status.document(tmp_path / "missing.db", now=NOW)
    assert rows(doc, "Waiting")[0]["title"] == "the database is not there yet"
    (tmp_path / "empty.db").write_bytes(b"")   # the worker has not made its tables
    assert rows(status.document(tmp_path / "empty.db", now=NOW), "Waiting")[0]["tone"] == "warning"


def test_it_only_reads(dbfile):
    db = status.connect(dbfile)
    with pytest.raises(sqlite3.OperationalError):
        db.execute("INSERT INTO items VALUES ('x')")
    db.close()


def test_it_answers_over_http_in_hostds_contract(dbfile):
    run(dbfile, "process", 5, 4)
    server = ThreadingHTTPServer(("127.0.0.1", 0), status.handler(str(dbfile), None))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with urllib.request.urlopen(base + "/status", timeout=5) as res:
            doc = json.load(res)
        assert doc["title"] == "Opportunities" and doc["sections"] and set(doc["sections"][0]) == {"title", "rows"}
        for section in doc["sections"]:
            for row in section["rows"]:
                assert set(row) <= {"title", "subtitle", "value", "badge", "tone"}
                assert row.get("tone", "positive") in ("positive", "warning", "danger")
        with urllib.request.urlopen(base + "/healthz", timeout=5) as res:
            assert json.load(res) == {"status": "ok"}
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/nope", timeout=5)
        assert e.value.code == 404
    finally:
        server.shutdown()
