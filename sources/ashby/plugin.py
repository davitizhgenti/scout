"""Ashby public job board API (no key)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Reader
from opp.core.registry import source

from opp_plugins.connectors.json_api.reader import JsonReader

from .schema import Record

API = "https://api.ashbyhq.com/posting-api/job-board"


@source("ashby")
class Ashby(Feed):
    Record = Record

    class Params(BaseModel):
        boards: list[str] = Field(description="Job board names, the last part of jobs.ashbyhq.com/<name>")

    def reader(self) -> Reader:
        return JsonReader(f"{API}/{{target}}", targets=self.params.boards, items="jobs", annotate="board",
                          keep=lambda job: job.get("isListed") is not False)      # unlisted postings are hidden

    def to_item(self, r: Record) -> Item:
        others = [s.location for s in r.secondaryLocations if s.location]
        country = r.address.postalAddress.addressCountry if r.address and r.address.postalAddress else None
        return Item.new(
            url=r.jobUrl, title=r.title, source=f"ashby:{r.board}", org=r.board,
            kind="internship" if "intern" in (r.employmentType or "").lower() else "job",
            location=r.location, remote=r.isRemote,
            description="\n\n".join(p for p in [r.descriptionPlain,
                                                f"Also open in: {', '.join(others)}" if others else "",
                                                f"Country: {country}" if country else ""] if p),
            tags=[t for t in (r.employmentType, r.department, r.team) if t],
        )
