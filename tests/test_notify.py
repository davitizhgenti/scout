"""Interruptions are rare on purpose: only a deadline on something you saved, a week, two days and on the day."""

import httpx
import pytest

from scout.core import notify
from scout.core.pipeline import Config, Pipeline
from scout.core.store import FeedItemRow
from scout.testing import PIPELINE_YAML, TODAY, FakeWeb, make_http, make_item, write_project


@pytest.fixture
def setup(tmp_path, store):
    web = FakeWeb()
    sent = []
    web.routes["ntfy.sh/scout-test"] = lambda request: sent.append(request.headers["Title"]) or httpx.Response(200)
    yaml = PIPELINE_YAML + "notifiers:\n  - use: ntfy\n    topic: scout-test\n"
    pipeline = Pipeline(Config.load(write_project(tmp_path, yaml), data_dir=tmp_path / "data"), store,
                        http=make_http(web), device="cpu")
    pipeline.sync_feeds()
    return pipeline, store, sent


def save(store, title, days, status="saved"):
    item = make_item(title, days=days)
    store.save_items([item])
    store.save_feed_items("me", [FeedItemRow(item.id, "eligible", score=0.5)])
    store.add_label(item.id, status, feed="me")
    return item


def test_only_saved_items_close_to_their_deadline(setup):
    pipeline, store, sent = setup
    save(store, "Soon", 2)
    save(store, "Later", 20)
    save(store, "Not saved", 1, status="dismissed")
    assert [d.item.title for d in notify.due(store, ["me"], TODAY)] == ["Soon"]


@pytest.mark.parametrize("days, key", [(7, "deadline:7"), (5, "deadline:7"), (2, "deadline:2"), (1, "deadline:2"),
                                       (0, "deadline:0")])
def test_each_reminder_has_its_moment(setup, days, key):
    _, store, _ = setup
    save(store, "X", days)
    assert notify.due(store, ["me"], TODAY)[0].key == key


def test_a_reminder_is_sent_once(setup):
    pipeline, store, sent = setup
    save(store, "Zurich fellowship", 2)
    assert pipeline.notify(TODAY) == 1 and pipeline.notify(TODAY) == 0
    assert len(sent) == 1 and store.runs("notify")[0]["ok"] == 1


def test_a_failed_delivery_is_tried_again_next_time(setup):
    pipeline, store, sent = setup
    save(store, "Zurich fellowship", 2)
    def offline(notice, ctx):
        raise RuntimeError("offline")
    for notifier in pipeline.notifiers.values():
        notifier.send = offline
    assert pipeline.notify(TODAY) == 0 and store.runs("notify")[0]["ok"] == 0
    assert notify.due(store, ["me"], TODAY)                                   # still owed
