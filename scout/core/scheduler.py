"""What runs when: a plain loop over the run history, no scheduler library.

Every job is due or not, judged from when it last ran (the `runs` table): a source when its interval has passed, a
daily or weekly job when its time has come round since its last run. One pass runs what is due (`scout fetch`, the
command a systemd timer or cron calls); the worker repeats passes and sleeps until the next is due (`scout run`, or
`scout serve --worker` for one process that does everything). A file lock keeps two passes from overlapping.
"""

from __future__ import annotations

import logging
import re
import signal
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Iterator

from scout.core.item import utcnow
from scout.core.pipeline import DEFAULT_EVERY, ConfigError, Pipeline, PluginSpec, feeds_signature

log = logging.getLogger("scout.scheduler")

_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_JOBS = {"process": "15m", "train": "sun 03:00", "backup": "04:00", "notify": "1h"}
WATCH_FEEDS_EVERY = timedelta(seconds=30)   # how often the worker looks for an edited feed or profile


def parse_interval(text: str) -> timedelta:
    """'90s', '15m', '6h', '1d' -> timedelta."""
    m = re.fullmatch(r"\s*(\d+)\s*([smhd])\s*", str(text))
    if not m:
        raise ConfigError(f"invalid interval {text!r}; use e.g. 15m, 6h, 1d")
    return timedelta(**{_UNITS[m.group(2)]: int(m.group(1))})


@dataclass(frozen=True)
class Schedule:
    """Every `interval`, or daily at `at` (local time), or weekly on `weekday` (0 = Monday) at `at`."""

    interval: timedelta | None = None
    at: time | None = None
    weekday: int | None = None

    def last_slot(self, now: datetime) -> datetime:
        """The most recent moment at or before `now` this daily or weekly job should have run."""
        local = now.astimezone()
        slot = local.replace(hour=self.at.hour, minute=self.at.minute, second=0, microsecond=0)
        if self.weekday is None:
            return slot if slot <= local else slot - timedelta(days=1)
        slot -= timedelta(days=(slot.weekday() - self.weekday) % 7)
        return slot if slot <= local else slot - timedelta(days=7)

    def due(self, last: datetime | None, now: datetime) -> bool:
        if last is None:
            return True
        if self.interval is not None:
            return now - last >= self.interval
        return last < self.last_slot(now)

    def next_at(self, last: datetime | None, now: datetime) -> datetime:
        """When it is next due (now if it already is)."""
        if self.due(last, now):
            return now
        if self.interval is not None:
            return last + self.interval
        return self.last_slot(now) + timedelta(days=7 if self.weekday is not None else 1)


def parse_schedule(text: str) -> Schedule:
    """An interval ('15m'), a daily time ('04:00') or a weekly time ('sun 03:00')."""
    m = re.fullmatch(r"\s*(?:(\w{3})\s+)?(\d{1,2}):(\d{2})\s*", str(text))
    if m:
        day, hour, minute = m.group(1), int(m.group(2)), int(m.group(3))
        if day and day.lower() not in _DAYS:
            raise ConfigError(f"invalid weekday in schedule {text!r}")
        if hour > 23 or minute > 59:
            raise ConfigError(f"invalid time in schedule {text!r}")
        return Schedule(at=time(hour, minute), weekday=_DAYS.index(day.lower()) if day else None)
    return Schedule(interval=parse_interval(text))


class AdaptiveInterval:
    """`every: auto`: shorten the interval after runs that found something new,
    lengthen it after runs that did not, always within [min, max]."""

    FACTOR = 1.5

    def __init__(self, low: timedelta, high: timedelta, current: timedelta | None = None):
        if low > high:
            raise ConfigError("adaptive polling needs min <= max")
        self.low, self.high = low, high
        self.current = current or min(max(timedelta(hours=6), low), high)

    def update(self, new_items: int) -> timedelta:
        scaled = self.current / self.FACTOR if new_items else self.current * self.FACTOR
        self.current = min(max(scaled, self.low), self.high)
        return self.current


class Worker:
    """Runs what is due. Every job's failure is logged and contained; the others still run."""

    def __init__(self, pipeline: Pipeline):
        self.pipeline = pipeline
        jobs = {**DEFAULT_JOBS, **pipeline.config.jobs}
        unknown = set(jobs) - set(DEFAULT_JOBS)
        if unknown:
            raise ConfigError(f"unknown jobs: {', '.join(sorted(unknown))}")
        self.jobs = {name: parse_schedule(text) for name, text in jobs.items()}
        self._feeds_seen = feeds_signature(pipeline.config)
        self._stop = threading.Event()

    # -- when -----------------------------------------------------------------------------------------

    def source_schedule(self, name: str, spec: PluginSpec) -> Schedule:
        manifest = getattr(self.pipeline.sources[name][1], "manifest", None)
        every = spec.every or (manifest.default_every if manifest else None) or DEFAULT_EVERY
        if every != "auto":
            return Schedule(interval=parse_interval(every))
        return Schedule(interval=self._adaptive(name, spec).current)

    def _adaptive(self, name: str, spec: PluginSpec) -> AdaptiveInterval:
        saved = self.pipeline.store.get_meta(f"interval:{name}")
        return AdaptiveInterval(parse_interval(spec.min or "1h"), parse_interval(spec.max or "24h"),
                                timedelta(seconds=saved) if saved else None)

    def schedules(self) -> dict[str, Schedule]:
        """Every job by its run name: source:<name> for each source, then process, train, backup and (with a notifier
        configured) notify."""
        out = {f"source:{name}": self.source_schedule(name, spec) for name, (spec, _) in self.pipeline.sources.items()
               if self.runnable(name)}
        jobs = {k: v for k, v in self.jobs.items() if k != "notify" or self.pipeline.notifiers}   # nothing to notify through
        return {**out, **jobs}

    def runnable(self, name: str) -> bool:
        """A source that needs FlareSolverr only runs when one is configured (`solver:` or $SCOUT_SOLVER)."""
        manifest = getattr(self.pipeline.sources[name][1], "manifest", None)
        return not (getattr(manifest, "requires_solver", False) and not self.pipeline.config.solver)

    def due(self, now: datetime | None = None) -> list[str]:
        now = now or utcnow()
        store = self.pipeline.store
        return [job for job, schedule in self.schedules().items() if schedule.due(store.last_started(job), now)]

    def next_due(self, now: datetime | None = None) -> datetime:
        now = now or utcnow()
        store = self.pipeline.store
        return min(schedule.next_at(store.last_started(job), now) for job, schedule in self.schedules().items())

    # -- what -----------------------------------------------------------------------------------------

    def run_due(self, now: datetime | None = None, every_source: bool = False) -> list[str]:
        """One pass: the sources that are due (or all), then processing if anything came in or it is due, then the
        daily and weekly jobs that are due. Returns what ran. Skipped if another pass holds the lock."""
        with self._lock() as held:
            if not held:
                log.info("another pass is running; skipped")
                return []
            due = self.due(now)
            ran: list[str] = []
            new = 0
            for name in self.pipeline.sources:
                if every_source and not self.runnable(name):
                    log.info("source %s skipped: it needs FlareSolverr (set `solver:` or $SCOUT_SOLVER)", name)
                elif every_source or f"source:{name}" in due:
                    new += self.collect(name)
                    ran.append(f"source:{name}")
            if new or "process" in due or ran:
                self._contained("process", self.pipeline.process)
                ran.append("process")
            for job in ("train", "backup", "notify"):
                if job in due:
                    self._contained(job, getattr(self.pipeline, job))
                    ran.append(job)
            return ran

    def collect(self, name: str) -> int:
        """Fetch one source; returns how many records were new. Adaptive sources learn their next interval."""
        try:
            result = self.pipeline.collect(name)
            log.info("source %s: %d items, %d new", name, len(result.items), result.new)
            new = result.new
        except Exception as exc:
            log.warning("source %s failed: %s", name, exc)        # one line; -v shows where
            log.debug("source %s failed", name, exc_info=True)
            new = 0
        spec = self.pipeline.sources.get(name, (None,))[0]
        if spec is not None and spec.every == "auto":
            interval = self._adaptive(name, spec).update(new)
            self.pipeline.store.set_meta(f"interval:{name}", interval.total_seconds())
        return new

    def watch_feeds(self) -> None:
        """A feed or profile was added, edited or removed: bring the feeds up to date now instead of at the next
        processing run. The definition's fingerprint decides which feeds start over."""
        seen = feeds_signature(self.pipeline.config)
        if seen == self._feeds_seen:
            return
        self._feeds_seen = seen
        self._contained("feeds", self.pipeline.process_feeds)

    @staticmethod
    def _contained(job: str, call) -> None:
        try:
            result = call()
            log.info("%s: %s", job, result)
        except Exception:
            log.exception("%s failed", job)

    @contextmanager
    def _lock(self) -> Iterator[bool]:
        """An exclusive lock on data/fetch.lock, so a timer firing during a long pass does not start a second one."""
        path = Path(self.pipeline.config.data_dir) / "fetch.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w") as fh:
            try:
                import fcntl
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            except ImportError:                     # Windows: no flock; passes there are not run by two timers
                pass
            yield True

    # -- forever --------------------------------------------------------------------------------------

    def run_forever(self) -> None:
        """Pass after pass until stopped (Ctrl-C, SIGTERM or stop()), sleeping until something is due and looking for
        edited feeds every 30 seconds meanwhile."""
        self.pipeline.store.set_meta("device", self.pipeline.device)
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, lambda *_: self.stop())
        log.info("worker started on %s with %d sources", self.pipeline.device, len(self.pipeline.sources))
        try:
            while not self._stop.is_set():
                self.run_due()
                self.watch_feeds()
                wait = (self.next_due() - utcnow()).total_seconds()
                self._stop.wait(max(1.0, min(wait, WATCH_FEEDS_EVERY.total_seconds())))
        except KeyboardInterrupt:
            pass
        log.info("worker stopping")

    def stop(self) -> None:
        self._stop.set()

    def start_in_background(self) -> threading.Thread:
        thread = threading.Thread(target=self.run_forever, name="scout-worker", daemon=True)
        thread.start()
        return thread

