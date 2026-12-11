"""The suggestions list: what the page shows, continuously.

A person's feeds are each composed and ranked all the time (the rerank stage); this reads them as one list: each feed's
order, interleaved place by place, each item once, filtered and cut into pages. It ends when nothing above the score
floor is left ("caught up"), not when a period ends, and it logs what it shows as impressions, which the ranker learns
from (an item shown and passed over is a quiet no).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from itertools import zip_longest

from scout.core.item import Item
from scout.core.store import FeedQuery, Store

PAGE = 50
FLOOR = 0.3                 # below this score a suggestion is not worth interrupting for: the list ends before it
SORTS = ("digest", "score", "deadline", "newest")
STATUS_FILTERS = {"new": "open", "saved": "saved", "applied": "applied", "interview": "interview", "dismissed": "hidden"}
VIEWS = {"suggested": "Suggested", "all": "All", "saved": "Saved"}
TRACKED = ("saved", "applied", "interview")          # what Saved holds
ALL_STATUSES = ("new", *TRACKED)                      # what All holds: everything open that a feed kept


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
    view: str = "suggested"     # suggested: composed and floored; all: everything the feeds kept; saved: what you track

    @classmethod
    def from_query(cls, params) -> Filters:
        def pick(name: str, allowed, default: str) -> str:
            value = params.get(name, default)
            return value if value in allowed else default
        due = params.get("due", "0")
        view = pick("view", VIEWS, "suggested")
        default_sort = {"suggested": "digest", "all": "newest", "saved": "deadline"}[view]
        return cls(q=(params.get("q") or "").strip()[:100], kind=params.get("kind", ""), goal=params.get("goal", ""),
                   verdict=pick("verdict", ("", "eligible", "check_eligibility", "needs_visa"), ""),
                   status=pick("status", STATUS_FILTERS, "new"), due=int(due) if due.isdigit() else 0,
                   sort=pick("sort", SORTS, default_sort), everything=params.get("everything") == "1", view=view)

    @property
    def floored(self) -> bool:
        """Only Suggested stops at the score floor, and only for open items."""
        return self.view == "suggested" and self.status == "new" and not self.everything

    def query(self, today: date | None, limit: int, closed: bool | None = None) -> FeedQuery:
        common = dict(kinds=[self.kind] if self.kind else [], tags=[self.verdict] if self.verdict else [],
                      q=self.q or None, due_within=self.due or None, sort=self.sort, limit=limit, today=today)
        if self.view == "all":
            return FeedQuery(statuses=list(ALL_STATUSES), **common)
        if self.view == "saved":
            return FeedQuery(statuses=list(TRACKED), closed=closed, everything=closed is True, **common)
        return FeedQuery(status=self.status, min_score=FLOOR if self.floored else None, **common)


@dataclass
class Page:
    rows: list[tuple[str, Item]]       # (feed, item)
    more: bool                         # whether another page exists
    floor_hid: bool                    # whether the score floor is hiding anything (so "show everything" can help)
    closed: list[tuple[str, Item]] = field(default_factory=list)   # Saved only: tracked items whose deadline has passed


def page(store: Store, feeds: list[str], filters: Filters, offset: int = 0, size: int = PAGE,
         today: date | None = None) -> Page:
    """One page of the list. Each feed is read far enough to fill `offset + size + 1` places after merging."""
    want = offset + size + 1
    composed = filters.view == "suggested" and filters.status == "new"       # only composed items have a place in the list
    lists = [[(f, i) for i in store.feed_view(f, filters.query(today, want * 2 if filters.goal else want, closed=False))
              if (not composed or i.position is not None) and (not filters.goal or filters.goal in i.serves)]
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
    if filters.floored and len(merged) < want:
        everything = Filters(**{**filters.__dict__, "everything": True})
        hid = any(store.count_feed_view(f, everything.query(today, 1)) > store.count_feed_view(f, filters.query(today, 1))
                  for f in feeds)
    closed: list[tuple[str, Item]] = []
    if filters.view == "saved" and offset == 0:
        seen_closed: set[str] = set()
        for f in feeds:
            for i in store.feed_view(f, filters.query(today, size, closed=True)):
                if i.id not in seen_closed and (not filters.goal or filters.goal in i.serves):
                    seen_closed.add(i.id)
                    closed.append((f, i))
    return Page(rows, len(merged) > offset + size, hid, closed)


def log_shown(store: Store, rows: list[tuple[str, Item]], now: datetime | None = None) -> None:
    """Record that the page showed these items (once per item per half day)."""
    store.log_shown([(feed, i.id, i.position or 0, i.slot, (i.why.get("list") or {}).get("propensity"), i.score)
                     for feed, i in rows], now)


def counts(store: Store, feeds: list[str], today: date | None = None) -> dict[str, int]:
    """How many items the All and Saved tabs hold (open ones; the Closed part of Saved is not counted)."""
    return {"all": sum(store.count_feed_view(f, Filters(view="all").query(today, 1)) for f in feeds),
            "saved": sum(store.count_feed_view(f, Filters(view="saved").query(today, 1, closed=False)) for f in feeds)}
