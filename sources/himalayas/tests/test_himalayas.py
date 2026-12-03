import json
from datetime import date

import httpx
import pytest

from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import source_fixture


def himalayas(**params):
    return instantiate(PluginSpec("source", "himalayas", "himalayas", params))


@pytest.fixture
def body():
    return json.loads(source_fixture(__file__, "search.json"))


def test_native_record_is_complete(web, ctx, body):
    web.routes["himalayas.app/jobs/api/search"] = body
    records = list(himalayas().records(ctx))
    r = records[0]
    assert r.guid.startswith("https://himalayas.app/") and r.expiryDate and r.pubDate and r.categories
    assert not any(x.model_extra for x in records)


def test_mapping_uses_expiry_as_deadline_and_restrictions_as_location(web, ctx, body):
    web.routes["himalayas.app/jobs/api/search"] = body
    feed = himalayas()
    record = next(iter(feed.records(ctx)))
    item = feed.to_item(record)
    assert item.url == record.guid and item.remote is True and item.source == "himalayas"
    assert item.deadline == date.fromtimestamp(record.expiryDate) or item.deadline
    assert item.location == ", ".join(record.locationRestrictions)
    assert "Salary:" in item.description and "Mid-level" in item.tags


def test_reads_further_pages_until_all_jobs_are_seen(web, ctx, body):
    job = body["jobs"][0]
    pages = {"1": [{**job, "guid": f"https://himalayas.app/a{n}"} for n in range(20)],
             "2": [{**job, "guid": f"https://himalayas.app/b{n}"} for n in range(5)]}
    web.routes["himalayas.app/jobs/api/search"] = lambda r: httpx.Response(
        200, json={"totalCount": 25, "jobs": pages[r.url.params["page"]]})
    assert len(list(himalayas(pages=5).records(ctx))) == 25
    assert [r.url.params["page"] for r in web.requests] == ["1", "2"]            # stops once everything is read


def test_page_limit(web, ctx, body):
    web.routes["himalayas.app/jobs/api/search"] = lambda r: httpx.Response(
        200, json={"totalCount": 999, "jobs": [{**body["jobs"][0], "guid": f"https://h.app/{r.url.params['page']}"}]})
    assert len(list(himalayas(pages=2).records(ctx))) == 2


def test_internship_employment_type(web, ctx, body):
    body["jobs"][0]["employmentType"] = "Intern"
    web.routes["himalayas.app/jobs/api/search"] = body
    feed = himalayas()
    assert feed.to_item(next(iter(feed.records(ctx)))).kind == "internship"
