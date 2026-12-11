from datetime import timedelta

import pytest

from scout.core.feeds import Personal
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from scout.testing import make_http, write_project
from scout.core.pipeline import Config, ConfigError, Pipeline
from scout.core.scheduler import AdaptiveInterval, Worker, parse_interval, parse_schedule


@pytest.mark.parametrize("text, expected", [
    ("90s", timedelta(seconds=90)), ("15m", timedelta(minutes=15)), ("6h", timedelta(hours=6)),
    ("1d", timedelta(days=1)), (" 12 h ", timedelta(hours=12)),
])
def test_parse_interval(text, expected):
    assert parse_interval(text) == expected


@pytest.mark.parametrize("bad", ["6", "h", "1w", "auto", ""])
def test_parse_interval_rejects(bad):
    with pytest.raises(ConfigError):
        parse_interval(bad)


def test_parse_schedule():
    assert isinstance(parse_schedule("15m"), IntervalTrigger)
    weekly = parse_schedule("sun 03:00")
    assert isinstance(weekly, CronTrigger) and "day_of_week='sun'" in str(weekly) and "hour='3'" in str(weekly)
    assert "day_of_week='*'" in str(parse_schedule("04:00"))
    with pytest.raises(ConfigError):
        parse_schedule("funday 03:00")


def test_adaptive_interval_moves_within_bounds():
    a = AdaptiveInterval(timedelta(hours=1), timedelta(hours=12))
    assert a.current == timedelta(hours=6)
    assert a.update(new_items=3) == timedelta(hours=4)
    for _ in range(10):
        a.update(new_items=1)
    assert a.current == timedelta(hours=1)
    for _ in range(10):
        a.update(new_items=0)
    assert a.current == timedelta(hours=12)
    with pytest.raises(ConfigError):
        AdaptiveInterval(timedelta(hours=2), timedelta(hours=1))


@pytest.fixture
def worker(tmp_path, fake_sources, store):
    config = Config.load(write_project(tmp_path), data_dir=tmp_path / "data")
    pipeline = Pipeline(config, store, http=make_http(fake_sources), device="cpu")
    w = Worker(pipeline, scheduler=BackgroundScheduler())
    w.setup()
    return w


def test_setup_registers_every_job(worker, store):
    ids = {job.id for job in worker.scheduler.get_jobs()}
    assert ids == {"source:recurring", "source:greenhouse", "source:remotive", "process", "train", "backup", "notify", "watch_feeds"}
    assert store.get_meta("device") == "cpu"


class TestWatchingFeeds:
    def test_nothing_changed_nothing_runs(self, worker, store, monkeypatch):
        ran = []
        monkeypatch.setattr(worker.pipeline, "process_feeds", lambda *a, **k: ran.append(1) or {})
        worker.watch_feeds()
        assert ran == []

    def test_a_feed_made_in_the_page_is_picked_up_without_waiting_for_the_next_process_run(self, worker, store, monkeypatch):
        ran = []
        monkeypatch.setattr(worker.pipeline, "process_feeds", lambda *a, **k: ran.append(1) or {})
        Personal(worker.pipeline.config.personal_dir).write("feed", "mine", {"title": "Mine"})
        worker.watch_feeds()
        worker.watch_feeds()                 # the second look sees nothing new
        assert ran == [1]

    def test_a_changed_file_is_picked_up_too(self, worker, store, monkeypatch):
        ran = []
        monkeypatch.setattr(worker.pipeline, "process_feeds", lambda *a, **k: ran.append(1) or {})
        feeds = worker.pipeline.config.feeds_dir
        feeds.mkdir(parents=True, exist_ok=True)
        (feeds / "new.yaml").write_text("title: New\n")
        worker.watch_feeds()
        assert ran == [1]

    def test_a_failing_update_does_not_stop_the_watcher(self, worker, store, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("no")
        monkeypatch.setattr(worker.pipeline, "process_feeds", boom)
        Personal(worker.pipeline.config.personal_dir).write("feed", "mine", {})
        worker.watch_feeds()                 # logged, not raised

    def test_processing_never_overlaps(self, worker):
        import threading
        order = []
        worker.pipeline._work.acquire()
        t = threading.Thread(target=lambda: (worker.pipeline.process_feeds(), order.append("feeds")))
        t.start()
        t.join(0.2)
        assert t.is_alive() and order == []          # waiting for the lock the "timer" holds
        worker.pipeline._work.release()
        t.join(5)
        assert order == ["feeds"]


def test_adaptive_source_reschedules_and_persists(worker, store):
    worker.scheduler.start(paused=True)
    try:
        worker.collect("remotive")                   # first run: 1 new item -> shorter interval
        assert store.get_meta("interval:remotive") == timedelta(hours=4).total_seconds()
        worker.collect("remotive")                   # nothing new -> longer
        assert store.get_meta("interval:remotive") == timedelta(hours=6).total_seconds()
        trigger = worker.scheduler.get_job("source:remotive").trigger
        assert trigger.interval == timedelta(hours=6)
    finally:
        worker.scheduler.shutdown(wait=False)


def test_job_failures_are_contained(worker, monkeypatch):
    monkeypatch.setattr(worker.pipeline, "process", lambda: 1 / 0)
    worker.process()                                 # logged, not raised
    worker.collect("nonexistent")


def test_unknown_job_rejected(tmp_path, store):
    yaml_text = "jobs:\n  dance: 1h\n"
    config = Config.load(write_project(tmp_path, yaml_text), data_dir=tmp_path / "data")
    with pytest.raises(ConfigError, match="unknown jobs"):
        Worker(Pipeline(config, store, device="cpu"), scheduler=BackgroundScheduler()).setup()
