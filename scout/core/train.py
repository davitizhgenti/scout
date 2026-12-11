"""Train: which suggestion to ask about next.

The Train screen shows one card at a time; each answer teaches the ranker. So the next card is the one Scout can learn most from,
not the one it likes best: an **uncertain** item (the ranker's learned probability near 0.5, or before it has learned, a mid-range
rules fit), taken in turn from each of your goals so every goal gets asked about, with one card in four from outside them (so
Scout can find an interest you did not write down), and never two from one organisation in a row. Items you answered, and cards
shown in Train in the last week, are not asked again.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import cycle

from scout.core.item import Item, utcnow
from scout.core.plugin import GoalSpec
from scout.core.store import FeedQuery, Store

BATCH = 6
COOLDOWN = timedelta(days=7)
POOL = 400                  # how many open items per feed are considered
OUTSIDE_EVERY = 4           # every fourth card is outside the goals
SLOT = "train"


def uncertainty(item: Item) -> float:
    """0 (sure) to 1 (a coin flip): how little the ranker knows about this item."""
    learned = (item.why or {}).get("learned") or {}
    if "save" in learned:
        return 1 - 2 * abs(float(learned["save"]) - 0.5)
    fit = ((item.why or {}).get("rules") or {}).get("fit")
    if fit is not None:                              # before the heads exist: mid-range fit is the unsure middle
        return 1 - 2 * abs(float(fit) - 0.5)
    return 0.0


@dataclass
class Card:
    feed: str
    item: Item
    goal: str | None        # the goal it was asked for, or None when it is from outside them


def next_cards(store: Store, feeds: list[str], goals: tuple[GoalSpec, ...], seed: str, today: date | None = None,
               now: datetime | None = None, n: int = BATCH, skip: set[str] | None = None) -> list[Card]:
    """The next `n` cards, or fewer (none: nothing left worth asking about). `skip` is items already on screen."""
    today = today or date.today()
    now = now or utcnow()
    cooling = store.recently_shown(feeds, now - COOLDOWN, SLOT) | (skip or set())
    pool: dict[str, tuple[str, Item]] = {}
    for feed in feeds:
        for item in store.feed_view(feed, FeedQuery(status="new", limit=POOL, today=today)):
            if item.id not in cooling and item.id not in pool:
                pool[item.id] = (feed, item)
    rng = random.Random(f"{seed}:{today.isoformat()}:{len(cooling)}")
    ranked = sorted(pool.values(), key=lambda e: (-uncertainty(e[1]), rng.random()))
    by_goal: dict[str | None, list[tuple[str, Item]]] = {g.id: [] for g in goals}
    by_goal[None] = []
    for feed, item in ranked:
        owner = next((g for g in item.serves if g in by_goal), None)
        by_goal[owner].append((feed, item))
    order = cycle([g.id for g in goals if by_goal[g.id]] or [None])
    cards: list[Card] = []
    while len(cards) < n and any(by_goal.values()):
        outside = bool(goals) and len(cards) % OUTSIDE_EVERY == OUTSIDE_EVERY - 1
        key = None if outside and by_goal[None] else next(order)
        queue = by_goal.get(key) or next((q for q in by_goal.values() if q), [])
        # never two from one organisation in a row, if there is a choice
        pick = next((e for e in queue if not cards or (e[1].org or "") != (cards[-1].item.org or "") or not e[1].org), None)
        entry = pick or queue[0]
        queue.remove(entry)
        cards.append(Card(entry[0], entry[1], key))
    return cards
