"""The topic vocabulary: what an opportunity is *about*, as opposed to what kind of thing it is.

`config/domains.yaml` is a tree of domains (`finance` > `quant`); a topic is addressed by its dotted
path (`finance.quant`). The `topics` stage tags every item with the topics its text matches, and
feeds choose the topics they care about. Choosing `finance` covers everything below it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import yaml
from pydantic import BaseModel, Field, field_validator

ID = re.compile(r"^[a-z][a-z0-9_]*$")


class Domain(BaseModel):
    title: str = Field(description="Human name")
    description: str = Field("", description="One sentence saying what belongs here; used to match by meaning when embeddings exist")
    keywords: list[str] = Field([], description="Words and phrases that signal the topic, matched whole-word, case-insensitively")
    children: dict[str, "Domain"] = Field({}, description="Narrower topics")

    @field_validator("children")
    @classmethod
    def _ids(cls, value: dict[str, "Domain"]) -> dict[str, "Domain"]:
        bad = [k for k in value if not ID.match(k)]
        if bad:
            raise ValueError(f"topic ids are lowercase letters, digits and underscores: {bad}")
        return value


@dataclass(frozen=True)
class Topic:
    id: str                       # finance.quant
    title: str
    description: str
    keywords: tuple[str, ...]
    parent: str | None


def covers(chosen: str, topic: str) -> bool:
    """Whether choosing `chosen` includes `topic`: the same topic, or anything below it."""
    return topic == chosen or topic.startswith(chosen + ".")


@dataclass
class DomainTree:
    topics: dict[str, Topic] = field(default_factory=dict)
    _patterns: dict[str, list[tuple[str, re.Pattern]]] = field(default_factory=dict, repr=False)

    @classmethod
    def load(cls, path: str | Path) -> DomainTree:
        data = yaml.safe_load(Path(path).read_text()) or {}
        roots = data.get("domains")
        if not isinstance(roots, dict):
            raise ValueError(f"{path}: expected a `domains:` mapping")
        tree = cls()
        for key, raw in roots.items():
            if not ID.match(key):
                raise ValueError(f"{path}: topic id {key!r} must be lowercase letters, digits and underscores")
            tree._add(key, Domain.model_validate(raw), None)
        return tree

    def _add(self, topic_id: str, domain: Domain, parent: str | None) -> None:
        keywords = tuple(dict.fromkeys(k.lower() for k in domain.keywords))
        self.topics[topic_id] = Topic(topic_id, domain.title, domain.description, keywords, parent)
        self._patterns[topic_id] = [(k, re.compile(rf"(?<![\w+#]){re.escape(k)}(?![\w+#])")) for k in keywords]
        for child_id, child in domain.children.items():
            self._add(f"{topic_id}.{child_id}", child, topic_id)

    def known(self, topic_id: str) -> bool:
        return topic_id in self.topics

    def expand(self, chosen: Iterable[str]) -> set[str]:
        """Every topic covered by the chosen ones: each of them and everything beneath."""
        chosen = list(chosen)
        return {t for t in self.topics if any(covers(c, t) for c in chosen)}

    def scores(self, title: str, extra: str, description: str, *, title_weight: int = 3, cap: int = 5) -> dict[str, int]:
        """A relevance score per topic: each distinct keyword in the title or extra text (organisation, tags)
        counts `title_weight`; each distinct keyword in the description counts 1, up to `cap`."""
        head, body = f"{title}\n{extra}".lower(), description.lower()
        out: dict[str, int] = {}
        for topic_id, patterns in self._patterns.items():
            in_head = sum(1 for _, p in patterns if p.search(head))
            in_body = sum(1 for k, p in patterns if p.search(body) and not (p.search(head)))
            score = in_head * title_weight + min(in_body, cap)
            if score:
                out[topic_id] = score
        return out
