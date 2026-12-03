"""Merge reports of the same opportunity from several places.

1. Same canonical URL (same ID) -> same item.
2. SimHash over normalised title + org within `simhash_bits` -> same item.
3. If vectors exist: cosine >= `cosine` with an item from the same org or with a
   deadline within `deadline_days` -> same item.

Fuzzy matches (2 and 3) only merge reports from different sources whose known
countries agree, so one firm's identical titles in two offices stay separate.

A merge keeps the earliest first_seen and every sighting, prefers fields from
official sources (and, between equals, from the newest report, so an updated posting
replaces its old text) and fills gaps from the others.
"""

from __future__ import annotations

import copy
import hashlib
import re
from datetime import date

import numpy as np
from pydantic import BaseModel, Field

from opp.core.item import Item
from opp.core.plugin import Context, Stage
from opp.core.registry import stage
from opp.core.text import tokenize

OFFICIAL = ["greenhouse", "lever", "ashby", "recurring", "codeforces", "clist", "ingest"]
_FILL = ("org", "kind", "description", "location", "country", "remote", "deadline", "starts")


def simhash(text: str) -> int:
    """64-bit SimHash over word unigrams and bigrams."""
    tokens = tokenize(text, stopwords=False)
    features = tokens + [f"{a} {b}" for a, b in zip(tokens, tokens[1:])]
    weights = [0] * 64
    for feature in features:
        h = int.from_bytes(hashlib.md5(feature.encode()).digest()[:8], "big")
        for bit in range(64):
            weights[bit] += 1 if h >> bit & 1 else -1
    return sum(1 << bit for bit in range(64) if weights[bit] > 0)


def dedup_key(item: Item) -> str:
    title = re.sub(r"(?<=[^\W\d])(20\d\d)\b", r" \1", item.title)   # "Intern2027" == "Intern 2027"
    return f"{title} {item.org or ''}"


class _HashIndex:
    """SimHashes in a growable uint64 array, searched by Hamming distance in NumPy."""

    def __init__(self) -> None:
        self._hashes = np.zeros(1024, dtype=np.uint64)
        self._ids: list[str] = []

    def add(self, value: int, item_id: str) -> None:
        n = len(self._ids)
        if n == len(self._hashes):
            self._hashes = np.concatenate([self._hashes, np.zeros(n, dtype=np.uint64)])
        self._hashes[n] = np.uint64(value)
        self._ids.append(item_id)

    def within(self, value: int, max_bits: int) -> list[str]:
        """IDs within `max_bits` Hamming distance, nearest first."""
        n = len(self._ids)
        if not n:
            return []
        xor = self._hashes[:n] ^ np.uint64(value)
        distances = np.unpackbits(xor.view(np.uint8).reshape(n, 8), axis=1).sum(axis=1)
        hits = np.flatnonzero(distances <= max_bits)
        return [self._ids[i] for i in hits[np.argsort(distances[hits], kind="stable")]]


class _VectorIndex:
    """Unit vectors searched by brute-force cosine; milliseconds at a few thousand items."""

    def __init__(self) -> None:
        self._rows: list[np.ndarray] = []
        self._ids: list[str] = []
        self._matrix: np.ndarray | None = None

    def add(self, vec: np.ndarray, item_id: str) -> None:
        self._rows.append(vec)
        self._ids.append(item_id)
        self._matrix = None

    def similar(self, vec: np.ndarray, threshold: float) -> list[tuple[str, float]]:
        if not self._rows:
            return []
        if self._matrix is None:
            self._matrix = np.vstack(self._rows)
        sims = self._matrix @ vec
        order = np.argsort(-sims)
        return [(self._ids[i], float(sims[i])) for i in order if sims[i] >= threshold]


@stage("dedup")
class Dedup(Stage):
    class Params(BaseModel):
        simhash_bits: int = Field(3, description="Largest Hamming distance between 64-bit SimHashes of title and organisation that still counts as the same posting")
        cosine: float = Field(0.92, description="Embedding similarity above which two postings may be the same (needs the embed stage); also requires the same organisation or a close deadline")
        deadline_days: int = Field(14, description="Deadlines this many days apart count as close, for the cosine rule")
        official: list[str] = Field(OFFICIAL, description="Source plugins whose fields win when postings are merged, over aggregators")

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        known: dict[str, Item] = {i.id: i for i in ctx.store.all_items()}
        hashes = _HashIndex()
        for item in known.values():
            hashes.add(item.simhash if item.simhash is not None else simhash(dedup_key(item)), item.id)

        model = ctx.store.get_meta("embed.model")
        vectors: dict[str, np.ndarray] = {}
        index = _VectorIndex()
        if model:
            vectors = ctx.store.get_vectors(list(known) + [i.id for i in items], model)
            for item_id in known:
                if item_id in vectors:
                    index.add(vectors[item_id], item_id)

        out: dict[str, Item] = {}
        merged = 0
        for item in items:
            item.simhash = simhash(dedup_key(item))
            match = self._match(item, known, hashes, index, vectors)
            if match is None:
                out[item.id] = known[item.id] = item
                hashes.add(item.simhash, item.id)
                if item.id in vectors:
                    index.add(vectors[item.id], item.id)
            else:
                base = out.get(match) or known[match]
                out[match] = known[match] = self.merge(base, item)
                merged += 1
        if merged:
            ctx.log.info("merged %d duplicate reports", merged)
        return list(out.values())

    def _match(self, item: Item, known: dict[str, Item], hashes: _HashIndex,
               index: _VectorIndex, vectors: dict[str, np.ndarray]) -> str | None:
        if item.id in known:
            return item.id
        for other_id in hashes.within(item.simhash, self.params.simhash_bits):
            if _compatible(item, known[other_id]):
                return other_id
        if item.id in vectors:
            for other_id, _ in index.similar(vectors[item.id], self.params.cosine):
                if _compatible(item, known[other_id]) and self._related(item, known[other_id]):
                    return other_id
        return None

    def _related(self, a: Item, b: Item) -> bool:
        if a.org and b.org and a.org.lower() == b.org.lower():
            return True
        return _close(a.deadline, b.deadline, self.params.deadline_days)

    def _official(self, item: Item) -> bool:
        return item.source.split(":", 1)[0] in self.params.official

    def merge(self, existing: Item, incoming: Item) -> Item:
        """Combine two reports; the result keeps the existing id. (Status is a per-feed matter and is not touched here.)"""
        primary, other = existing, incoming
        if self._official(incoming) != self._official(existing):
            if self._official(incoming):
                primary, other = incoming, existing
        elif _newer(incoming, existing):
            primary, other = incoming, existing    # same rank: the fresher report is the truer one
        result = copy.deepcopy(primary)
        for name in _FILL:
            if getattr(result, name) in (None, ""):
                setattr(result, name, getattr(other, name))
        result.id = existing.id
        result.simhash = existing.simhash if existing.simhash is not None else incoming.simhash
        result.level = sorted(set(primary.level) | set(other.level))
        result.tags = list(dict.fromkeys(primary.tags + other.tags))
        result.topics = list(dict.fromkeys(primary.topics + other.topics))
        result.eligibility = {**other.eligibility, **primary.eligibility}
        result.first_seen = _earliest(existing.first_seen, incoming.first_seen)
        result.last_seen = max((t for t in (existing.last_seen, incoming.last_seen) if t), default=None)
        result.sightings = existing.sightings + incoming.sightings
        return result


def _newer(a: Item, b: Item) -> bool:
    """Whether `a` was reported at or after `b` (ties go to `a`, the later arrival)."""
    return (a.last_seen or a.first_seen) is None or (b.last_seen or b.first_seen) is None \
        or (a.last_seen or a.first_seen) >= (b.last_seen or b.first_seen)


def _compatible(a: Item, b: Item) -> bool:
    """Whether a fuzzy match may merge two reports. One source never lists the same
    posting twice under different URLs, so equal titles from one source are distinct
    postings (usually the same role in another office); known, different countries
    also mean different postings."""
    if a.source == b.source:
        return False
    return not (a.country and b.country and a.country != b.country)


def _close(a: date | None, b: date | None, days: int) -> bool:
    return a is not None and b is not None and abs((a - b).days) <= days


def _earliest(*values):
    present = [v for v in values if v]
    return min(present) if present else None
