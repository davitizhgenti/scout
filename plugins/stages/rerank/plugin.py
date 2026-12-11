"""Compose one feed's list: diversity decay, goal-balanced greedy selection with novelty, stretch and exploration
places. Pure list work over the scores rank wrote; the helpers are in compose.py."""

from __future__ import annotations

import random
from datetime import date
from typing import Callable, ClassVar

import numpy as np
from pydantic import BaseModel, Field

from scout.core.sdk import APPLIED, Context, Item, Stage, stage, tokenize

from .compose import OTHER, Candidate, arm_posteriors, decay, select, thompson

LIKED = {"saved", "up"} | APPLIED
DISLIKED = {"dismissed", "down"}


def arm_of(item: Item) -> str:
    """The exploration arm: the item's first topic, else its kind."""
    return item.topics[0] if item.topics else (item.kind or OTHER)


@stage("rerank")
class Rerank(Stage):
    today: ClassVar[Callable[[], date]] = date.today

    class Params(BaseModel):
        org_decay: float = Field(0.7, ge=0, le=1, description="Each further item from the same organisation is multiplied by this once more")
        source_decay: float = Field(0.9, ge=0, le=1, description="Each further item from the same source is multiplied by this once more")
        diversity: float = Field(0.3, ge=0, description="How much a place is worth less for each item very like one already picked (MMR)")
        calibration: float = Field(0.5, ge=0, le=1, description="How strongly each digest follows your goal weights (0: pure score order)")
        window: int = Field(40, ge=1, description="How many of the best items the greedy composition considers")

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        for item in items:
            item.position, item.slot, item.explore = None, None, False
        open_items = [i for i in items if i.status == "new"]
        if not open_items or ctx.feed is None:
            return items
        goals = {g.id: g.weight for g in ctx.feed.goals}
        digest = ctx.feed.digest
        by_id = {i.id: i for i in open_items}
        cands = decay([Candidate(i.id, i.score or 0.0, (i.org or "").strip().lower(), i.source.split(":")[0],
                                 max(i.serves, key=lambda g: goals.get(g, 0), default=OTHER) if goals else OTHER,
                                 arm_of(i)) for i in open_items],
                      self.params.org_decay, self.params.source_decay)

        stretch_n = digest.stretch if goals else 0
        explore_n = digest.explore
        core_n = max(digest.size - stretch_n - explore_n, 1)
        total = sum(goals.values())
        target = {g: w / total for g, w in goals.items()} if goals else None
        window = cands[: max(self.params.window, 3 * digest.size)]
        core = select(window, core_n, target, self.params.calibration, self.params.diversity, self._similarity(by_id, ctx))
        taken = {c.id for c in core}
        stretch = [c for c in cands if c.id not in taken and c.bucket == OTHER][:stretch_n]
        taken |= {c.id for c in stretch}
        rng = random.Random(f"{ctx.feed.name}:{type(self).today().isoformat()}")
        explore = thompson([c for c in cands if c.id not in taken], explore_n, self._posteriors(ctx), rng)
        taken |= {c.id for c in explore}
        rest = [c for c in cands if c.id not in taken]

        order = [(c, "core") for c in core] + [(c, "stretch") for c in stretch] + [(c, "explore") for c in explore]
        order += [(c, None) for c in rest]
        for position, (c, slot) in enumerate(order, start=1):
            item = by_id[c.id]
            item.position, item.slot, item.explore = position, slot, slot == "explore"
            item.why["list"] = {"adjusted": round(c.adjusted, 4), **({"slot": slot} if slot else {}), **c.notes}
        return items

    @staticmethod
    def _similarity(items: dict[str, Item], ctx: Context) -> Callable[[str, str], float]:
        """Cosine of stored embeddings when there are any, else word overlap (Jaccard) of the titles."""
        model = ctx.store.get_meta("embed.model")
        vectors = ctx.store.get_vectors(list(items), model) if model else {}
        words = {k: set(tokenize(i.title)) for k, i in items.items()}

        def similarity(a: str, b: str) -> float:
            if a in vectors and b in vectors:
                return float(np.dot(vectors[a], vectors[b]))
            union = words[a] | words[b]
            return len(words[a] & words[b]) / len(union) if union else 0.0
        return similarity

    @staticmethod
    def _posteriors(ctx: Context) -> dict[str, tuple[float, float]]:
        latest = ctx.latest_labels()
        known = {i.id: i for i in ctx.known_items(list(latest))}
        return arm_posteriors([(arm_of(known[k]), lab.label in LIKED) for k, lab in latest.items()
                               if k in known and (lab.label in LIKED or lab.label in DISLIKED)])
