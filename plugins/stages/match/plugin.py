"""The feed gate: keep the items that belong in this feed, and say why the others do not."""

from __future__ import annotations

import re

import numpy as np
from pydantic import BaseModel, Field

from opp.core.domains import covers
from opp.core.item import Item
from opp.core.plugin import Context, FeedContext, Stage
from opp.core.registry import stage
from opp.core.text import tokenize


def _pattern(term: str) -> re.Pattern:
    return re.compile(rf"(?<![\w+#]){re.escape(term.lower())}(?![\w+#])")


@stage("match")
class Match(Stage):
    class Params(BaseModel):
        similarity: float = Field(0.35, description="With embeddings: how similar (cosine, 0-1) an item must be to the feed's description to match by meaning alone")
        min_word_overlap: int = Field(2, description="Without embeddings, for a feed that has only a description: how many of its distinctive words an item must share")
        require_topic: bool = Field(False, description="Match only on topics, ignoring keywords, organisations and similarity (a strict feed)")

    def __init__(self, params: Params):
        super().__init__(params)
        self._compiled: dict[str, list[tuple[str, re.Pattern]]] | None = None
        self._words: set[str] | None = None

    # -- run -------------------------------------------------------------------------------------

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        feed = ctx.feed
        if feed is None:                       # corpus work has no feed to match against
            return items
        sources = ctx.store.sources_for(i.id for i in items) if feed.source_names is not None else {}
        vectors = self._vectors(items, ctx)
        kept = []
        for item in items:
            why = self.reject(item, feed, sources.get(item.id), vectors, ctx)
            if why is None:
                kept.append(item)
            else:
                ctx.drop(item.id, f"match: {why}")
        return kept

    def reject(self, item: Item, feed: FeedContext, sightings: list[str] | None,
               vectors: tuple | None, ctx: Context) -> str | None:
        """Why the item does not belong in the feed, or None when it does (the winning gate goes in ctx.notes)."""
        if feed.kinds and item.kind not in feed.kinds:
            return f"kind {item.kind or 'unknown'} is not one the feed accepts ({', '.join(feed.kinds)})"
        if feed.source_names is not None:
            reported = {s.split(":", 1)[0] for s in (sightings or [item.source])} | {item.source.split(":", 1)[0]}
            if not reported & feed.source_names:
                return f"source {item.source.split(':', 1)[0]} is not one the feed reads"
        if not feed.has_interests:
            return None
        gate = self._matches(item, feed, vectors, ctx)
        if gate:
            ctx.notes.setdefault(item.id, {})["match"] = gate
            return None
        return "no interest matched (" + self._miss(item, feed, vectors) + ")"

    # -- the gates, cheapest first ------------------------------------------------------------------

    def _matches(self, item: Item, feed: FeedContext, vectors: tuple | None, ctx: Context) -> str | None:
        for chosen in feed.topics:
            for topic in item.topics:
                if covers(chosen, topic):
                    return f"topic {topic}" + (f" (feed chose {chosen})" if chosen != topic else "")
        if self.params.require_topic:
            return None
        text = f"{item.title}\n{item.org or ''}\n{item.description[:3000]}".lower()
        for tier, patterns in self._keywords(feed).items():
            for word, p in patterns:
                if p.search(text):
                    return f"keyword {word!r} (tier {tier})"
        for org in feed.orgs:
            if item.org and _pattern(org).search(item.org.lower()):
                return f"organisation {org}"
        if vectors is not None:
            sim = self._similarity(item, vectors)
            if sim is not None and sim >= self.params.similarity:
                return f"similar to the feed's description ({sim:.2f})"
        elif not (feed.topics or feed.keywords or feed.orgs) and feed.description.strip():
            shared = self._distinctive(feed) & set(tokenize(f"{item.title} {item.org or ''} {item.description[:1500]}"))
            if len(shared) >= self.params.min_word_overlap:
                return f"shares words with the feed's description ({', '.join(sorted(shared)[:5])})"
        return None

    def _miss(self, item: Item, feed: FeedContext, vectors: tuple | None) -> str:
        parts = []
        if feed.topics:
            parts.append(f"item topics {item.topics or 'none'}, feed wants {list(feed.topics)}")
        if feed.keywords:
            parts.append("no keyword hit")
        if vectors is not None and (sim := self._similarity(item, vectors)) is not None:
            parts.append(f"similarity {sim:.2f} < {self.params.similarity}")
        return "; ".join(parts) or "too few words in common with the description"

    def _keywords(self, feed: FeedContext) -> dict[str, list[tuple[str, re.Pattern]]]:
        if self._compiled is None:
            self._compiled = {t: [(w, _pattern(w)) for w in words] for t, words in feed.keywords.items() if t != "negative"}
        return self._compiled

    def _distinctive(self, feed: FeedContext) -> set[str]:
        if self._words is None:
            self._words = {w for w in tokenize(feed.description) if len(w) > 3}
        return self._words

    # -- meaning (only with the ML extra) -----------------------------------------------------------

    @staticmethod
    def _vectors(items: list[Item], ctx: Context) -> tuple | None:
        model = ctx.store.get_meta("embed.model")
        n = (ctx.store.get_meta(ctx.profile_meta_key) or {}).get("n", 0)
        if not model or not n:
            return None
        profile_ids = [f"{ctx.vector_prefix}{k}" for k in range(n)]
        vecs = ctx.store.get_vectors([i.id for i in items] + profile_ids, model)
        profile = np.array([vecs[p] for p in profile_ids if p in vecs])
        return (vecs, profile) if len(profile) else None

    @staticmethod
    def _similarity(item: Item, vectors: tuple) -> float | None:
        vecs, profile = vectors
        v = vecs.get(item.id)
        return None if v is None else float(np.max(profile @ v))
