"""Himalayas remote job search (public JSON API)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Reader
from opp.core.registry import source
from opp.core.text import from_timestamp

from opp_plugins.connectors.json_api.reader import JsonReader

from .schema import Record

API = "https://himalayas.app/jobs/api/search"


@source("himalayas")
class Himalayas(Feed):
    Record = Record

    class Params(BaseModel):
        query: str = Field("quant", description="Search keywords")
        pages: int = Field(3, description="Maximum result pages to read (20 jobs each)")

    def reader(self) -> Reader:
        # The search returns 20 jobs a page: read pages until totalCount is reached.
        return JsonReader(API, targets=[self.instance_name], params={"q": self.params.query}, items="jobs",
                          page_param="page", total_key="totalCount", max_pages=self.params.pages)

    def to_item(self, r: Record) -> Item:
        pay = (f"Salary: {r.minSalary:g} to {r.maxSalary:g} {r.currency or ''} ({r.salaryPeriod or ''})"
               if r.minSalary and r.maxSalary else "")
        zones = f"Timezones (UTC offset): {r.timezoneRestrictions[0]:g} to {r.timezoneRestrictions[-1]:g}" \
            if r.timezoneRestrictions else ""
        extra = {"deadline": from_timestamp(r.expiryDate)} if r.expiryDate else {}
        return Item.new(
            url=r.guid, title=r.title, source="himalayas", org=r.companyName,
            kind="internship" if "intern" in (r.employmentType or "").lower() else "job",
            location=", ".join(r.locationRestrictions) or None, remote=True,
            description="\n\n".join(p for p in [r.excerpt or "", r.description, pay, zones] if p),
            tags=[*r.seniority, *r.categories[:6]], **extra,
        )
