import pytest

from scout.core.pipeline import ConfigError, PluginSpec, instantiate
from scout.testing import source_fixture

FEED = "https://feeds.sirop.org/1f/82/1f822c7b/1f822c7b.xhtml"


def sirop_feed(**params):
    return instantiate(PluginSpec("source", "sirop_feed", "sirop_feed", params))


def test_reads_projects_from_a_saved_search(web, ctx):
    web.routes["feeds.sirop.org"] = source_fixture(__file__, "saved_search.xhtml")
    feed = sirop_feed(feeds=[FEED])
    records = list(feed.records(ctx))
    assert [r.title for r in records] == ["Engineering Living Bone Organoids for Human Health"]
    r = records[0]
    assert r.url == "https://sirop.org/app/7762d51d-82c9-4669-9122-300065a3bd4e" and r.feed == FEED
    assert r.label == "IDEA League Student Grant (IDL)" and "Master thesis" in r.abstract
    item = feed.to_item(r)
    assert item.source == "sirop_feed:IDEA League Student Grant (IDL)" and item.kind == "research"


def test_several_rows_are_paired_with_their_abstracts(web, ctx):
    web.routes["feeds.sirop.org"] = source_fixture(__file__, "saved_search.xhtml").replace(
        "</table>", '''<tr class="siropFeedRow"><td class="siropFeedCell siropFeedCellTitle" colspan="2">
        <a class="siropFeedLink" href="https://sirop.org/app/b-2">Second project</a></td></tr>
        <tr class="siropFeedRow"><td class="siropFeedCell siropFeedCellAbstract">Second abstract</td></tr></table>''')
    records = list(sirop_feed(feeds=[FEED]).records(ctx))
    assert [(r.title, r.abstract) for r in records][1] == ("Second project", "Second abstract")


def test_only_sirop_feed_addresses_are_accepted():
    with pytest.raises(ConfigError, match="feeds.sirop.org"):
        sirop_feed(feeds=["https://example.com/feed.xhtml"])
