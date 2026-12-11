"""When Scout interrupts you: only for a deadline on something you saved, a week, two days and on the day before it
closes. Everything else waits for the digest. Each reminder is sent once (the `notices` table remembers)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Iterable

from scout.core.item import Item
from scout.core.plugin import Notice
from scout.core.store import FeedQuery, Store

REMINDERS = (7, 2, 0)          # days before the deadline


@dataclass
class Due:
    feed: str
    item: Item
    days: int
    key: str                   # which reminder this is: deadline:7, deadline:2, deadline:0

    def notice(self) -> Notice:
        when = "closes today" if self.days == 0 else f"{self.days} days left"
        return Notice(title=f"{when}: {self.item.title}",
                      body=" · ".join(x for x in (self.item.org, f"deadline {self.item.deadline:%-d %b}") if x),
                      url=self.item.url, priority="high" if self.days <= 2 else "default", tags=("hourglass",),
                      feed=self.feed, item_id=self.item.id)


def due(store: Store, feeds: Iterable[str], today: date) -> list[Due]:
    """The reminders owed now, each item once across feeds."""
    out: list[Due] = []
    seen: set[str] = set()
    for feed in feeds:
        for item in store.feed_view(feed, FeedQuery(status="saved", due_within=max(REMINDERS), today=today, limit=500)):
            days = (item.deadline - today).days
            key = f"deadline:{min(r for r in REMINDERS if r >= days)}"
            if item.id in seen or store.notice_sent(feed, item.id, key):
                continue
            seen.add(item.id)
            out.append(Due(feed, item, days, key))
    return out
