from datetime import datetime, timezone

import feedparser
import pytest

from scout.testing import make_item
from scout_plugins.formats.atom.plugin import Atom


@pytest.fixture
def items():
    seen = datetime(2026, 10, 24, 6, 0, tzinfo=timezone.utc)
    return [
        make_item("Quant Intern, Amsterdam; 2027", org="Optiver", days=10, score=0.8, kind="internship",
                  location="Amsterdam", description="Line one\nLine two", first_seen=seen, last_seen=seen),
        make_item("No deadline role", score=0.5, first_seen=seen),
        make_item("CERN Summer Student Programme", url="", source="recurring", days=60, tags=["to_confirm"]),
    ]


class TestAtom:
    def test_valid_feed_linking_to_originals(self, items):
        xml = Atom(Atom.Params()).render(items)
        feed = feedparser.parse(xml)
        assert not feed.bozo
        assert feed.feed.title == "Opportunities"
        assert [e.title for e in feed.entries][0] == "Quant Intern, Amsterdam; 2027 — Optiver"
        assert feed.entries[0].link == items[0].url
        assert "Deadline:" in feed.entries[0].summary
        assert feed.entries[0].tags[0].term == "internship"

    def test_empty_feed(self):
        assert not feedparser.parse(Atom(Atom.Params()).render([])).bozo
