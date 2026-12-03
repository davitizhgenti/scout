"""Lever public postings API (no key)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Reader
from opp.core.registry import source
from opp.core.text import html_to_text

from opp_plugins.connectors.json_api.reader import JsonReader

from .schema import Record

API = "https://api.lever.co/v0/postings"


@source("lever")
class Lever(Feed):
    Record = Record

    class Params(BaseModel):
        companies: list[str] = Field(description="Company slugs, the last part of jobs.lever.co/<slug>")
        eu: bool = Field(False, description="Read from api.eu.lever.co, for companies hosted in the EU")

    def reader(self) -> Reader:
        api = API.replace("api.", "api.eu.") if self.params.eu else API
        return JsonReader(f"{api}/{{target}}", targets=self.params.companies, params={"mode": "json"},
                          annotate="company")

    def to_item(self, r: Record) -> Item:
        c = r.categories
        text = r.descriptionPlain or html_to_text(r.description)
        lists = [f"{block.text}\n{html_to_text(block.content)}" for block in r.lists]
        pay = r.salaryRange
        salary = f"Salary: {pay.min:g} to {pay.max:g} {pay.currency or ''} ({pay.interval or ''})" \
            if pay and pay.min is not None and pay.max is not None else ""
        return Item.new(
            url=r.hostedUrl, title=r.text, source=f"lever:{r.company}", org=r.company,
            kind="internship" if "intern" in (c.commitment or "").lower() else "job",
            location=c.location, country=r.country,
            remote=True if r.workplaceType == "remote" else (False if r.workplaceType == "onsite" else None),
            description="\n\n".join(p for p in [text, *lists, salary] if p),
            tags=[t for t in (c.commitment, c.team, c.department) if t],
        )
