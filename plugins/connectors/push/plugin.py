"""Push: items sent to POST /ingest by page watchers, scripts or a bookmarklet, stored as native records."""

from __future__ import annotations

from typing import Iterable

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Context
from opp.core.registry import source

from .schema import Record


@source("push")
class Push(Feed):
    Record = Record

    def fetch_target(self, target: str, ctx: Context) -> Iterable[Record]:
        return []      # nothing to pull: records arrive through POST /ingest

    def to_item(self, record: Record) -> Item:
        extra = {"deadline": record.deadline} if record.deadline else {}
        return Item.new(url=record.url, title=record.title, source=record.source, org=record.org,
                        kind=record.kind, description=record.description, location=record.location,
                        tags=list(record.tags), **extra)
