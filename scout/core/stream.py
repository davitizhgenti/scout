"""The suggestions list: what the page shows, continuously.

A person's feeds are each composed and ranked all the time (the rerank stage); this reads them as one list: each feed's
order, interleaved place by place, each item once, filtered and cut into pages. It ends when nothing above the score
floor is left ("caught up"), not when a period ends, and it logs what it shows as impressions, which the ranker learns
from (an item shown and passed over is a quiet no).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from itertools import zip_longest

from scout.core.item import Item
from scout.core.store import FeedQuery, Store

PAGE = 50
FLOOR = 0.3                 # below this score a suggestion is not worth interrupting for: the list ends before it
SORTS = ("digest", "score", "deadline", "newest")
STATUS_FILTERS = {"new": "open", "saved": "saved", "applied": "applied", "interview": "interview", "dismissed": "hidden"}


@dataclass
class Filters:
    q: str = ""
    kind: str = ""
    goal: str = ""
    verdict: str = ""
    status: str = "new"
    due: int = 0                # only items closing within this many days; 0 = any
    sort: str = "digest"
    everything: bool = False    # also below the score floor

    @classmethod
    def from_query(cls, params) -> Filters:
        def pick(name: str, allowed, default: str) -> str:
            value = params.get(name, default)
            return value if value in allowed else default
        due = params.get("due", "0")
        return cls(q=(params.get("q") or "").strip()[:100], kind=params.get("kind", ""), goal=params.get("goal", ""),
                   verdict=pick("verdict", ("", "eligible", "check_eligibility", "needs_visa"), ""),
                   status=pick("status", STATUS_FILTERS, "new"), due=int(due) if due.isdigit() else 0,
                   sort=pick("sort", SORTS, "digest"), everything=params.get("everything") == "1")

    def query(self, today: date | None, limit: int) -> FeedQuery:
        return FeedQuery(kinds=[self.kind] if self.kind else [], tags=[self.verdict] if self.verdict else [],
                         q=self.q or None, status=self.status, due_within=self.due or None, sort=self.sort,
                         min_score=None if self.everything or self.status != "new" else FLOOR, limit=limit, today=today)


@dataclass
class Page:
    rows: list[tuple[str, Item]]       # (feed, item)
    more: bool                         # whether another page exists
    floor_hid: bool                    # whether the score floor is hiding anything (so "show everything" can help)


def page(store: Store, feeds: list[str], filters: Filters, offset: int = 0, size: int = PAGE,
         today: date | None = None) -> Page:
    """One page of the list. Each feed is read far enough to fill `offset + size + 1` places after merging."""
    want = offset + size + 1
    lists = [[(f, i) for i in store.feed_view(f, filters.query(today, want * 2 if filters.goal else want))
              if (filters.status != "new" or i.position is not None) and (not filters.goal or filters.goal in i.serves)]
             for f in feeds]
    merged: list[tuple[str, Item]] = []
    seen: set[str] = set()
    for place in zip_longest(*lists):
        for entry in place:
            if entry is not None and entry[1].id not in seen:
                seen.add(entry[1].id)
                merged.append(entry)
    rows = merged[offset:offset + size]
    hid = False
    if not filters.everything and filters.status == "new" and len(merged) < want:
        everything = Filters(**{**filters.__dict__, "everything": True})
        hid = any(store.count_feed_view(f, everything.query(today, 1)) > store.count_feed_view(f, filters.query(today, 1))
                  for f in feeds)
    return Page(rows, len(merged) > offset + size, hid)


def log_shown(store: Store, rows: list[tuple[str, Item]], now: datetime | None = None) -> None:
    """Record that the page showed these items (once per item per half day)."""
    store.log_shown([(feed, i.id, i.position or 0, i.slot, (i.why.get("list") or {}).get("propensity"), i.score)
                     for feed, i in rows], now)
