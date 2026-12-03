import pytest

from scout_plugins.connectors.rss.reader import RssReader
from scout.testing import source_fixture

FEED = "https://opps.example/feed"


@pytest.fixture
def ctx_with_feed(web, ctx):
    web.routes["opps.example/feed"] = source_fixture(__file__, "feed.xml")
    return ctx


def test_default_entry_fields(ctx_with_feed):
    entries = list(RssReader([FEED]).read(FEED, ctx_with_feed))
    assert set(entries[0]) == {"feed", "feed_title", "id", "link", "title", "summary", "published", "author", "tags"}


def test_fields_select_and_rename(ctx_with_feed):
    entries = list(RssReader([FEED], fields={"link": "url", "title": "name"}).read(FEED, ctx_with_feed))
    assert entries[0] == {"url": "https://opps.example/summer-school-finance?utm_source=rss",
                          "name": "Fully Funded Summer School in Finance 2027"}


def test_require_skips_incomplete_entries(ctx_with_feed):
    assert list(RssReader([FEED], require=("id",)).read(FEED, ctx_with_feed)) == []      # the fixture has no guids


def test_require_entries(web, ctx):
    web.routes["opps.example/feed"] = '<rss version="2.0"><channel><title>Empty</title></channel></rss>'
    assert list(RssReader([FEED]).read(FEED, ctx)) == []
    with pytest.raises(ValueError, match="no entries"):
        list(RssReader([FEED], require_entries=True).read(FEED, ctx))
