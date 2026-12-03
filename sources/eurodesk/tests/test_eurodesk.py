import pytest

from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import source_fixture


def eurodesk():
    return instantiate(PluginSpec("source", "eurodesk", "eurodesk", {}))


@pytest.fixture
def feed(web, ctx):
    web.routes["programmes.eurodesk.eu/rss"] = source_fixture(__file__, "rss.xml")
    f = eurodesk()
    return f, list(f.records(ctx))


def test_entries_keep_their_own_address(feed):
    f, records = feed
    assert len(records) == 3 and len({r.guid for r in records}) == 3
    assert {r.link for r in records} == {"https://programmes.eurodesk.eu/rss"}      # the unusable <link>
    assert [f.to_item(r).url for r in records] == [r.guid for r in records]
    assert len({f.to_item(r).id for r in records}) == 3


def test_native_fields(feed):
    _, records = feed
    assert records[0].author == "EPD" and records[0].pubDate and records[0].description
    assert not any(r.model_extra for r in records)


def test_rejects_something_that_is_not_a_feed(web, ctx):
    web.routes["programmes.eurodesk.eu/rss"] = "<html>not a feed</html>"
    with pytest.raises(RuntimeError, match="every target failed"):
        list(eurodesk().records(ctx))
