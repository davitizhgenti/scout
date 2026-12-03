"""Any web page that lists opportunities, read with CSS selectors. For sites with no API or feed.

    - use: html_list
      name: example
      pages: [https://example.org/programmes?page=1]
      item: "div.result"            # one match per opportunity
      title: "h3 a"                 # inside the item
      link: "h3 a"                  # its href; defaults to the title element
      description: "p.abstract"     # optional
      deadline: "span.deadline"     # optional, any date format
      via: solver                   # direct (default) or solver (FlareSolverr, see `solver:`)

Find the selectors with your browser's inspector, then confirm with
`opp collect <name> --dry-run`. Relative links are resolved against the page URL.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Reader
from opp.core.registry import source
from opp.core.text import parse_loose_date

from .reader import ListingReader
from .schema import Record


@source("html_list")
class HtmlList(Feed):
    Record = Record

    class Params(BaseModel):
        pages: list[str] = Field(description="Listing page addresses")
        item: str = Field(description="CSS selector: one match per opportunity")
        title: str = Field(description="CSS selector inside an item for the title (and link, by default)")
        link: str | None = Field(None, description="CSS selector inside an item for the link; default: the title element")
        description: str | None = Field(None, description="CSS selector inside an item for the description")
        deadline: str | None = Field(None, description="CSS selector inside an item for the deadline text")
        org: str | None = Field(None, description="A fixed organisation name")
        kind: str | None = Field(None, description="Kind given to every item")
        via: Literal["direct", "solver"] = Field("direct", description="solver = through FlareSolverr (Cloudflare pages)")

    def reader(self) -> Reader:
        p = self.params
        return ListingReader(p.pages, item=p.item, title=p.title, link=p.link, description=p.description,
                             deadline=p.deadline, via=p.via)

    def to_item(self, r: Record) -> Item:
        extra = {"kind": self.params.kind} if self.params.kind else {}
        if r.deadline and (deadline := parse_loose_date(r.deadline)):
            extra["deadline"] = deadline
        return Item.new(url=r.link, title=r.title, source=self.instance_name, org=self.params.org,
                        description=r.description, **extra)
