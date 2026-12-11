"""APScheduler jobs: one per source, plus process, train and backup."""

from __future__ import annotations

import logging
import re
import signal
from datetime import timedelta

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from scout.core.pipeline import DEFAULT_EVERY, ConfigError, Pipeline, PluginSpec, feeds_signature

log = logging.getLogger("scout.scheduler")

_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_JOBS = {"process": "15m", "train": "sun 03:00", "backup": "04:00", "notify": "1h"}
WATCH_FEEDS_EVERY = 30        # seconds between looks for a feed edited in the page or in a file


def parse_interval(text: str) -> timedelta:
    """'90s', '15m', '6h', '1d' -> timedelta."""
    m = re.fullmatch(r"\s*(\d+)\s*([smhd])\s*", str(text))
    if not m:
        raise ConfigError(f"invalid interval {text!r}; use e.g. 15m, 6h, 1d")
    return timedelta(**{_UNITS[m.group(2)]: int(m.group(1))})


def parse_schedule(text: str) -> IntervalTrigger | CronTrigger:
    """An interval ('15m'), a daily time ('04:00') or a weekly time ('sun 03:00')."""
    m = re.fullmatch(r"\s*(?:(\w{3})\s+)?(\d{1,2}):(\d{2})\s*", str(text))
    if m:
        day, hour, minute = m.group(1), int(m.group(2)), int(m.group(3))
        if day and day.lower() not in _DAYS:
            raise ConfigError(f"invalid weekday in schedule {text!r}")
        return CronTrigger(day_of_week=day.lower() if day else "*", hour=hour, minute=minute)
    return IntervalTrigger(seconds=parse_interval(text).total_seconds())


def _interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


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
    def __init__(self, pipeline: Pipeline, scheduler: BlockingScheduler | None = None):
        self.pipeline = pipeline
        self.scheduler = scheduler or BlockingScheduler()
        self.adaptive: dict[str, AdaptiveInterval] = {}
        self._feeds_seen = feeds_signature(pipeline.config)

    def setup(self) -> None:
        store = self.pipeline.store
        store.set_meta("device", self.pipeline.device)
        for name, (spec, _) in self.pipeline.sources.items():
            self.scheduler.add_job(self.collect, self._source_trigger(name, spec), args=[name],
                                   id=f"source:{name}", max_instances=1, coalesce=True,
                                   misfire_grace_time=3600)
        jobs = {**DEFAULT_JOBS, **self.pipeline.config.jobs}
        unknown = set(jobs) - set(DEFAULT_JOBS)
        if unknown:
            raise ConfigError(f"unknown jobs: {', '.join(sorted(unknown))}")
        for job, schedule in jobs.items():
            self.scheduler.add_job(getattr(self, job), parse_schedule(schedule), id=job,
                                   max_instances=1, coalesce=True, misfire_grace_time=3600)

        self.scheduler.add_job(self.watch_feeds, IntervalTrigger(seconds=WATCH_FEEDS_EVERY), id="watch_feeds",
                               max_instances=1, coalesce=True)

    def watch_feeds(self) -> None:
        """A feed was added, edited or removed (in the page or in a file): bring the feeds up to date now instead of at the
        next processing run. The definition's fingerprint decides which feeds start over."""
        seen = feeds_signature(self.pipeline.config)
        if seen == self._feeds_seen:
            return
        self._feeds_seen = seen
        try:
            log.info("feeds changed: %s", self.pipeline.process_feeds())
        except Exception:
            log.exception("updating the feeds failed")

    def _source_trigger(self, name: str, spec: PluginSpec) -> IntervalTrigger:
        manifest = getattr(self.pipeline.sources[name][1], "manifest", None)
        every = spec.every or (manifest.default_every if manifest else None) or DEFAULT_EVERY
        if every != "auto":
            return IntervalTrigger(seconds=parse_interval(every).total_seconds())
        saved = self.pipeline.store.get_meta(f"interval:{name}")
        adaptive = AdaptiveInterval(parse_interval(spec.min or "1h"), parse_interval(spec.max or "24h"),
                                    timedelta(seconds=saved) if saved else None)
        self.adaptive[name] = adaptive
        return IntervalTrigger(seconds=adaptive.current.total_seconds())

    def collect(self, name: str) -> None:
        try:
            result = self.pipeline.collect(name)
        except Exception:
            log.exception("source %s failed", name)
            new = 0
        else:
            log.info("source %s: %d items, %d new", name, len(result.items), result.new)
            new = result.new
        if name in self.adaptive:
            interval = self.adaptive[name].update(new)
            self.pipeline.store.set_meta(f"interval:{name}", interval.total_seconds())
            self.scheduler.reschedule_job(f"source:{name}",
                                          trigger=IntervalTrigger(seconds=interval.total_seconds()))

    def process(self) -> None:
        try:
            log.info("process: %d items saved", self.pipeline.process())
        except Exception:
            log.exception("process job failed")

    def train(self) -> None:
        try:
            log.info("train: %s", self.pipeline.train())
        except Exception:
            log.exception("train job failed")

    def backup(self) -> None:
        try:
            log.info("backup written to %s", self.pipeline.backup())
        except Exception:
            log.exception("backup job failed")

    def notify(self) -> None:
        try:
            sent = self.pipeline.notify()
            if sent:
                log.info("notify: %d deadline reminders sent", sent)
        except Exception:
            log.exception("notify job failed")

    def run_forever(self) -> None:
        self.setup()
        # Collect anything never collected, then process, before waiting for the timers.
        for name in self.pipeline.sources:
            if self.pipeline.store.last_success(f"source:{name}") is None:
                self.collect(name)
        self.process()
        log.info("worker started on %s with %d sources", self.pipeline.device, len(self.pipeline.sources))
        # `docker stop` sends SIGTERM: leave the loop as cleanly as on Ctrl-C.
        signal.signal(signal.SIGTERM, _interrupt)
        try:
            self.scheduler.start()
        except (KeyboardInterrupt, SystemExit):
            log.info("worker stopping")
