"""Plans as a beam search over a deadline-ordered graph of opportunities: each step of a playbook takes an item whose
deadline is in the step's window and not before the previous step's item."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date

from pydantic import BaseModel, Field

from scout.core.sdk import Candidate, Plan, PlanRequest, Planner, StepSpec, covers, planner

CLOSED = {"dismissed", "rejected"}
DONE = {"applied", "interview", "accepted", "won"}


def add_months(day: date, months: int) -> date:
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def fits(c: Candidate, step: StepSpec, start: date, end: date, today: date) -> bool:
    if c.status in CLOSED or c.deadline is None or not (start <= c.deadline <= end) or c.deadline < today:
        return False
    if step.kinds and c.kind not in step.kinds:
        return False
    return not step.topics or any(covers(want, t) for want in step.topics for t in c.topics)


@dataclass(frozen=True)
class _Path:
    steps: tuple[tuple[str, str | None], ...] = ()
    last: date | None = None
    score: float = 0.0

    def used(self) -> set[str]:
        return {item for _, item in self.steps if item}


@planner("beam")
class Beam(Planner):
    class Params(BaseModel):
        width: int = Field(20, ge=1, description="Partial paths kept after each step")
        paths: int = Field(3, ge=1, description="Paths returned, best first, each different from the others")
        options: int = Field(12, ge=1, description="Best candidates tried for each step")
        goal_bonus: float = Field(0.2, description="Added for an item that serves the goal itself")
        gap_penalty: float = Field(0.5, description="Taken for a required step nothing fits yet")
        skip_penalty: float = Field(0.1, description="Taken for leaving out an optional step")
        effort_weight: float = Field(0.05, description="Taken per unit of a step's effort above 1")
        overlap: float = Field(0.5, ge=0, le=1, description="Paths sharing more than this share of their items count as the same")

    def plan(self, request: PlanRequest) -> list[Plan]:
        p = self.params
        target = request.goal.target_date
        fixed = dict(request.fixed)
        by_id = {c.id: c for c in request.candidates}
        beam = [_Path()]
        for step in request.playbook.steps:
            start, end = add_months(target, step.window[0]), add_months(target, step.window[1])
            pinned = by_id.get(fixed.get(step.id, ""))
            options = [pinned] if pinned else sorted(
                (c for c in request.candidates if fits(c, step, start, end, request.today)),
                key=lambda c: -c.score)[: p.options]
            grown: list[_Path] = []
            for path in beam:
                took = False
                for c in options:
                    if c.id in path.used() or (not pinned and path.last and c.deadline < path.last):
                        continue
                    value = c.score + (p.goal_bonus if request.goal.id in c.serves else 0.0)
                    value -= p.effort_weight * max(step.effort - 1, 0)
                    grown.append(_Path(path.steps + ((step.id, c.id),), c.deadline or path.last, path.score + value))
                    took = True
                if step.optional:
                    grown.append(_Path(path.steps + ((step.id, None),), path.last, path.score - p.skip_penalty))
                elif not took:
                    grown.append(_Path(path.steps + ((step.id, None),), path.last, path.score - p.gap_penalty))
            beam = sorted(grown, key=lambda x: -x.score)[: p.width]
        return [Plan(path.steps, round(path.score, 4), self._why(path, request)) for path in self._distinct(beam)]

    def _distinct(self, paths: list[_Path]) -> list[_Path]:
        chosen: list[_Path] = []
        for path in paths:
            items = path.used()
            if all(_overlap(items, other.used()) <= self.params.overlap for other in chosen) and \
                    all(path.steps != other.steps for other in chosen):
                chosen.append(path)
            if len(chosen) == self.params.paths:
                break
        return chosen

    @staticmethod
    def _why(path: _Path, request: PlanRequest) -> str:
        required = [s for s in request.playbook.steps if not s.optional]
        filled = sum(1 for step, item in path.steps if item)
        gaps = [step for step, item in path.steps if item is None and step in {s.id for s in required}]
        return f"{filled} of {len(path.steps)} steps filled" + (f"; nothing fits {', '.join(gaps)} yet" if gaps else "")


def _overlap(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 1.0
