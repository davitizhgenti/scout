"""Eurodesk programme database (RSS)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from scout.core.sdk import Item, Reader, Source, source

from .schema import Record

FIELDS = {"id": "guid", "title": "title", "summary": "description", "author": "author",
          "published": "pubDate", "link": "link"}


@source("eurodesk")
class Eurodesk(Source):
    Record = Record
    volatile_fields = frozenset({"pubDate"})                  # the time the feed was generated

    class Params(BaseModel):
        feed: str = Field("https://programmes.eurodesk.eu/rss", description="Feed address")

    def reader(self) -> Reader:
        # Every entry's <link> is the feed itself, so the guid is the programme's address.
        return self.connector.RssReader([self.params.feed], fields=FIELDS, require=("id", "title"), require_entries=True)

    def to_item(self, r: Record) -> Item:
        return Item.new(url=r.guid, title=r.title, source="eurodesk", description=r.description)
