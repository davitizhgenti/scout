"""Tag each item with the ids of the profile's goals it serves (`serves`), and note what matched for the why line."""

from __future__ import annotations

import re

import numpy as np
from pydantic import BaseModel, Field

from scout.core.sdk import Context, GoalSpec, Item, Stage, covers, stage


def _pattern(term: str) -> re.Pattern:
    return re.compile(rf"(?<![\w+#]){re.escape(term.lower())}(?![\w+#])")


def serves(item: Item, goal: GoalSpec, patterns: list[tuple[str, re.Pattern]]) -> str | None:
    """What makes `item` serve `goal` (a topic or a word), or None. Kind is a precondition, not a reason."""
    if goal.kinds and item.kind not in goal.kinds:
        return None
    if not goal.topics and not goal.keywords:
        return f"kind {item.kind}" if item.kind else "any kind"
    for wanted in goal.topics:
        for topic in item.topics:
            if covers(wanted, topic):
                return f"topic {topic}"
    text = f"{item.title}\n{item.org or ''}\n{item.description}".lower()
    for term, pattern in patterns:
        if pattern.search(text):
            return f"'{term}'"
    return None


@stage("goals")
class Goals(Stage):
    class Params(BaseModel):
        similarity: float = Field(0.45, description="With embeddings: how similar (cosine) an item must be to a goal's title and words to serve it by meaning alone")

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        goals = ctx.feed.goals if ctx.feed else ()
        compiled = {g.id: [(t, _pattern(t)) for t in g.keywords] for g in goals}
        similar = self._similar(items, goals, ctx)
        for item in items:
            reasons = {g.id: why for g in goals if (why := serves(item, g, compiled[g.id])) is not None}
            for g in goals:
                if g.id not in reasons and (item.id, g.id) in similar and (not g.kinds or item.kind in g.kinds):
                    reasons[g.id] = "similar to the goal"
            item.serves = sorted(reasons)
            if reasons:
                ctx.notes.setdefault(item.id, {})["serves"] = reasons
        return items

    def _similar(self, items: list[Item], goals, ctx: Context) -> set[tuple[str, str]]:
        """(item, goal) pairs whose embeddings are close; empty without the ML extra's vectors."""
        model = ctx.store.get_meta("embed.model")
        if not model or not goals:
            return set()
        keys = {ctx.goal_vector_key(g.id): g.id for g in goals}
        vectors = ctx.store.get_vectors([i.id for i in items] + list(keys), model)
        return {(i.id, goal) for key, goal in keys.items() if key in vectors for i in items
                if i.id in vectors and float(np.dot(vectors[i.id], vectors[key])) >= self.params.similarity}
