import json

import pytest

from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import source_fixture


def github(**params):
    return instantiate(PluginSpec("source", "simplify_internships", "github_json", params))


@pytest.fixture
def listings():
    return json.loads(source_fixture(__file__, "listings.json"))


def run(web, ctx, listings, **params):
    web.routes["raw.githubusercontent.com"] = listings
    feed = github(**params)
    return feed, list(feed.records(ctx))


def test_keeps_only_active_quant_listings(web, ctx, listings):
    _, records = run(web, ctx, listings)
    assert records and all(r.category == "Quant" and r.active for r in records)
    assert len(records) == 2                  # the fixture also holds a closed Quant and a non-Quant listing
    assert not any(r.model_extra for r in records)


def test_category_filter_and_closed_listings(web, ctx, listings):
    assert len(run(web, ctx, listings, categories=[])[1]) == 2          # every active listing, still no closed ones
    assert run(web, ctx, listings, categories=["AI/ML/Data"])[1] == []   # the only AI/ML listing is closed


def test_degrees_become_levels(web, ctx, listings):
    feed, records = run(web, ctx, listings)
    assert feed.to_item(records[0]).level == ["bachelor"]
    assert feed.to_item(records[1]).level == ["bachelor", "master", "phd"]


@pytest.mark.parametrize("sponsorship, expected", [
    ("Does Not Offer Sponsorship", {"no_sponsorship": True}),
    ("U.S. Citizenship is Required", {"citizenship": "US"}),
    ("Offers Sponsorship", {}), ("Other", {}), (None, {}),
])
def test_sponsorship_becomes_eligibility(web, ctx, listings, sponsorship, expected):
    feed, records = run(web, ctx, listings)
    records[0].sponsorship = sponsorship
    assert feed.to_item(records[0]).eligibility == expected


def test_item_fields(web, ctx, listings):
    feed, records = run(web, ctx, listings)
    item = feed.to_item(records[0])
    assert item.kind == "internship" and item.org == records[0].company_name and item.tags == ["Quant"]
    assert "Terms: Summer 2026" in item.description and "Sponsorship:" in item.description
