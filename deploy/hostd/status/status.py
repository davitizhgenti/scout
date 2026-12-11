"""What the Opportunity engine is doing, as hostd's menu shows it (hostd's status page contract).

A small server that exists only for hostd: it serves GET /status, a JSON document of titled sections of rows (see
"Status" in hostd's docs/apps.md), and hostd draws it in its own menu in its own theme. It knows nothing of the menu, and
the engine knows nothing of it: it only reads the engine's database, read-only, so the web page and the worker are
untouched.

    python status.py [--port 8481] [--db /data/scout.db]

The worker writes a row to `runs` when a job starts and finishes it when it ends, so a row with no end is running now. When
a source runs next is its last start plus the interval it keeps (the worker's own `interval:<name>` for adaptive sources,
else the spacing of its last two runs); process, train and backup follow the worker's schedule (scout's DEFAULT_JOBS and the
`jobs:` of pipeline.yaml).
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TITLE = "Scout"
ORPHAN_AFTER = timedelta(hours=3)    # a run with no end older than this is a crashed worker's, not running
QUIET_AFTER = timedelta(minutes=30)  # process runs every 15 minutes: nothing for this long is a worker that has stopped
JOB_NAMES = {"process": "Process", "train": "Train", "backup": "Backup"}
DOING = {"process": "Processing", "train": "Training the ranking", "backup": "Backing up"}


def parse(text: str | None) -> datetime | None:
    if not text:
        return None
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def span(delta: timedelta) -> str:
    """'40 s', '2 min', '3 h', '2 d'."""
    s = max(0, int(delta.total_seconds()))
    if s < 90:
        return f"{s} s"
    if s < 90 * 60:
        return f"{round(s / 60)} min"
    if s < 36 * 3600:
        return f"{round(s / 3600)} h"
    return f"{round(s / 86400)} d"


def clip(text: str, n: int = 90) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def doing(job: str) -> str:
    if job.startswith("source:"):
        return "Fetching " + job[len("source:"):]
    if job.startswith("feed:"):
        return "Updating " + job[len("feed:"):]
    return DOING.get(job, job)


def schedules(jobs: dict[str, str] | None) -> dict[str, str]:
    """The scheduled jobs and when they run: scout's defaults, as pipeline.yaml's `jobs:` changes them."""
    from scout.core.scheduler import DEFAULT_JOBS
    return {**DEFAULT_JOBS, **{k: str(v) for k, v in (jobs or {}).items() if k in DEFAULT_JOBS}}


def next_scheduled(text: str, now: datetime, last_start: datetime | None) -> datetime | None:
    """When a scheduled job runs next: an interval after its last start, a daily or weekly time at that time."""
    from scout.core.scheduler import parse_schedule
    try:
        schedule = parse_schedule(text)
    except Exception:   # a schedule the worker would refuse to start with: nothing to promise
        return None
    if schedule.interval is not None:
        return (last_start or now) + schedule.interval
    return schedule.next_at(last_start or now, now)      # never run: its next time slot


def when(at: datetime | None, now: datetime) -> str:
    if at is None:
        return ""
    return "due" if at <= now else "in " + span(at - now)


def connect(path: str | Path) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def meta(db: sqlite3.Connection, key: str):
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def build(db: sqlite3.Connection, now: datetime, jobs: dict[str, str] | None = None) -> dict:
    """The status document for the database as it is at `now`."""
    sections = []

    # Running now: runs started and not finished.
    running = [r for r in db.execute("SELECT job, started FROM runs WHERE finished IS NULL ORDER BY started")
               if (parse(r["started"]) or now) > now - ORPHAN_AFTER]
    rows = [{"title": doing(r["job"]), "subtitle": f"for {span(now - parse(r['started']))}", "badge": "running",
             "tone": "positive"} for r in running]
    sections.append({"title": "Running now", "rows": rows or [{"title": "Idle", "subtitle": "nothing is running"}]})

    # Next runs and last results: each scheduled job, then each source.
    last: dict[str, sqlite3.Row] = {}
    for r in db.execute("SELECT * FROM runs WHERE finished IS NOT NULL ORDER BY id"):
        last[r["job"]] = r
    starts: dict[str, list[datetime]] = {}
    for r in db.execute("SELECT job, started FROM runs WHERE finished IS NOT NULL ORDER BY id DESC"):
        got = starts.setdefault(r["job"], [])
        if len(got) < 2 and parse(r["started"]):
            got.append(parse(r["started"]))
    plan = schedules(jobs)
    rows = []

    def line(job: str, label: str, nxt: datetime | None) -> None:
        r = last.get(job)
        if r is None:
            rows.append({"title": label, "subtitle": "not run yet", "value": when(nxt, now)})
            return
        done = parse(r["finished"])
        age = span(now - done) if done else "?"
        if r["ok"]:
            detail = f"{age} ago" + (f", {r['new']} new" if job.startswith("source:") and r["new"] else "")
            rows.append({"title": label, "subtitle": detail, "value": when(nxt, now)})
        else:
            rows.append({"title": label, "subtitle": f"{age} ago, failed: {clip(r['error'] or 'no reason given')}",
                         "badge": "failed", "tone": "danger", "value": when(nxt, now)})

    for job in ("process", "train", "backup"):
        began = parse(last[job]["started"]) if job in last else None
        line(job, JOB_NAMES[job], next_scheduled(plan[job], now, began))
    for job in sorted(j for j in last if j.startswith("source:")):
        name = job[len("source:"):]
        every = meta(db, f"interval:{name}")
        if not every and len(starts.get(job, [])) == 2:
            every = (starts[job][0] - starts[job][1]).total_seconds()
        nxt = starts[job][0] + timedelta(seconds=every) if every and starts.get(job) else None
        line(job, name, nxt)
    sections.append({"title": "Next runs", "rows": rows})

    # Counts, and whether the worker is alive.
    items = db.execute("SELECT count(*) FROM items").fetchone()[0]
    new_day = db.execute("SELECT coalesce(sum(new), 0) FROM runs WHERE job LIKE 'source:%' AND finished >= ?",
                         ((now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ"),)).fetchone()[0]
    failing = [j for j, r in last.items() if j.startswith("source:") and not r["ok"]]
    seen = max((t for r in last.values() for t in (parse(r["finished"]),) if t), default=None)
    if running:
        seen = now
    if seen is None:
        worker = {"title": "Worker", "value": "no run yet", "tone": "warning"}
    elif now - seen > QUIET_AFTER:
        worker = {"title": "Worker", "subtitle": "has it stopped?", "value": f"quiet for {span(now - seen)}", "tone": "warning"}
    else:
        worker = {"title": "Worker", "value": "active", "tone": "positive"}
    rows = [worker,
            {"title": "Items stored", "value": f"{items:,}".replace(",", " ")},
            {"title": "New in 24 hours", "value": str(new_day)},
            {"title": "Sources with errors", "value": str(len(failing)), **({"tone": "warning"} if failing else {})}]
    sections.append({"title": "Counts", "rows": rows})
    return {"title": TITLE, "updated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "sections": sections}


def waiting(now: datetime, why: str) -> dict:
    return {"title": TITLE, "updated": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sections": [{"title": "Waiting", "rows": [{"title": why, "tone": "warning"}]}]}


def document(db_path: str | Path, config: str | Path | None = None, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    if not Path(db_path).exists():
        return waiting(now, "the database is not there yet")
    jobs = None
    try:
        import yaml
        jobs = (yaml.safe_load(Path(config).read_text()) or {}).get("jobs") if config else None
    except Exception:   # no readable config: the defaults
        jobs = None
    db = connect(db_path)
    try:
        return build(db, now, jobs)
    except sqlite3.OperationalError:
        return waiting(now, "the database is being set up")
    finally:
        db.close()


def handler(db_path: str, config: str | None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's name
            if self.path.split("?")[0] == "/healthz":
                self.reply(200, {"status": "ok"})
            elif self.path.split("?")[0] == "/status":
                try:
                    self.reply(200, document(db_path, config))
                except Exception as exc:   # never take the page down with a bad database
                    self.reply(503, {"error": clip(str(exc))})
            else:
                self.reply(404, {"error": "not found"})

        def reply(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args) -> None:   # quiet: hostd asks every few seconds
            pass
    return Handler


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=int(os.environ.get("STATUS_PORT", "8481")))
    p.add_argument("--db", default=os.path.join(os.environ.get("SCOUT_DATA", "/data"), "scout.db"))
    p.add_argument("--config", default=os.environ.get("SCOUT_CONFIG", "/config/pipeline.yaml"))
    a = p.parse_args(argv)
    server = ThreadingHTTPServer((a.host, a.port), handler(a.db, a.config))
    print(f"status page on {a.host}:{a.port} for {a.db}", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
