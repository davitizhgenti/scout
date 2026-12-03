import pytest

from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import source_fixture

FEED = "https://opps.example/feed"


def rss(**params):
    return instantiate(PluginSpec("source", "rss", "rss", {"feeds": [FEED], **params}))


@pytest.fixture
def feed(web, ctx):
    web.routes["opps.example/feed"] = source_fixture(__file__, "feed.xml")
    f = rss()
    return f, list(f.records(ctx))


def test_native_entry_fields(feed):
    _, records = feed
    assert [r.title for r in records] == ["Fully Funded Summer School in Finance 2027", "Global Data Science Hackathon"]
    assert records[0].feed == FEED and records[0].feed_title == "Opportunity Desk"
    assert records[0].tags == ["Summer Schools"] and "Deadline" in records[0].summary


def test_mapping_strips_tracking_from_the_link(feed):
    f, records = feed
    item = f.to_item(records[0])
    assert item.url == "https://opps.example/summer-school-finance" and item.source == "rss:Opportunity Desk"
    assert item.tags == ["Summer Schools"]


def test_kind_and_url_from_id(web, ctx):
    web.routes["opps.example/feed"] = source_fixture(__file__, "feed.xml").replace(
        "<item><title>Global", '<item><guid>https://opps.example/g-1</guid><title>Global')
    f = rss(kind="competition", url_from="id")
    item = f.to_item(f.validate(next(r for r in f.records(ctx) if r.title.startswith("Global"))))
    assert item.url == "https://opps.example/g-1" and item.kind == "competition"


def test_not_a_feed(web, ctx):
    web.routes["opps.example/feed"] = "this is not xml at all"
    assert rss().check(ctx)[0].ok is False
