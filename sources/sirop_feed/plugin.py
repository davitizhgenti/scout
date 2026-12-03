"""SIROP saved-search feeds (feeds.sirop.org)."""

from __future__ import annotations

import re
from typing import Iterable

from pydantic import BaseModel, Field, field_validator
from selectolax.lexbor import LexborHTMLParser

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Context
from opp.core.registry import source

from opp_plugins.connectors.html_list.reader import PageLoader

from .schema import Record

FEED_HOST = "feeds.sirop.org"


def parse_feed(markup: str) -> tuple[str, list[dict[str, str]]]:
    """(label, [{title, url, abstract}]) from a SIROP feed page. The label is the
    last meta keyword, which SIROP sets to the saved search's name."""
    tree = LexborHTMLParser(markup)
    keywords = tree.css_first('meta[name="keywords"]')
    parts = [p.strip() for p in (keywords.attributes.get("content") or "").split(",")] if keywords else []
    label = parts[-1] if len(parts) > 1 else "feed"
    projects: list[dict[str, str]] = []
    for row in tree.css("tr"):
        title = row.css_first("td.siropFeedCellTitle a")
        if title is not None:
            projects.append({"title": _squeeze(title.text()), "url": title.attributes.get("href") or "",
                             "abstract": ""})
            continue
        abstract = row.css_first("td.siropFeedCellAbstract")
        if abstract is not None and projects:
            projects[-1]["abstract"] = _squeeze(abstract.text())
    return label, [p for p in projects if p["title"] and p["url"]]


def _squeeze(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


@source("sirop_feed")
class SiropFeed(Feed):
    Record = Record

    class Params(BaseModel):
        feeds: list[str] = Field(description="feeds.sirop.org addresses of your saved searches")

        @field_validator("feeds")
        @classmethod
        def _only_sirop_feeds(cls, value: list[str]) -> list[str]:
            bad = [u for u in value if FEED_HOST not in u]
            if bad:
                raise ValueError(f"not a {FEED_HOST} feed URL: {', '.join(bad)}")
            return value

    def targets(self) -> list[str]:
        return self.params.feeds

    def fetch_target(self, url: str, ctx: Context) -> Iterable[dict]:
        label, projects = parse_feed(PageLoader().load(url, ctx))
        for project in projects:
            yield {**project, "feed": url, "label": label}

    def to_item(self, r: Record) -> Item:
        return Item.new(url=r.url, title=r.title, source=f"{self.instance_name}:{r.label}", kind="research",
                        description=r.abstract, tags=["sirop"])
