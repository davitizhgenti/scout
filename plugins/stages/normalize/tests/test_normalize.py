from datetime import date

import pytest

from scout.testing import make_item
from scout.core.item import Item, make_id
from scout.core.text import html_to_text, tokenize
from scout_plugins.stages.normalize.plugin import Normalize, countries_in


@pytest.fixture
def normalize():
    return Normalize(Normalize.Params())


def test_cleans_html_and_recomputes_id(normalize):
    item = Item(id="stale", url="https://Example.com/job/?utm_source=x", title="<b>Quant</b>  Intern",
                source="s", description="&lt;p&gt;Hello &amp;amp; welcome&lt;/p&gt;")
    item.sightings = [{"source": "s", "url": "https://Example.com/job/?utm_source=x"}]
    normalize.normalize(item)
    assert item.url == "https://example.com/job"
    assert item.id == make_id("https://example.com/job")
    assert item.title == "Quant Intern"
    assert item.description == "Hello & welcome"
    assert item.sightings[0]["url"] == "https://example.com/job"


def test_parses_string_dates(normalize):
    item = make_item(deadline="30 November 2099", starts="2099-07-01")
    normalize.normalize(item)
    assert item.deadline == date(2099, 11, 30) and item.starts == date(2099, 7, 1)


def test_unparseable_date_becomes_none(normalize):
    item = normalize.normalize(make_item(deadline="whenever"))
    assert item.deadline is None


@pytest.mark.parametrize("location, country, remote, countries", [
    ("Amsterdam", "NL", False, None),
    ("Zürich, Switzerland", "CH", False, None),
    ("London; New York, NY", "GB", False, ["GB", "US"]),
    ("Remote - Europe", None, True, None),
    ("Hybrid - Remote / Berlin", "DE", False, None),
    ("New York, US", "US", False, None),
    ("Dallas, TX", "US", False, None),
    ("Taipei, Taiwan", "TW", False, None),
    ("Tbilisi, Georgia", "GE", False, None),
    ("Atlanta, Georgia", "US", False, None),
    ("Georgia, USA", "US", False, None),
    ("Savannah, GA", "US", False, None),
    ("Belgrade, Serbia", "RS", False, None),
])
def test_location(normalize, location, country, remote, countries):
    item = normalize.normalize(make_item(location=location))
    assert item.country == country
    assert item.remote is remote
    assert item.eligibility.get("countries") == countries


def test_lowercase_us_in_prose_is_not_a_country():
    assert countries_in("us and them") == []
    assert countries_in("Chicago, US") == ["US"]
    assert countries_in("Heiligenhaus, DE") == []        # Delaware? Germany? leave it unknown
    assert countries_in("Bengaluru, IN") == ["IN"]


def test_unknown_kind_dropped_and_tags_deduped(normalize):
    item = normalize.normalize(make_item(kind="Gig", tags=["quant", " quant", "", "ml"], level=["Bachelor"]))
    assert item.kind is None and item.tags == ["quant", "ml"] and item.level == ["bachelor"]


def test_html_to_text_keeps_block_structure():
    text = html_to_text("<h2>Title</h2><p>One</p><ul><li>a</li><li>b</li></ul><script>x()</script>")
    assert [line for line in text.splitlines() if line] == ["Title", "One", "a", "b"]
    assert "x()" not in text


def test_tokenize_keeps_programming_terms():
    assert tokenize("C++ and Node.js for the win") == ["c++", "node.js", "win"]
