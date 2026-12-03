"""RSS and Atom feeds (e.g. WordPress opportunity aggregators). Low precision by nature."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Reader
from opp.core.registry import source

from .reader import RssReader
from .schema import Record


@source("rss")
class Rss(Feed):
    Record = Record

    class Params(BaseModel):
        feeds: list[str] = Field(description="Feed addresses")
        kind: str | None = Field(None, description="Kind given to every entry")
        url_from: Literal["link", "id"] = Field("link", description='Use "id" when every <link> is the feed itself')

    def reader(self) -> Reader:
        return RssReader(self.params.feeds)

    def to_item(self, r: Record) -> Item:
        link = r.id if self.params.url_from == "id" else r.link
        kw = {"kind": self.params.kind} if self.params.kind else {}
        return Item.new(url=link or "", title=r.title, source=f"{self.instance_name}:{r.feed_title or r.feed}",
                        description=r.summary, tags=list(r.tags), **kw)
