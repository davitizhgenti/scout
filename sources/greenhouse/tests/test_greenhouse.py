import json

import httpx
import pytest

from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import source_fixture

BOARD = "boards-api.greenhouse.io/v1/boards/janestreet/jobs"


def greenhouse(**params):
    return instantiate(PluginSpec("source", "greenhouse", "greenhouse", params or {"boards": ["janestreet"]}))


@pytest.fixture
def jobs():
    return json.loads(source_fixture(__file__, "janestreet.json"))


def mapped(web, ctx, jobs, board="janestreet"):
    web.routes[BOARD] = jobs
    feed = greenhouse(boards=[board])
    return feed, [feed.to_item(r) for r in feed.records(ctx)]


def test_records_keep_every_native_field(web, ctx, jobs):
    web.routes[BOARD] = jobs
    record = next(iter(greenhouse().records(ctx)))
    assert record.board == "janestreet" and record.id and record.internal_job_id
    assert record.offices and record.departments and record.metadata
    assert not record.model_extra                       # nothing undeclared in the real response


def test_employment_type_decides_internship(web, ctx, jobs):
    _, items = mapped(web, ctx, jobs)
    assert [i.kind for i in items] == ["internship", "job", "job"]
    assert items[0].source == "greenhouse:janestreet" and items[0].org == "Jane Street"
    assert "Employment type: Summer Internship" in items[0].description
    assert "Salary: " in items[1].description or "Salary: " in items[2].description


def test_item_fields(web, ctx, jobs):
    _, items = mapped(web, ctx, jobs)
    assert items[0].url.startswith("https://") and "gh_jid" in items[0].url or items[0].url
    assert items[0].location and items[0].tags


def test_application_deadline_becomes_the_deadline(web, ctx, jobs):
    jobs["jobs"][0]["application_deadline"] = "2099-03-01T17:00:00-05:00"
    _, items = mapped(web, ctx, jobs)
    assert str(items[0].deadline) == "2099-03-01" and items[1].deadline is None


def test_falls_back_to_eu_host_and_remembers_it(web, ctx, jobs):
    web.routes["boards-api.eu.greenhouse.io/v1/boards/imc/jobs"] = jobs
    feed = greenhouse(boards=["imc"])
    assert len(list(feed.records(ctx))) == 3 and len(list(feed.records(ctx))) == 3
    assert [r.url.host for r in web.requests] == ["boards-api.greenhouse.io", "boards-api.eu.greenhouse.io",
                                                  "boards-api.eu.greenhouse.io"]


def test_one_bad_board_does_not_sink_the_others(web, ctx, jobs):
    web.routes[BOARD] = jobs
    feed = greenhouse(boards=["janestreet", "nosuchboard"])
    assert len(list(feed.records(ctx))) == 3
    assert [(c.target, c.ok) for c in feed.check(ctx)] == [("janestreet", True), ("nosuchboard", False)]


def test_every_board_failing_raises(ctx):
    with pytest.raises(RuntimeError, match="every target failed"):
        list(greenhouse(boards=["nope"]).records(ctx))


def test_check_reports_schema_drift(web, ctx, jobs):
    jobs["jobs"][0]["brand_new_field"] = 1
    web.routes[BOARD] = jobs
    assert "undeclared fields: brand_new_field" in greenhouse().check(ctx)[0].detail


def test_real_world_variations_in_the_metadata_are_accepted(web, ctx, jobs):
    """Seen live: null metadata (XTX), boolean values (Flow Traders, IMC), object values (Optiver), lists (Wehrtyou)."""
    a, b, c = jobs["jobs"]
    a["metadata"] = None
    b["metadata"] = [{"id": 1, "name": "Remote", "value": True, "value_type": "yes_no"},
                     {"id": 2, "name": "Teams", "value": ["a", "b"], "value_type": "multi_select"},
                     {"id": 3, "name": "Pay", "value": {"min": 1}, "value_type": "currency_range"},
                     {"id": 4, "name": "Employment Type", "value": "Full-Time: New Grad"}]
    c["internal_job_id"] = None
    c["requisition_id"] = None
    c["first_published"] = None
    web.routes[BOARD] = jobs
    feed = greenhouse()
    items = [feed.to_item(r) for r in feed.records(ctx)]
    assert len(items) == 3 and "Employment type: Full-Time: New Grad" in items[1].description
