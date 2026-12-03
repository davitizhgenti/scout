from datetime import date, datetime, timezone

import pytest

from scout.core.item import Item, canonical_url, make_id, to_iso


@pytest.mark.parametrize("raw, expected", [
    ("HTTPS://Example.COM/Jobs/1/", "https://example.com/Jobs/1"),
    ("https://example.com/a?utm_source=x&b=2&a=1#frag", "https://example.com/a?a=1&b=2"),
    ("https://example.com:443/x?gh_src=abc&fbclid=1", "https://example.com/x"),
    ("http://example.com:8080/", "http://example.com:8080/"),
    ("example.com/path", "https://example.com/path"),
    ("", ""),
    (None, ""),
])
def test_canonical_url(raw, expected):
    assert canonical_url(raw) == expected


def test_id_is_stable_across_url_spellings():
    assert make_id("https://Example.com/x/?utm_medium=mail") == make_id("https://example.com/x")
    assert len(make_id("https://example.com/x")) == 12


def test_id_without_url_uses_source_and_title():
    assert make_id("", "recurring", "CERN Summer") == make_id(None, "recurring", "  cern summer ")
    assert make_id("", "recurring", "CERN Summer") != make_id("", "other", "CERN Summer")


def test_new_canonicalises_url():
    item = Item.new("https://example.com/job?utm_source=x", " Title ", "src")
    assert item.url == "https://example.com/job"
    assert item.title == "Title"
    assert item.id == make_id("https://example.com/job")


def test_record_key_is_the_url_or_the_title():
    from scout.core.item import record_key
    assert record_key("https://Example.com/x/?utm_source=a", "T") == "https://example.com/x"
    assert record_key("", "  Summer@EPFL ") == "title:summer@epfl" and record_key(None, "A") == "title:a"


def test_round_trip_through_dict():
    item = Item.new("https://example.com/1", "T", "s", deadline=date(2027, 1, 2), tags=["a"],
                    first_seen=datetime(2026, 10, 24, 6, 37, tzinfo=timezone.utc),
                    eligibility={"year_min": 2})
    data = item.to_dict()
    assert data["deadline"] == "2027-01-02"
    assert data["first_seen"] == "2026-10-24T06:37:00Z"
    assert Item.from_dict(data) == item


def test_from_dict_ignores_unknown_keys_and_keeps_unparsed_dates():
    item = Item.from_dict({"url": "https://e.com", "title": "T", "source": "s",
                           "deadline": "next friday", "bogus": 1})
    assert item.deadline == "next friday"   # normalize parses it later
    assert item.id == make_id("https://e.com")


def test_to_iso_converts_naive_datetimes_as_utc():
    assert to_iso(datetime(2026, 1, 1, 12, 0)) == "2026-01-01T12:00:00Z"
    assert to_iso(None) is None
