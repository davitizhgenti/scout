"""Greenhouse public Job Board API (no key). Tries the EU host when a board is not on the US one."""

from __future__ import annotations

from pydantic import BaseModel, Field

from opp.core.feed import Feed
from opp.core.item import Item, parse_date
from opp.core.plugin import Reader
from opp.core.registry import source

from opp_plugins.connectors.json_api.reader import JsonReader

from .schema import Record

HOSTS = ("https://boards-api.greenhouse.io/v1/boards", "https://boards-api.eu.greenhouse.io/v1/boards")
INTERNSHIP = ("internship", "intern")           # Employment Type values that mean an internship


@source("greenhouse")
class Greenhouse(Feed):
    Record = Record

    class Params(BaseModel):
        boards: list[str] = Field(description="Board slugs, the last part of boards.greenhouse.io/<slug>")

    def reader(self) -> Reader:
        # A board missing on the US host is tried on the EU host; the host that answers is remembered.
        return JsonReader(f"{HOSTS[0]}/{{target}}/jobs", fallbacks=[f"{HOSTS[1]}/{{target}}/jobs"],
                          targets=self.params.boards, params={"content": "true"}, items="jobs", annotate="board")

    def to_item(self, r: Record) -> Item:
        meta = {m.name: m.value for m in r.metadata if isinstance(m.value, (str, int, float)) and m.value != ""}
        employment = str(meta.get("Employment Type") or "")
        facts = [f"Employment type: {employment}" if employment else "",
                 f"Duration: {meta['Duration']}" if meta.get("Duration") else "",
                 f"Salary: {meta['Min salary']} to {meta['Max salary']}" if meta.get("Min salary") and meta.get("Max salary") else ""]
        extra = {"deadline": parse_date(r.application_deadline)} if r.application_deadline else {}
        return Item.new(
            url=r.absolute_url, title=r.title, source=f"greenhouse:{r.board}",
            org=r.company_name or r.board,
            kind="internship" if any(w in employment.lower() for w in INTERNSHIP) else "job",
            location=(r.location.name if r.location else None) or (r.offices[0].location if r.offices else None),
            description="\n".join(p for p in [r.content, *facts] if p),
            tags=[d.name for d in r.departments if d.name], **extra,
        )
