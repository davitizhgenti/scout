import json
from datetime import date

import pytest

from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import source_fixture


def clist(**params):
    return instantiate(PluginSpec("source", "clist", "clist", params))


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("CLIST_USERNAME", "u")
    monkeypatch.setenv("CLIST_API_KEY", "k")


def test_filters_to_wanted_resources_and_authenticates(web, ctx, env):
    web.routes["clist.by/api/v4/contest"] = json.loads(source_fixture(__file__, "contests.json"))
    feed = clist(resources=["atcoder.jp"])
    records = list(feed.records(ctx))
    assert [r.event for r in records] == ["AtCoder Beginner Contest 999"]
    assert web.requests[0].headers["authorization"] == "ApiKey u:k"
    item = feed.to_item(records[0])
    assert item.deadline == item.starts == date(2099, 3, 1) and item.source == "clist:atcoder.jp"


def test_needs_credentials(ctx, monkeypatch):
    monkeypatch.delenv("CLIST_USERNAME", raising=False)
    with pytest.raises(RuntimeError, match="every target failed"):
        list(clist().records(ctx))
    assert "CLIST_USERNAME" in clist().check(ctx)[0].detail
