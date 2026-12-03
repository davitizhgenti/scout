import json

import pytest

from scout.core.pipeline import ConfigError, PluginSpec, instantiate
from scout.testing import source_fixture

MAP = {"title": "title", "org": "company_name", "url": "url", "description": "description",
       "location": "candidate_required_location", "tags": "tags"}


def json_api(**params):
    base = {"url": "https://example.test/api/jobs", "items": "jobs", "map": MAP}
    return instantiate(PluginSpec("source", "json_api", "remotive", {**base, **params}))


@pytest.fixture
def body():
    return json.loads(source_fixture(__file__, "jobs.json"))


def test_maps_fields_and_skips_incomplete_records(web, ctx, body):
    web.routes["example.test/api/jobs"] = body
    feed = json_api()
    records = list(feed.records(ctx))
    assert len(records) == 1 and records[0].data["company_name"] == "Remote Capital"      # the raw object is kept
    item = feed.to_item(records[0])
    assert item.source == "remotive" and item.org == "Remote Capital"
    assert item.tags == ["python", "sql"] and item.location == "Europe"


def test_kind_is_a_default_not_an_override(web, ctx, body):
    web.routes["example.test/api/jobs"] = body
    feed = json_api(kind="job")
    assert feed.to_item(next(iter(feed.records(ctx)))).kind == "job"
    body["jobs"][0]["category"] = "competition"
    web.routes["example.test/api/jobs"] = body
    feed = json_api(kind="job", map={**MAP, "kind": "category"})          # a mapped value beats the default hint
    assert feed.to_item(next(iter(feed.records(ctx)))).kind == "competition"


def test_items_path_must_be_a_list(web, ctx):
    web.routes["example.test/api/jobs"] = {"jobs": {"not": "a list"}}
    assert "not a list" in json_api().check(ctx)[0].detail


def test_map_validation():
    with pytest.raises(ConfigError, match="map must include"):
        json_api(map={"title": "t"})
    with pytest.raises(ConfigError, match="cannot map"):
        json_api(map={"title": "t", "url": "u", "salary": "s"})


def test_dig():
    import importlib
    dig = importlib.import_module("scout_plugins.connectors.json_api.reader").dig
    data = {"a": {"b": [{"c": 1}]}}
    assert dig(data, "a.b.0.c") == 1
    assert dig(data, "a.x.c") is None and dig(data, "a.b.5") is None and dig(data, "") is data
