import json

import pytest

from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import source_fixture


def ashby():
    return instantiate(PluginSpec("source", "ashby", "ashby", {"boards": ["ashby"]}))


@pytest.fixture
def feed(web, ctx):
    web.routes["api.ashbyhq.com/posting-api/job-board/ashby"] = json.loads(source_fixture(__file__, "ashby.json"))
    f = ashby()
    return f, list(f.records(ctx))


def test_unlisted_postings_are_skipped(feed):
    _, records = feed
    assert len(records) == 2 and all(r.isListed for r in records)       # the fixture has a third, unlisted job


def test_native_record_is_complete(feed):
    _, records = feed
    r = records[0]
    assert r.board == "ashby" and r.id and r.jobUrl and r.applyUrl and r.publishedAt
    assert r.secondaryLocations and r.address.postalAddress.addressCountry
    assert not any(x.model_extra for x in records)


def test_mapping(feed):
    f, records = feed
    item = f.to_item(records[0])
    assert item.source == "ashby:ashby" and item.kind == "job" and item.remote is True
    assert item.url == records[0].jobUrl and "Also open in:" in item.description
    assert "FullTime" in item.tags and "Engineering" in item.tags


def test_intern_employment_type(feed):
    f, records = feed
    records[0].employmentType = "Intern"
    assert f.to_item(records[0]).kind == "internship"
