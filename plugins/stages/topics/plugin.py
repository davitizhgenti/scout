"""Tag items with the topics their text is about, from the vocabulary in config/domains.yaml."""

from __future__ import annotations

from pydantic import BaseModel, Field

from opp.core.domains import DomainTree
from opp.core.item import Item
from opp.core.plugin import Context, Stage
from opp.core.registry import stage


@stage("topics")
class Topics(Stage):
    preview = True

    class Params(BaseModel):
        domains: str = Field("config/domains.yaml", description="The topic vocabulary: a tree of domains with keywords")
        min_score: int = Field(2, description="Score a topic needs to be assigned: a keyword in the title, organisation or tags counts 3, "
                                              "each distinct keyword in the description counts 1")
        max_topics: int = Field(4, description="Most topics assigned to one item, best scoring first")

    def __init__(self, params: Params):
        super().__init__(params)
        self._tree: DomainTree | None = None
        self._missing = False

    def tree(self, ctx: Context) -> DomainTree | None:
        if self._tree is None and not self._missing:
            path = ctx.path(self.params.domains)
            if path.exists():
                self._tree = DomainTree.load(path)
            else:
                ctx.log.warning("topic vocabulary %s not found; items get no topics", path)
                self._missing = True
        return self._tree

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        tree = self.tree(ctx)
        if tree is None:
            return items
        for item in items:
            scores = tree.scores(item.title, f"{item.org or ''}\n{' '.join(item.tags)}", item.description)
            ranked = sorted((t for t, s in scores.items() if s >= self.params.min_score), key=lambda t: (-scores[t], t))
            item.topics = list(dict.fromkeys([*item.topics, *ranked[: self.params.max_topics]]))
        return items
