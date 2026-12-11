"""Tag each item with the ids of the profile's goals it serves (`serves`), and note what matched for the why line."""

from __future__ import annotations

import re

from pydantic import BaseModel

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
        pass

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        goals = ctx.feed.goals if ctx.feed else ()
        compiled = {g.id: [(t, _pattern(t)) for t in g.keywords] for g in goals}
        for item in items:
            reasons = {g.id: why for g in goals if (why := serves(item, g, compiled[g.id])) is not None}
            item.serves = sorted(reasons)
            if reasons:
                ctx.notes.setdefault(item.id, {})["serves"] = reasons
        return items
