import importlib

import pytest

from scout.core.pipeline import PluginSpec, instantiate
from scout.testing import source_fixture


def imap(**params):
    return instantiate(PluginSpec("source", "imap", "imap", params))


def module():
    return importlib.import_module("scout_plugins.connectors.mailbox.newsletter")


def split(html=None, text=None):
    return module().split_newsletter(html, text)


def test_html_splits_at_headings_and_list_items():
    sections = split(source_fixture(__file__, "newsletter.html"))
    assert [s.url for s in sections] == [
        "https://inf.ethz.ch/studies/summer-research-fellowship.html",
        "https://optiver.com/academy",
        "https://daad.example/scholarship",
        "https://kaggle.example/comp",
    ]
    assert sections[0].title == "Summer Research Fellowship at ETH Zurich"
    assert "16 December 2099" in sections[0].text
    assert sections[2].title == "DAAD scholarship for master's study in Germany"


def test_unsubscribe_social_and_browser_links_are_ignored():
    urls = [s.url for s in split(source_fixture(__file__, "newsletter.html"))]
    assert not any("unsubscribe" in u or "facebook" in u or "view-in-browser" in u for u in urls)


def test_plain_text_fallback():
    sections = split(None, source_fixture(__file__, "newsletter.txt"))
    assert [s.url for s in sections] == ["https://uni.example/erasmus", "https://uni.example/webinar",
                                         "https://home.cern/summer-student"]
    assert sections[2].title.startswith("CERN Summer Student Programme")


def test_a_message_becomes_records_and_items():
    feed = imap(folder="opps")
    records = [feed.validate(r) for r in feed.records_from_message(
        uid="42", subject="Weekly digest", sender="Career Centre", sent="2026-11-01T09:00:00",
        html=source_fixture(__file__, "newsletter.html"), text=None)]
    assert len(records) == 4
    assert (records[0].folder, records[0].message_uid, records[0].subject) == ("opps", "42", "Weekly digest")
    item = feed.to_item(records[0])
    assert item.source == "imap:opps" and item.org == "Career Centre"
    assert item.url == "https://inf.ethz.ch/studies/summer-research-fellowship.html"
    assert item.description.endswith("From: Weekly digest")


def test_needs_credentials(ctx, monkeypatch):
    for var in ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    assert "IMAP_PASSWORD" in imap().check(ctx)[0].detail


def sway():
    return importlib.import_module("scout_plugins.connectors.mailbox.sway")


def test_sway_ids_are_found_in_email_bodies():
    body = '<a href="https://sway.cloud.microsoft/a3DsCT8IoMcb0Slx?ref=Link&loc=play">Newsletter</a> a3DsCT8IoMcb0Slx'
    assert sway().sway_ids(body, None) == ["a3DsCT8IoMcb0Slx"]
    assert sway().sway_ids("https://example.com/x") == []


def test_a_sway_is_cut_into_opportunities_with_unwrapped_links():
    import json
    title, html = sway().sway_to_html(json.loads(source_fixture(__file__, "sway.json")))
    assert title == "Career Center Newsletter, December"
    sections = split(html)
    assert [s.url for s in sections] == ["https://parliamentofreligions.org/call-for-youth-ambassadors/",
                                         "https://jobs.example.com/job/123"]
    assert "Youth Ambassador" in sections[0].title
