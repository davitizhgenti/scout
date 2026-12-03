import json
from datetime import date

import pytest

from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import source_fixture


def codeforces():
    return instantiate(PluginSpec("source", "codeforces", "codeforces", {}))


@pytest.fixture
def body():
    return json.loads(source_fixture(__file__, "contest_list.json"))


def test_only_upcoming_contests_are_kept(web, ctx, body):
    web.routes["codeforces.com/api/contest.list"] = body
    records = list(codeforces().records(ctx))
    assert records and all(r.phase == "BEFORE" for r in records)
    assert len(records) == sum(1 for c in body["result"] if c["phase"] == "BEFORE")
    assert not any(r.model_extra for r in records)


def test_mapping(web, ctx, body):
    web.routes["codeforces.com/api/contest.list"] = body
    feed = codeforces()
    record = next(iter(feed.records(ctx)))
    item = feed.to_item(record)
    assert item.url == f"https://codeforces.com/contests/{record.id}" and item.kind == "competition"
    assert item.deadline == item.starts and isinstance(item.deadline, date)
    assert "lasts" in item.description and item.remote is True


def test_api_error(web, ctx):
    web.routes["codeforces.com/api/contest.list"] = {"status": "FAILED", "comment": "limit"}
    with pytest.raises(RuntimeError, match="every target failed"):
        list(codeforces().records(ctx))
    assert "limit" in codeforces().check(ctx)[0].detail
