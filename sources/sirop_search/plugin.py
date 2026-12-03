"""SIROP's public opportunity search (sirop.org).

The site sits behind a Cloudflare challenge, so by default pages are loaded through the optional
FlareSolverr (`solver:` in pipeline.yaml). The search page is stateful, so it is read in one
browser session: open the search, follow its "All" link, parse the result table, then load every
project page. Degree levels come from SIROP's own project types, not from guessing at text.
"""

from __future__ import annotations

import html
import logging
import re
from datetime import date
from typing import Callable, ClassVar, Iterable, Literal
from urllib.parse import urljoin

from pydantic import BaseModel, Field
from selectolax.lexbor import LexborHTMLParser, LexborNode

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Context
from opp.core.registry import source
from opp.core.text import parse_loose_date

from opp_plugins.connectors.html_list.reader import PageLoader

from .schema import Record

log = logging.getLogger("opp.source.sirop_search")

SEARCH_URL = "https://sirop.org/app/searchOpportunity"

# SIROP project type -> degree levels it is open to. Semester projects and lab practice
# run at bachelor or master level.
TYPE_LEVELS = {
    "bachelor thesis": ["bachelor"],
    "master thesis": ["master"],
    "semester project": ["bachelor", "master"],
    "lab practice": ["bachelor", "master"],
    "internship": ["bachelor", "master"],
    "student assistant / hiwi": ["bachelor", "master"],
    "phd placement": ["phd"],
}
COUNTRIES = {   # SIROP's partner list; the result table gives only the university name
    "eth zurich": "Switzerland", "university of zurich": "Switzerland", "epfl": "Switzerland",
    "paul scherrer": "Switzerland", "swiss federal": "Switzerland", "eawag": "Switzerland",
    "empa": "Switzerland", "tuebingen": "Germany", "tübingen": "Germany", "rheinisch": "Germany",
    "rwth": "Germany", "chalmers": "Sweden", "delft": "Netherlands", "politecnico di milano": "Italy",
}
_ISO = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_WRITTEN = re.compile(r"\b(\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}\.?,?\s+\d{4}|[A-Za-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})\b")
SKIP_FIELDS = {"Contact Details"}
MAX_DESCRIPTION = 8000


def _clean(node: LexborNode | None) -> str:
    return re.sub(r"\s+", " ", node.text(separator=" ")).strip() if node is not None else ""


def parse_results(markup: str) -> list[dict]:
    """One dict per result row: title, url, university, department, abstract, fields, types."""
    results = []
    for row in LexborHTMLParser(markup).css("table.searchResults tr.clickable"):
        link = row.css_first("a.opportunity")
        if link is None or not link.attributes.get("href"):
            continue
        header = [_clean(li) for li in row.css("ul.jobheader li")]
        categories = [_clean(li) for li in row.css("ul.jobcategories li")]
        results.append({
            "title": _clean(link),
            "url": urljoin("https://sirop.org", link.attributes["href"].split("?")[0]),   # drop session tokens
            "university": header[0] if header else "",
            "department": header[1] if len(header) > 1 else "",
            "abstract": _clean(row.css_first("p")),
            "fields": categories[0] if categories else "",
            "types": [t.strip() for t in categories[1].split(",")] if len(categories) > 1 else [],
        })
    return results


def first_date(text: str | None) -> date | None:
    """The first date in a text: '16 December 2026 at 13:00 (CET)', '2027-07-01'. 'No date' gives None."""
    if not text:
        return None
    if m := _ISO.search(text):
        return date.fromisoformat(m.group(1))
    if m := _WRITTEN.search(text):
        return parse_loose_date(m.group(1), prefer_future=False)
    return None


def _section(tree: LexborHTMLParser, heading: str) -> list[LexborNode]:
    """Elements between the <h2> called `heading` and the next <h2>."""
    for h2 in tree.css("h2"):
        if _clean(h2) == heading:
            out, node = [], h2.next
            while node is not None and node.tag != "h2":
                out.append(node)
                node = node.next
            return out
    return []


def parse_detail(markup: str) -> dict:
    """A project page: custom fields (label -> text), calendar, labels, topics, location unit."""
    tree = LexborHTMLParser(markup)
    fields: dict[str, str] = {}
    for field in tree.css("div.field.textField"):
        label = _clean(field.css_first("label"))
        raw = field.css_first("p.markdownSource")
        text = re.sub(r"\*\*", "", raw.text()).strip() if raw is not None else ""
        if label and text:
            fields.setdefault(label, text)
    calendar = {}
    for row in tree.css("table.compact tr"):
        cells = row.css("td")
        if len(cells) == 2:
            calendar[_clean(cells[0])] = _clean(cells[1])
    location = _section(tree, "Location")
    unit = next((_clean(a) for n in location for a in ([n] if n.tag == "a" else n.css("a.organization"))), None)
    others = [_clean(a) for n in location if "Other involved" in _clean(n) for a in n.css("a.organization")]
    labels = [_clean(td.css_first("p") or td) for n in _section(tree, "Labels") for td in n.css("tr > td:first-child")]
    topics = [_clean(s) for n in _section(tree, "Topics") for s in n.css("span.label")]
    return {"fields": fields, "earliest_start": first_date(calendar.get("Earliest start")),
            "latest_end": first_date(calendar.get("Latest end")), "labels": labels, "topics": topics,
            "unit": unit, "other_organizations": others}


def all_results_link(markup: str) -> str | None:
    match = re.search(r'<a href="([^"]+)">All</a>', markup)
    return urljoin("https://sirop.org", html.unescape(match.group(1))) if match else None


@source("sirop_search")
class SiropSearch(Feed):
    Record = Record
    today: ClassVar[Callable[[], date]] = date.today

    class Params(BaseModel):
        via: Literal["solver", "direct"] = Field("solver", description="Load pages through FlareSolverr or directly")
        all_results: bool = Field(True, description='Follow the "All" link instead of reading only the first 10')
        details: bool = Field(True, description="Also load every project page: deadline, dates, full text")
        max_details: int = Field(200, description="Project pages to load per run")

    def fetch_target(self, target: str, ctx: Context) -> Iterable[dict]:
        # One browser session for the whole run: the search page is stateful (session tokens in links).
        with PageLoader(self.params.via).session(ctx) as load:
            yield from self._read(load)

    def _read(self, load: Callable[[str], str]) -> Iterable[dict]:
        page = load(SEARCH_URL)
        if self.params.all_results and (link := all_results_link(page)):
            page = load(link)
        results = parse_results(page)
        if not results:
            raise ValueError("no results on the SIROP search page (blocked, or the layout changed)")
        for n, result in enumerate(results):
            if self.params.details and n < self.params.max_details:
                try:
                    detail = parse_detail(load(result["url"]))
                    result = {**result, "detail_loaded": True, "custom_fields": detail["fields"],
                              "earliest_start": detail["earliest_start"] and detail["earliest_start"].isoformat(),
                              "latest_end": detail["latest_end"] and detail["latest_end"].isoformat(),
                              "labels": detail["labels"], "topics": detail["topics"], "unit": detail["unit"],
                              "other_organizations": detail["other_organizations"]}
                except Exception as exc:    # one bad page must not lose the listing
                    log.warning("could not read %s: %s", result["url"], exc)
            yield result

    def to_item(self, r: Record) -> Item:
        types = {t.lower() for t in r.types}
        levels = sorted({lvl for t in types for lvl in TYPE_LEVELS.get(t, [])})
        programmes = [t for t in r.types if t.lower() not in TYPE_LEVELS and not t.startswith("ETH Zurich (")]
        country = next((c for key, c in COUNTRIES.items() if key in r.university.lower()), None)
        text = [r.abstract, f"Department: {r.department}." if r.department else "",
                f"Fields: {r.fields}." if r.fields else "",
                f"Project types: {', '.join(r.types)}." if r.types else ""]
        extra: dict = {}
        if r.detail_loaded:
            start, end = (date.fromisoformat(d) if d else None for d in (r.earliest_start, r.latest_end))
            if start or end:
                text.append(f"Dates: {start or 'open'} to {end or 'open'}.")
            text += [f"{label}: {value}" for label, value in r.custom_fields.items() if label not in SKIP_FIELDS]
            deadline = next((d for label, value in r.custom_fields.items()
                             if "deadline" in label.lower() and (d := first_date(value))), None)
            # An "earliest start" in the past just means the project can begin any time.
            future_start = start if start and start >= type(self).today() else None
            extra = {k: v for k, v in (("deadline", deadline), ("starts", future_start)) if v}
        return Item.new(
            url=r.url, title=r.title, source=self.instance_name, org=r.university or None,
            kind="internship" if "internship" in types else "research",
            location=f"{r.university}, {country}" if country else r.university or None,
            level=levels, tags=["sirop", *programmes], **extra,
            description="\n".join(t for t in text if t)[:MAX_DESCRIPTION],
        )
