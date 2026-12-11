from datetime import datetime, time, timedelta, timezone

import pytest

from scout.core.feeds import Personal
from scout.core.pipeline import Config, ConfigError, Pipeline
from scout.core.scheduler import AdaptiveInterval, Schedule, Worker, parse_interval, parse_schedule
from scout.testing import make_http, write_project

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)          # a Wednesday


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
    assert parse_schedule("15m") == Schedule(interval=timedelta(minutes=15))
    assert parse_schedule("sun 03:00") == Schedule(at=time(3, 0), weekday=6)
    assert parse_schedule("04:00") == Schedule(at=time(4, 0))
    for bad in ("funday 03:00", "25:00"):
        with pytest.raises(ConfigError):
            parse_schedule(bad)


def test_an_interval_is_due_once_it_has_passed():
    every = Schedule(interval=timedelta(hours=1))
    assert every.due(None, NOW)
    assert not every.due(NOW - timedelta(minutes=30), NOW) and every.due(NOW - timedelta(minutes=60), NOW)
    assert every.next_at(NOW - timedelta(minutes=30), NOW) == NOW + timedelta(minutes=30)


def test_a_daily_job_is_due_when_its_time_has_come_round_since_it_last_ran():
    daily = Schedule(at=NOW.astimezone().time().replace(second=0, microsecond=0))       # due at exactly NOW, local
    assert daily.due(NOW - timedelta(hours=1), NOW) and not daily.due(NOW, NOW)
    assert daily.next_at(NOW, NOW) == daily.last_slot(NOW) + timedelta(days=1)


def test_a_weekly_job_waits_for_its_day():
    local = NOW.astimezone()
    weekly = Schedule(at=local.time().replace(second=0, microsecond=0), weekday=(local.weekday() + 1) % 7)
    assert not weekly.due(NOW - timedelta(days=1), NOW)                  # its day is tomorrow
    assert weekly.due(NOW - timedelta(days=7), NOW)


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
    return Worker(Pipeline(config, store, http=make_http(fake_sources), device="cpu"))


def test_on_a_fresh_install_everything_is_due(worker):
    assert set(worker.due()) == {"source:recurring", "source:greenhouse", "source:remotive", "process", "train",
                                 "backup"}


def test_a_pass_runs_what_is_due_and_then_nothing_is(worker, store):
    ran = worker.run_due()
    assert {"source:recurring", "source:greenhouse", "source:remotive", "process", "backup"} <= set(ran)
    assert store.count_items() > 0
    assert worker.run_due() == []                                   # everything ran moments ago
    assert worker.next_due() > datetime.now(timezone.utc)


def test_a_failing_source_waits_its_interval_like_the_others(worker, store, monkeypatch):
    monkeypatch.setattr(worker.pipeline, "collect", lambda name: 1 / 0)
    worker.collect("greenhouse")                                    # logged, not raised
    store.finish_run(store.start_run("source:greenhouse"), ok=False, error="boom")
    assert "source:greenhouse" not in worker.due()


def test_two_passes_never_overlap(worker):
    with worker._lock() as first:
        with worker._lock() as second:
            assert first and not second
        assert worker.run_due() == []                               # skipped while another pass holds the lock


def test_every_source_can_be_forced(worker, store):
    worker.run_due()
    assert set(worker.run_due(every_source=True)) >= {"source:recurring", "source:greenhouse", "source:remotive"}


def test_an_adaptive_source_learns_its_interval(worker, store):
    worker.collect("remotive")                                     # first run: new items -> shorter interval
    assert store.get_meta("interval:remotive") == timedelta(hours=4).total_seconds()
    worker.collect("remotive")                                     # nothing new -> longer
    assert store.get_meta("interval:remotive") == timedelta(hours=6).total_seconds()
    spec = worker.pipeline.sources["remotive"][0]
    assert worker.source_schedule("remotive", spec).interval == timedelta(hours=6)


def test_unknown_job_rejected(tmp_path, store):
    config = Config.load(write_project(tmp_path, "jobs:\n  dance: 1h\n"), data_dir=tmp_path / "data")
    with pytest.raises(ConfigError, match="unknown jobs"):
        Worker(Pipeline(config, store, device="cpu"))


def test_the_worker_stops_when_asked(worker):
    thread = worker.start_in_background()
    worker.stop()
    thread.join(10)
    assert not thread.is_alive()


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




def test_a_source_that_needs_flaresolverr_waits_for_one(worker, monkeypatch):
    spec, plugin = worker.pipeline.sources["greenhouse"]
    monkeypatch.setattr(type(plugin), "manifest", type(plugin).manifest.model_copy(update={"requires_solver": True}))
    worker.pipeline.config.solver = None
    assert "source:greenhouse" not in worker.due() and "source:greenhouse" not in worker.run_due(every_source=True)
    worker.pipeline.config.solver = "http://localhost:8191/v1"
    assert "source:greenhouse" in worker.due()
