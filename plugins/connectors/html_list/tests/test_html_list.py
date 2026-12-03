import httpx
import pytest

from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import FakeSolver, source_fixture

PAGE = "https://example.test/programmes"


def html_list(**params):
    base = dict(pages=[PAGE], item="div.result", title="h3 a", description="p.abstract", deadline="span.deadline")
    return instantiate(PluginSpec("source", "html_list", "example", {**base, **params}))


def test_direct(web, ctx):
    web.routes["example.test/programmes"] = source_fixture(__file__, "results_page.html")
    feed = html_list(kind="research", org="ETH")
    records = list(feed.records(ctx))
    assert [r.title for r in records] == ["Bachelor Thesis: Limit Order Book Modelling", "Summer Internship in Optimization"]
    assert records[0].link == "https://example.test/app/aaa-111" and records[0].page == PAGE      # relative link resolved
    items = [feed.to_item(r) for r in records]
    assert items[0].description.startswith("Probability") and str(items[0].deadline) == "2099-01-15"
    assert items[1].deadline is None and items[0].kind == "research" and items[0].org == "ETH"


def test_through_the_solver(web, ctx):
    web.routes["solver.test"] = FakeSolver([])
    ctx.http.solver = "http://solver.test:8191/v1"
    web.routes["solver.test"] = lambda r: httpx.Response(200, json={"status": "ok", "solution": {
        "status": 200, "response": source_fixture(__file__, "results_page.html")}})
    web.routes["example.test"] = httpx.Response(403, text="Just a moment...")      # direct access is blocked
    assert len(list(html_list(via="solver").records(ctx))) == 2
    direct = html_list()
    with pytest.raises(RuntimeError, match="every target failed"):
        list(direct.records(ctx))
    assert "403" in direct.check(ctx)[0].detail


def test_flags_a_blocked_or_changed_page(web, ctx):
    web.routes["example.test/programmes"] = "<html><title>Just a moment...</title></html>"
    feed = html_list()
    with pytest.raises(RuntimeError, match="every target failed"):
        list(feed.records(ctx))
    assert "matched nothing" in feed.check(ctx)[0].detail
