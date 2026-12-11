"""Train asks about what Scout can learn most from; the three lists (Suggested, All, Saved) show different slices."""

from datetime import datetime, timedelta, timezone

import pytest

from scout.core import stream, train
from scout.core.plugin import GoalSpec
from scout.core.store import FeedItemRow
from scout.testing import TODAY, make_item

NOW = datetime.combine(TODAY, datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=9)
GOALS = (GoalSpec("quant"), GoalSpec("masters"))


def add(store, title, fit=0.5, serves=(), org=None, days=30, status=None, score=0.5, learned=None):
    item = make_item(title, org=org or title, days=days)
    item.first_seen = NOW
    store.save_items([item])
    why = {"rules": {"fit": fit}, **({"learned": {"save": learned}} if learned is not None else {})}
    store.save_feed_items("me", [FeedItemRow(item.id, "eligible", score=score, why=why, serves=list(serves), position=1)])
    if status:
        store.add_label(item.id, status, feed="me")
    return item


def titles(cards):
    return [c.item.title for c in cards]


def test_the_unsure_are_asked_about_before_the_sure(store):
    add(store, "Sure yes", fit=0.95)
    add(store, "Sure no", fit=0.05)
    add(store, "Coin flip", fit=0.5)
    add(store, "Learned unsure", learned=0.52, fit=0.9)
    first = titles(train.next_cards(store, ["me"], (), "s", TODAY, NOW, n=2))
    assert set(first) == {"Coin flip", "Learned unsure"}


def test_every_goal_is_asked_about_in_turn_and_one_card_in_four_is_outside_them(store):
    for n in range(6):
        add(store, f"Quant {n}", serves=["quant"])
        add(store, f"Masters {n}", serves=["masters"])
        add(store, f"Other {n}")
    cards = train.next_cards(store, ["me"], GOALS, "s", TODAY, NOW, n=8)
    assert [c.goal for c in cards][:3] == ["quant", "masters", "quant"] and cards[3].goal is None and cards[7].goal is None
    assert sum(c.goal is None for c in cards) == 2


def test_never_two_from_one_organisation_in_a_row(store):
    for n in range(4):
        add(store, f"Jane {n}", org="Jane Street")
    add(store, "IMC role", org="IMC")
    add(store, "Optiver role", org="Optiver")
    orgs = [c.item.org for c in train.next_cards(store, ["me"], (), "s", TODAY, NOW, n=4)]
    assert all(a != b for a, b in zip(orgs, orgs[1:]))


def test_answered_and_recently_shown_are_not_asked_again_and_the_pool_runs_out(store):
    for n in range(3):
        add(store, f"Role {n}")
    add(store, "Answered", status="dismissed")
    cards = train.next_cards(store, ["me"], (), "s", TODAY, NOW, n=2)
    assert "Answered" not in titles(cards) and len(cards) == 2
    store.log_shown([("me", c.item.id, 0, train.SLOT, None, None) for c in cards], NOW, quiet_for=timedelta(0))
    again = train.next_cards(store, ["me"], (), "s", TODAY, NOW + timedelta(days=1), n=6)
    assert len(again) == 1 and not set(titles(again)) & set(titles(cards))
    store.log_shown([("me", again[0].item.id, 0, train.SLOT, None, None)], NOW, quiet_for=timedelta(0))
    assert train.next_cards(store, ["me"], (), "s", TODAY, NOW + timedelta(days=2), n=6) == []
    assert len(train.next_cards(store, ["me"], (), "s", TODAY, NOW + timedelta(days=8), n=6)) == 3      # a week on, again


def test_the_choice_is_reproducible(store):
    for n in range(10):
        add(store, f"Role {n}")
    a = titles(train.next_cards(store, ["me"], (), "s", TODAY, NOW))
    assert a == titles(train.next_cards(store, ["me"], (), "s", TODAY, NOW))


def test_all_shows_everything_the_feeds_kept_with_no_floor_and_saved_splits_open_and_closed(store):
    add(store, "Strong", score=0.9)
    add(store, "Weak", score=0.1)
    add(store, "Mine", status="saved", days=3)
    add(store, "Applied", status="applied", days=20)
    add(store, "Hidden", status="dismissed")
    add(store, "Gone", status="saved", days=-5)
    suggested = stream.page(store, ["me"], stream.Filters(), today=TODAY)
    everything = stream.page(store, ["me"], stream.Filters(view="all"), today=TODAY)
    saved = stream.page(store, ["me"], stream.Filters(view="saved"), today=TODAY)
    assert {i.title for _, i in suggested.rows} == {"Strong"} and suggested.floor_hid
    assert {i.title for _, i in everything.rows} >= {"Strong", "Weak", "Mine", "Applied"} and "Hidden" not in {i.title for _, i in everything.rows}
    assert [i.title for _, i in saved.rows] == ["Mine", "Applied"]                 # soonest deadline first
    assert [i.title for _, i in saved.closed] == ["Gone"]
    assert stream.counts(store, ["me"], TODAY) == {"all": len(everything.rows), "saved": 2}
