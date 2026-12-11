"""What Scout measures about itself: progress on your plans, never time spent.

    applications      items you applied to (any outcome counts), in the last 30, 90 and 365 days
    outcomes          interviews, offers, wins and rejections over the last year
    triage_minutes    median time from a digest showing an item to your first answer: lower is better
    goal_mix          the share of what you saved or applied to that served each goal, against your weights
    calibration_gap   how far that mix is from your weights (half the L1 distance: 0 matches, 1 is disjoint)
    missed_deadlines  items you saved whose deadline passed without an application
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Any

from scout.core.item import OUTCOMES, parse_datetime, utcnow
from scout.core.plugin import GoalSpec
from scout.core.store import Store
from scout.core.vocab import APPLIED

KEPT = {"saved"} | APPLIED                 # what counts as acting on an item, for the goal mix


def summary(store: Store, scope: str, feeds: list[str], goals: tuple[GoalSpec, ...] = (),
            now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    year = store.activity(feeds, now - timedelta(days=365))
    applied: dict[str, datetime] = {}
    outcomes = {o: 0 for o in OUTCOMES}
    for row in year:
        at = parse_datetime(row["at"])
        if row["label"] in APPLIED:
            applied.setdefault(row["item_id"], at)
        if row["label"] in OUTCOMES:
            outcomes[row["label"]] += 1
    applications = {f"{days}d": sum(at >= now - timedelta(days=days) for at in applied.values()) for days in (30, 90, 365)}
    waits = [(parse_datetime(answered) - parse_datetime(shown)).total_seconds() / 60
             for shown, answered in store.first_answers(feeds)]
    mix, gap = _goal_mix([r for r in year if parse_datetime(r["at"]) >= now - timedelta(days=90)], goals)
    return {"applications": applications, "outcomes": outcomes,
            "triage_minutes": round(median(waits), 1) if waits else None,
            "goal_mix": mix, "calibration_gap": gap,
            "missed_deadlines": store.saved_past_deadline(feeds, now.date())}


def _goal_mix(rows: list[dict[str, Any]], goals: tuple[GoalSpec, ...]) -> tuple[list[dict[str, Any]], float | None]:
    if not goals:
        return [], None
    counts: dict[str, int] = {g.id: 0 for g in goals}
    acted = {r["item_id"]: json.loads(r["serves"] or "[]") for r in rows if r["label"] in KEPT}
    for serves in acted.values():
        for goal_id in serves:
            if goal_id in counts:
                counts[goal_id] += 1
    total_weight = sum(g.weight for g in goals)
    total = sum(counts.values())
    mix = [{"goal": g.id, "title": g.title or g.id, "target": round(g.weight / total_weight, 3),
            "actual": round(counts[g.id] / total, 3) if total else None} for g in goals]
    gap = round(0.5 * sum(abs(m["target"] - m["actual"]) for m in mix), 3) if total else None
    return mix, gap


def checkin_due(store: Store, scope: str, now: datetime | None = None, every_days: int = 30) -> bool:
    """Whether to ask the monthly question: never asked, or last asked `every_days` ago."""
    answers = store.checkins(scope)
    if not answers:
        return True
    return parse_datetime(answers[-1]["at"]) <= (now or utcnow()) - timedelta(days=every_days)
