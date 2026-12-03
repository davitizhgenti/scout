"""Atom 1.0 feed. Entries link to the original posting (job boards' link-back terms)."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from pydantic import BaseModel, Field

from opp.core.item import Item, to_iso, utcnow
from opp.core.plugin import Format
from opp.core.registry import format

NS = "http://www.w3.org/2005/Atom"


@format("atom")
class Atom(Format):
    media_type = "application/atom+xml; charset=utf-8"

    class Params(BaseModel):
        title: str = Field("Opportunities", description="Feed title shown by the reader")
        feed_id: str = Field("urn:opportunity-engine:feed", description="Stable feed identifier")
        description_chars: int = Field(2000, description="Characters of the description in each entry summary")

    def render(self, items: list[Item]) -> str:
        ET.register_namespace("", NS)
        feed = ET.Element(f"{{{NS}}}feed")
        _sub(feed, "title", self.params.title)
        _sub(feed, "id", self.params.feed_id)
        _sub(feed, "updated", to_iso(max((i.last_seen or i.first_seen for i in items
                                          if i.last_seen or i.first_seen), default=utcnow())))
        author = ET.SubElement(feed, f"{{{NS}}}author")
        _sub(author, "name", "opportunity-engine")
        for item in items:
            entry = ET.SubElement(feed, f"{{{NS}}}entry")
            _sub(entry, "id", f"urn:opportunity-engine:item:{item.id}")
            _sub(entry, "title", f"{item.title} — {item.org}" if item.org else item.title)
            if item.url:
                ET.SubElement(entry, f"{{{NS}}}link", href=item.url, rel="alternate")
            _sub(entry, "updated", to_iso(item.last_seen or item.first_seen or utcnow()))
            if item.first_seen:
                _sub(entry, "published", to_iso(item.first_seen))
            if item.kind:
                ET.SubElement(entry, f"{{{NS}}}category", term=item.kind)
            for tag in item.tags:
                ET.SubElement(entry, f"{{{NS}}}category", term=tag)
            _sub(entry, "summary", self._summary(item))
        return ET.tostring(feed, encoding="unicode", xml_declaration=True)

    def _summary(self, item: Item) -> str:
        facts = [
            f"Deadline: {item.deadline.isoformat()}" if item.deadline else None,
            f"Location: {item.location}" if item.location else None,
            "Remote" if item.remote else None,
            f"Score: {item.score:.2f}" if item.score is not None else None,
            "Explore pick" if item.explore else None,
        ]
        head = " · ".join(f for f in facts if f)
        return f"{head}\n\n{item.description[: self.params.description_chars]}".strip()


def _sub(parent: ET.Element, tag: str, text: str | None) -> ET.Element:
    el = ET.SubElement(parent, f"{{{NS}}}{tag}")
    el.text = text or ""
    return el
