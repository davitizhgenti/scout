"""Composing a list from scored items: plain functions over plain values, each testable alone.

    decay        the n-th item from the same organisation (or source) counts a little less: no wall of one employer
    select       greedy: each next item is the best trade of score, novelty (MMR) and goal balance (calibration)
    thompson     exploration: one Beta arm per topic, sampled; the winning arms each send their best untried item
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Callable

OTHER = "_other"            # the bucket of items that serve none of the goals


@dataclass
class Candidate:
    id: str
    score: float
    org: str = ""
    source: str = ""
    bucket: str = OTHER     # the goal it counts towards (its highest-weight goal), or OTHER
    arm: str = OTHER        # the exploration arm: its first topic, else its kind
    adjusted: float = 0.0
    notes: dict = field(default_factory=dict)


def decay(cands: list[Candidate], org: float, source: float) -> list[Candidate]:
    """Best first; each further item from an organisation already seen is multiplied by `org` once more (and by
    `source` for the source), like the author-diversity rule of social feeds."""
    seen_org: dict[str, int] = {}
    seen_source: dict[str, int] = {}
    for c in sorted(cands, key=lambda c: -c.score):
        n_org = seen_org.get(c.org, 0) if c.org else 0
        n_src = seen_source.get(c.source, 0)
        c.adjusted = c.score * (org ** n_org) * (source ** n_src)
        if c.org:
            seen_org[c.org] = n_org + 1
        seen_source[c.source] = n_src + 1
    return sorted(cands, key=lambda c: -c.adjusted)


def kl(target: dict[str, float], counts: dict[str, int], alpha: float = 0.01) -> float:
    """KL(target ‖ list mix), the list mix smoothed towards the target so it is never zero (Steck 2018)."""
    total = sum(counts.values())
    out = 0.0
    for bucket, p in target.items():
        if p <= 0:
            continue
        q = (1 - alpha) * (counts.get(bucket, 0) / total if total else 0.0) + alpha * p
        out += p * math.log(p / q)
    return out


def select(cands: list[Candidate], k: int, target: dict[str, float] | None, calibration: float,
           diversity: float, similarity: Callable[[str, str], float]) -> list[Candidate]:
    """Pick `k` items one at a time, each maximising the list's
        (1 - calibration) · Σ score − calibration · k · KL(goal mix ‖ list mix)
    minus diversity · its highest similarity to an item already picked. KL is scaled by k so a whole list's balance
    weighs as much as its scores. Without a target (no goals) the calibration term is off; with diversity 0 too it is
    plain score order."""
    pool = list(cands)
    picked: list[Candidate] = []
    counts: dict[str, int] = {}
    cal = calibration if target else 0.0
    while pool and len(picked) < k:
        def gain(c: Candidate) -> float:
            value = (1 - cal) * c.adjusted
            if cal:
                value -= cal * k * kl(target, {**counts, c.bucket: counts.get(c.bucket, 0) + 1})
            if diversity and picked:
                value -= diversity * max(similarity(c.id, p.id) for p in picked)
            return value
        best = max(pool, key=gain)
        pool.remove(best)
        picked.append(best)
        counts[best.bucket] = counts.get(best.bucket, 0) + 1
    return picked


def arm_posteriors(outcomes: list[tuple[str, bool]]) -> dict[str, tuple[float, float]]:
    """Beta(1 + liked, 1 + not liked) per arm, from (arm, liked) pairs of labelled items."""
    post: dict[str, list[float]] = {}
    for arm, liked in outcomes:
        a = post.setdefault(arm, [1.0, 1.0])
        a[0 if liked else 1] += 1
    return {arm: (a, b) for arm, (a, b) in post.items()}


def thompson(cands: list[Candidate], n: int, posteriors: dict[str, tuple[float, float]], rng: random.Random,
             draws: int = 200) -> list[Candidate]:
    """`n` exploration picks: sample a success rate per arm, take the best item of each winning arm in turn.
    Each pick's `notes["propensity"]` is how often its arm wins the first draw, estimated over `draws` samples."""
    arms: dict[str, list[Candidate]] = {}
    for c in sorted(cands, key=lambda c: -c.adjusted):
        arms.setdefault(c.arm, []).append(c)
    if not arms or n <= 0:
        return []

    def sample() -> list[str]:
        theta = {arm: rng.betavariate(*posteriors.get(arm, (1.0, 1.0))) for arm in arms}
        return sorted(arms, key=lambda a: -theta[a])

    wins: dict[str, int] = {}
    for _ in range(draws):
        first = sample()[0]
        wins[first] = wins.get(first, 0) + 1
    picks: list[Candidate] = []
    for arm in sample():
        if len(picks) >= n:
            break
        best = arms[arm][0]
        best.notes["propensity"] = round(max(wins.get(arm, 0), 1) / draws, 4)
        best.notes["arm"] = arm
        picks.append(best)
    return picks
