"""Internship lists kept as JSON in GitHub repos (SimplifyJobs format)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Reader
from opp.core.registry import source
from opp.core.text import from_timestamp

from opp_plugins.connectors.json_api.reader import JsonReader

from .schema import Record

SIMPLIFY = ("https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/"
            "dev/.github/scripts/listings.json")
DEGREES = {"bachelor's": "bachelor", "master's": "master", "phd": "phd"}


@source("simplify_internships")
class SimplifyInternships(Feed):
    Record = Record

    class Params(BaseModel):
        url: str = Field(SIMPLIFY, description="Raw listings.json address")
        categories: list[str] = Field(["Quant", "Quantitative Finance"], description="Categories to keep; empty keeps all")
        kind: str = Field("internship", description="Kind given to every listing")

    def reader(self) -> Reader:
        wanted = {c.lower() for c in self.params.categories}

        def keep(listing: dict) -> bool:
            if not listing.get("active", True) or not listing.get("is_visible", True):
                return False
            return not wanted or str(listing.get("category", "")).lower() in wanted

        return JsonReader(self.params.url, targets=[self.instance_name], keep=keep)

    def to_item(self, r: Record) -> Item:
        sponsorship = (r.sponsorship or "").lower()
        eligibility = ({"no_sponsorship": True} if "does not offer" in sponsorship else
                       {"citizenship": "US"} if "citizenship is required" in sponsorship else {})
        return Item.new(
            url=r.url, title=r.title, source=self.instance_name, org=r.company_name, kind=self.params.kind,
            location="; ".join(r.locations) or None,
            remote=True if any("remote" in loc.lower() for loc in r.locations) else None,
            level=sorted({DEGREES[d.lower()] for d in r.degrees if d.lower() in DEGREES}),
            eligibility=eligibility, tags=[r.category] if r.category else [],
            description=f"{r.company_name}: {r.title}. Terms: {', '.join(r.terms) or 'n/a'}. "
                        f"Locations: {', '.join(r.locations) or 'n/a'}. Sponsorship: {r.sponsorship or 'n/a'}. "
                        f"Posted {from_timestamp(r.date_posted) or 'unknown'}.",
        )
