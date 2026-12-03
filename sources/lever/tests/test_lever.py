import json

import pytest

from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import source_fixture


def lever(**params):
    return instantiate(PluginSpec("source", "lever", "lever", {"companies": ["leverdemo"], **params}))


@pytest.fixture
def feed(web, ctx):
    web.routes["api.lever.co/v0/postings/leverdemo"] = json.loads(source_fixture(__file__, "leverdemo.json"))
    f = lever()
    return f, list(f.records(ctx))


def test_native_record_is_complete(feed):
    _, records = feed
    r = records[0]
    assert r.company == "leverdemo" and r.id and r.hostedUrl and r.applyUrl and r.createdAt
    assert r.categories.location and r.salaryRange.min and r.lists
    assert not any(x.model_extra for x in records)


def test_mapping(feed):
    f, records = feed
    item = f.to_item(records[0])
    assert item.source == "lever:leverdemo" and item.org == "leverdemo" and item.kind == "job"
    assert item.country == "US" and item.remote is None            # hybrid is neither remote nor onsite
    assert "Salary: 85000 to 175000 USD (per-year-salary)" in item.description
    assert "Skill Set:" in item.description and item.tags[0] == "Regular Full Time (Salary)"


def test_intern_commitment_is_an_internship(feed):
    f, records = feed
    records[0].categories.commitment = "Intern"
    assert f.to_item(records[0]).kind == "internship"


def test_remote_and_onsite_flags(feed):
    f, records = feed
    records[0].workplaceType = "remote"
    assert f.to_item(records[0]).remote is True
    records[0].workplaceType = "onsite"
    assert f.to_item(records[0]).remote is False


def test_eu_host(web, ctx):
    web.routes["api.eu.lever.co/v0/postings/acme"] = []
    assert lever(companies=["acme"], eu=True).check(ctx)[0].ok is False      # an empty board, but via the EU host
    assert web.requests[-1].url.host == "api.eu.lever.co"
