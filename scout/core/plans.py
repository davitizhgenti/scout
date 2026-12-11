"""Paths: opportunities used as tools towards a goal.

A **playbook** (config/playbooks/<name>.yaml, or your own in personal/playbooks) says how a kind of goal is usually
reached: ordered steps, each a kind of opportunity in a window of months before the goal's date. A goal that names a
playbook and has a date gets **paths**: the planner fills each step with a real opportunity from the profile's feeds.
You follow one; when an item on it closes, is dismissed or rejects you, the path is replanned on the next look, keeping
the steps you already acted on.

Playbooks hold the knowledge no data set has ("a summer school makes a fellowship application stronger"); the planner
only searches. Both are plain and inspectable: no model invents a step.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from scout.core.feeds import NAME, FeedError, FeedSet, _brief, _layers
from scout.core.item import KINDS
from scout.core.plugin import Candidate, GoalSpec, Plan, PlanRequest, PlaybookSpec, Planner, StepSpec
from scout.core.store import FeedQuery, Store
from scout.core.vocab import APPLIED

BROKEN = {"dismissed", "rejected"}          # a step whose item ended like this is planned again


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="A short name for the step")
    title: str = Field("", description="What the step is for, in plain words")
    kinds: list[str] = Field([], description="Kinds of opportunity that fill it; empty = any")
    topics: list[str] = Field([], description="Topics it must be about; empty = any")
    window: tuple[int, int] = Field(description="Months relative to the goal's date when its deadline should fall: [from, to], e.g. [-18, -9]")
    optional: bool = Field(False, description="A path may leave it out")
    effort: float = Field(1.0, gt=0, description="How much work it is next to an ordinary application")

    @field_validator("kinds")
    @classmethod
    def _kinds(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - set(KINDS))
        if unknown:
            raise ValueError(f"unknown kinds {unknown}")
        return v

    @field_validator("window")
    @classmethod
    def _window(cls, v: tuple[int, int]) -> tuple[int, int]:
        if v[0] > v[1]:
            raise ValueError("the window's start must come before its end")
        return v


class Playbook(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    description: str = ""
    steps: list[Step] = Field(min_length=1)

    def spec(self, name: str) -> PlaybookSpec:
        return PlaybookSpec(name, self.title, tuple(StepSpec(s.id, s.title or s.id, tuple(s.kinds), tuple(s.topics),
                                                             tuple(s.window), s.optional, s.effort) for s in self.steps))


def load_playbooks(shared: Path, personal: Path | None) -> dict[str, Playbook]:
    """Every playbook, shared and personal (a personal one replaces the shared one of the same name)."""
    out: dict[str, Playbook] = {}
    problems = []
    for name, _, label, body in _layers(shared, personal, "playbooks", [], "playbook"):
        try:
            out[name] = Playbook.model_validate(body())
        except (FeedError, ValidationError) as exc:
            problems.append(f"playbook {label}: {_brief(exc)}")
    if problems:
        raise FeedError("\n".join(problems))
    return out


@dataclass
class GoalPaths:
    goal: GoalSpec
    playbook: str | None
    problem: str = ""                       # why there are no paths (no date, no playbook ...)
    following: dict[str, Any] | None = None
    suggestions: list[Plan] | None = None
    replanned: str = ""                     # why the followed path just changed


def candidates(store: Store, feeds: list[str], today: date) -> list[Candidate]:
    """What the profile's feeds keep and is still open, plus everything already acted on (dismissed too, so a broken
    step can say why); each item once, at its best. The planner skips the closed ones itself."""
    found: dict[str, Candidate] = {}
    for feed in feeds:
        items = store.active_feed_items(feed, today)
        for status in sorted(APPLIED | {"saved", "dismissed"}):
            items += store.feed_view(feed, FeedQuery(status=status, everything=True, limit=500, today=today))
        for i in items:
            c = Candidate(i.id, i.title, i.kind, tuple(i.topics), i.deadline, i.starts, i.score or 0.0, tuple(i.serves),
                          i.status, i.url)
            if i.id not in found or c.score > found[i.id].score:
                found[i.id] = c
    return list(found.values())


def paths(store: Store, feedset: FeedSet, profile: str, playbooks: dict[str, Playbook], planner: Planner,
          today: date | None = None) -> list[GoalPaths]:
    """For each of the profile's goals: the path you follow (replanned if a step broke), or a few to choose from."""
    today = today or date.today()
    definition = feedset.profiles.get(profile)
    if definition is None:
        raise KeyError(f"no profile {profile!r}")
    feeds = [f.name for f in feedset if f.profile_name == profile]
    pool = candidates(store, feeds, today)
    by_id = {c.id: c for c in pool}
    out = []
    for goal in (g.spec() for g in definition.goals):
        entry = GoalPaths(goal, goal.playbook)
        if not goal.playbook:
            entry.problem = "give this goal a playbook to see paths"
        elif goal.playbook not in playbooks:
            entry.problem = f"no playbook {goal.playbook!r} (known: {', '.join(sorted(playbooks)) or 'none'})"
        elif goal.target_date is None:
            entry.problem = "give this goal a date: paths work back from it"
        else:
            spec = playbooks[goal.playbook].spec(goal.playbook)
            followed = store.followed_plan(profile, goal.id)
            if followed is not None:
                entry.following, entry.replanned = _keep_on_track(store, profile, goal, spec, followed, pool, by_id,
                                                                  planner, today)
            else:
                entry.suggestions = planner.plan(PlanRequest(goal, spec, tuple(pool), today))
        out.append(entry)
    return out


def _keep_on_track(store: Store, profile: str, goal: GoalSpec, spec: PlaybookSpec, followed: dict[str, Any],
                   pool: list[Candidate], by_id: dict[str, Candidate], planner: Planner,
                   today: date) -> tuple[dict[str, Any], str]:
    """The followed path, or a new one if a step's item closed or ended badly; steps you acted on stay."""
    broken = []
    for step, item in followed["steps"]:
        c = by_id.get(item) if item else None
        if item and (c is None or c.status in BROKEN or (c.status not in APPLIED and c.deadline and c.deadline < today)):
            broken.append((step, item, "closed" if c is None or c.status not in BROKEN else c.status))
    gaps = [step for step, item in followed["steps"] if item is None]
    if not broken and not (gaps and pool):
        return followed, ""
    fixed = tuple((step, item) for step, item in followed["steps"]
                  if item and by_id.get(item) and by_id[item].status in APPLIED | {"saved"})
    best = next(iter(planner.plan(PlanRequest(goal, spec, tuple(pool), today, fixed))), None)
    if best is None or [list(s) for s in best.steps] == [list(s) for s in followed["steps"]]:
        return followed, ""
    note = "; ".join(f"step {step} changed: {by_id[item].title if item in by_id else 'its item'} was {why}"
                     for step, item, why in broken) or "a step that was empty can now be filled"
    plan_id = store.follow_plan(profile, goal.id, spec.id, list(best.steps), best.score, replanned_from=followed["id"],
                                note=note)
    return store.followed_plan(profile, goal.id) | {"id": plan_id}, note
