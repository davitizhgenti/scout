"""The digest: a finite issue of suggestions, the same for the whole period, that ends.

Feeds rank and compose their lists continuously; a digest freezes the top of those lists once per period (a day, half
a week or a week, as the profile asks), so you see a fixed set of items, act on each, and are done. Every item shown
is logged as an impression with its position, slot and the odds it was picked with: what the ranker learns from,
including the items you pass over.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from itertools import zip_longest

from scout.core.item import Item, to_iso, utcnow
from scout.core.plugin import DigestSpec
from scout.core.store import FeedQuery, Store


@dataclass
class Entry:
    feed: str
    item: Item
    position: int
    slot: str | None
    label: str | None = None          # what you did with it since it was shown

    @property
    def handled(self) -> bool:
        return self.label is not None


@dataclass
class Digest:
    id: int
    scope: str
    period: str
    created: str
    done_at: str | None
    entries: list[Entry] = field(default_factory=list)

    @property
    def done(self) -> bool:
        """Finished when marked so, or when every item in it has an answer."""
        return self.done_at is not None or (bool(self.entries) and all(e.handled for e in self.entries))

    @property
    def remaining(self) -> int:
        return sum(not e.handled for e in self.entries)


def period_of(cadence: str, today: date) -> str:
    """The period an issue belongs to: 2026-12-11 (daily), 2026-W50a / 2026-W50b (twice weekly), 2026-W50 (weekly)."""
    year, week, weekday = today.isocalendar()
    if cadence == "daily":
        return today.isoformat()
    if cadence == "twice_weekly":
        return f"{year}-W{week:02d}{'a' if weekday <= 3 else 'b'}"
    return f"{year}-W{week:02d}"


def issue(store: Store, scope: str, feeds: list[str], spec: DigestSpec, today: date | None = None,
          now: datetime | None = None) -> Digest:
    """This period's digest for `scope` (one feed, or every feed of a profile): the one already made, or a new one
    built from the top of each feed's composed list."""
    today = today or date.today()
    period = period_of(spec.cadence, today)
    existing = store.find_digest(scope, period)
    if existing is not None:
        return load(store, existing["id"])
    picks = _compose(store, feeds, spec, today)
    if not picks:                          # nothing to show yet: make the issue once there is something
        return Digest(0, scope, period, to_iso(now or utcnow()), None)
    digest_id = store.create_digest(scope, period, now or utcnow())
    store.log_impressions(digest_id, [(feed, item.id, n, item.slot, (item.why.get("list") or {}).get("propensity"),
                                       item.score) for n, (feed, item) in enumerate(picks, start=1)], now or utcnow())
    return load(store, digest_id)


def load(store: Store, digest_id: int) -> Digest:
    row = store.digest(digest_id)
    if row is None:
        raise KeyError(f"no digest {digest_id}")
    entries = []
    for imp in store.impressions(digest_id):
        item = store.get_feed_item(imp["feed"], imp["item_id"])
        if item is None:                       # the feed no longer keeps it (expired, or the feed changed)
            continue
        entries.append(Entry(imp["feed"], item, imp["position"], imp["slot"],
                             store.labelled_since(imp["feed"], imp["item_id"], imp["shown_at"])))
    return Digest(row["id"], row["scope"], row["period"], row["created"], row["done_at"], entries)


def _compose(store: Store, feeds: list[str], spec: DigestSpec, today: date) -> list[tuple[str, Item]]:
    """Interleave the feeds' composed lists place by place, each item once, keeping the stretch and explore quotas."""
    lists = [[(f, i) for i in store.feed_view(f, FeedQuery(sort="digest", status="new", limit=spec.size * 3, today=today))
              if i.position is not None] for f in feeds]
    quota = {"stretch": spec.stretch, "explore": spec.explore}
    picks: list[tuple[str, Item]] = []
    seen: set[str] = set()
    for place in zip_longest(*lists):
        for entry in place:
            if entry is None or len(picks) >= spec.size:
                continue
            feed, item = entry
            if item.id in seen:
                continue
            if item.slot in quota:
                if quota[item.slot] <= 0:
                    continue
                quota[item.slot] -= 1
            seen.add(item.id)
            picks.append((feed, item))
    return picks
