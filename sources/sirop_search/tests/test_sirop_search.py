from datetime import date

import pytest

from scout.core import registry
from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import FakeSolver, source_fixture

SEARCH = "https://sirop.org/app/searchOpportunity"
SOLVER = "http://solver.test:8191/v1"


def page(name):
    return source_fixture(__file__, name)


P1, ALL = page("search_first_page.html"), page("search_all.html")
SSRF, NODATES = page("project_ssrf.html"), page("project_no_dates.html")


def sirop_search(**params):
    return instantiate(PluginSpec("source", "sirop_search", "sirop_search", params))


def with_solver(web, ctx, pages, **kw):
    fake = FakeSolver(pages, **kw)
    web.routes["solver.test"] = fake
    ctx.http.solver = SOLVER
    return fake


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(registry.get("source", "sirop_search"), "today", staticmethod(lambda: date(2026, 11, 6)))


def test_follows_all_in_one_session(web, ctx):
    fake = with_solver(web, ctx, [P1, ALL])
    records = list(sirop_search(details=False).records(ctx))
    assert len(records) == 4 and fake.sessions == set()
    assert fake.loads[0]["url"] == SEARCH and "_k=suuMOklCHVfMGQdQ" in fake.loads[1]["url"]
    assert len({c["session"] for c in fake.loads}) == 1


def test_listing_fields(web, ctx):
    with_solver(web, ctx, [P1, ALL])
    feed = sirop_search(details=False)
    by_title = {r.title: r for r in feed.records(ctx)}
    fibrosis = by_title["Master Thesis - Resolving Fibrosis: Learning from Biology"]
    assert fibrosis.url == "https://sirop.org/app/64b26ac6-3d94-4d27-be2c-98946f402460"      # tokens dropped
    assert fibrosis.university == "University of Zurich" and fibrosis.department == "Department of Rheumatology"
    assert fibrosis.types == ["Bachelor Thesis", "Master Thesis"] and not fibrosis.detail_loaded
    item = feed.to_item(fibrosis)
    assert item.location == "University of Zurich, Switzerland" and item.level == ["bachelor", "master"]


def test_levels_come_from_project_types(web, ctx):
    with_solver(web, ctx, [P1, ALL])
    feed = sirop_search(details=False)
    levels = [feed.to_item(r).level for r in feed.records(ctx)]
    assert ["master"] in levels and ["bachelor"] in levels


def test_project_pages_add_deadline_calendar_and_text(web, ctx):
    fake = with_solver(web, ctx, [P1, ALL, NODATES, SSRF, NODATES, NODATES])      # order of the 4 results
    feed = sirop_search()
    records = {r.title: r for r in feed.records(ctx)}
    assert len(fake.loads) == 6 and len({c["session"] for c in fake.loads}) == 1 and fake.sessions == set()
    ssrf = records["ETH Zurich Student Summer Research Fellowship in Computer Science 2027"]
    assert ssrf.detail_loaded and ssrf.earliest_start == "2027-07-01" and ssrf.latest_end == "2027-08-31"
    assert "Application deadline" in ssrf.custom_fields and ssrf.unit == "Department of Computer Science (ETHZ)"
    assert ssrf.labels[-1] == "ETH SSR Fellowship Program (ETHZ)" and ssrf.topics
    item = feed.to_item(ssrf)
    assert str(item.deadline) == "2026-12-16" and str(item.starts) == "2027-07-01"
    assert "Dates: 2027-07-01 to 2027-08-31." in item.description and "CHF 4,000" in item.description
    assert "Contact Details" not in item.description and "ETH SSR Fellowship Program (ETHZ)" in item.tags
    plain = feed.to_item(records["Master Thesis - Resolving Fibrosis: Learning from Biology"])
    assert plain.deadline is None and plain.starts is None


def test_a_past_earliest_start_is_not_a_start_date(web, ctx, monkeypatch):
    monkeypatch.setattr(registry.get("source", "sirop_search"), "today", staticmethod(lambda: date(2028, 1, 1)))
    with_solver(web, ctx, [P1, ALL, NODATES, SSRF, NODATES, NODATES])
    feed = sirop_search()
    ssrf = next(r for r in feed.records(ctx) if "Summer Research" in r.title)
    item = feed.to_item(ssrf)
    assert item.starts is None and "Dates: 2027-07-01 to 2027-08-31." in item.description
    assert str(item.deadline) == "2026-12-16"


def test_a_failing_project_page_keeps_the_listing_entry(web, ctx):
    with_solver(web, ctx, [P1, ALL])                      # the solver runs out of replies for the project pages
    records = list(sirop_search().records(ctx))
    assert len(records) == 4 and not any(r.detail_loaded for r in records)


def test_max_details(web, ctx):
    fake = with_solver(web, ctx, [P1, ALL, SSRF])
    list(sirop_search(max_details=1).records(ctx))
    assert len(fake.loads) == 3


def test_first_page_only(web, ctx):
    fake = with_solver(web, ctx, [P1])
    assert len(list(sirop_search(all_results=False, details=False).records(ctx))) == 1
    assert len(fake.loads) == 1


def test_blocked_page_cleans_up_the_session(web, ctx):
    fake = with_solver(web, ctx, [], fail_first=True)
    with pytest.raises(RuntimeError, match="every target failed"):
        list(sirop_search().records(ctx))
    assert fake.sessions == set()


def test_empty_page_is_an_error(web, ctx):
    with_solver(web, ctx, ["<html><title>Just a moment...</title></html>"])
    feed = sirop_search(all_results=False, details=False)
    assert "no results" in feed.check(ctx)[0].detail


@pytest.mark.parametrize("text, expected", [
    ("16 December 2026 at 13:00 (Central European Time)", date(2026, 12, 16)),
    ("Deadline: December 16th, 2026", date(2026, 12, 16)), ("2027-07-01", date(2027, 7, 1)),
    ("No date", None), ("", None), (None, None),
])
def test_first_date(text, expected):
    import importlib
    assert importlib.import_module("scout_sources.sirop_search.plugin").first_date(text) == expected
