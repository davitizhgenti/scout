"""Sentence embeddings (ML extra). Each item is embedded once per model and cached
in the `vectors` table; the profile is embedded per paragraph under `__profile__:<n>`.

Without sentence-transformers installed this stage does nothing, and dedup and
rank fall back to SimHash and BM25.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

import numpy as np
from pydantic import BaseModel, Field

from opp.core.item import Item
from opp.core.plugin import Context, Stage
from opp.core.registry import stage


def profile_paragraphs(profile: str) -> list[str]:
    """Bullets and paragraphs of the interest text that carry content (headings dropped)."""
    parts = re.split(r"\n\s*\n|\n\s*[-*]\s+", profile)
    out = []
    for part in parts:
        text = re.sub(r"^#+.*$", "", part, flags=re.M).strip(" -*\n")
        if len(text.split()) >= 4:
            out.append(re.sub(r"\s+", " ", text))
    return out


def item_text(item: Item, chars: int) -> str:
    return ". ".join(p for p in (item.title, item.org or "", item.description[:chars]) if p)


@stage("embed")
class Embed(Stage):
    class Params(BaseModel):
        model: str = Field("sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", description="Sentence-transformer model; the multilingual one reads Dutch, German and Bulgarian")
        chars: int = Field(600, description="Characters of the description encoded after title and organisation (the model reads about 128 tokens)")
        batch_size: int = Field(32, description="Items encoded per batch")

    def __init__(self, params: Params):
        super().__init__(params)
        self._model: Any = None
        self._unavailable = False

    def _encoder(self, ctx: Context) -> Any:
        if self._model is None and not self._unavailable:
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError:
                ctx.log.warning("sentence-transformers is not installed; embed is disabled")
                self._unavailable = True
                return None
            ctx.log.info("loading %s on %s", self.params.model, ctx.device)
            self._model = SentenceTransformer(self.params.model, device=ctx.device)
        return self._model

    def encode(self, texts: list[str], ctx: Context) -> np.ndarray | None:
        model = self._encoder(ctx)
        if model is None or not texts:
            return None
        return np.asarray(model.encode(texts, batch_size=self.params.batch_size,
                                       normalize_embeddings=True, show_progress_bar=False),
                          dtype=np.float32)

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        if self._encoder(ctx) is None:
            return items
        name = self.params.model
        self.prepare_feed(ctx)
        known = ctx.store.vector_ids(name)
        todo = {i.id: i for i in items if i.id not in known}
        if todo:
            vectors = self.encode([item_text(i, self.params.chars) for i in todo.values()], ctx)
            ctx.store.put_vectors(name, dict(zip(todo, vectors)))
            ctx.log.info("embedded %d items", len(todo))
        ctx.store.set_meta("embed.model", name)
        return items

    def prepare_feed(self, ctx: Context) -> None:
        """Encode this scope's interest text (a feed's, or the legacy profile) under its own keys."""
        if self._encoder(ctx) is None:
            return
        paragraphs = profile_paragraphs(ctx.profile)
        digest = hashlib.sha1(f"{self.params.model}\n{ctx.profile}".encode()).hexdigest()
        if not paragraphs or ctx.store.get_meta(ctx.profile_meta_key) == {"hash": digest, "n": len(paragraphs)}:
            return
        vectors = self.encode(paragraphs, ctx)
        ctx.store.put_vectors(self.params.model,
                              {f"{ctx.vector_prefix}{n}": v for n, v in enumerate(vectors)})
        ctx.store.set_meta(ctx.profile_meta_key, {"hash": digest, "n": len(paragraphs)})
        ctx.store.set_meta("embed.model", self.params.model)
