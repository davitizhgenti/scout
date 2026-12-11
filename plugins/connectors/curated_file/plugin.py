"""Curated file: hand-maintained programmes from a YAML list (config/recurring.yaml): the backbone
for scholarships, research programmes and exchange routes that publish no feed."""

from __future__ import annotations

from datetime import date
from typing import Callable, ClassVar

from pydantic import BaseModel, Field

from scout.core.sdk import Item, Reader, Source, source

from .reader import YamlListReader
from .schema import Record


def _add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:   # 29 February in a non-leap year
        return d.replace(year=d.year + years, day=28)


def roll_forward(deadline: date, today: date) -> date:
    """The first yearly recurrence of `deadline` on or after `today`."""
    years = 0
    while _add_years(deadline, years) < today:
        years += 1
    return _add_years(deadline, years)


@source("curated_file")
class CuratedFile(Source):
    Record = Record
    today: ClassVar[Callable[[], date]] = date.today     # injectable for tests

    class Params(BaseModel):
        file: str = Field("config/recurring.yaml", description="YAML list of programmes, relative to the project")
        also: list[str] = Field(["personal/recurring.yaml"], description="More YAML lists read after it, when they exist: your own programmes, kept out of the repository in personal/")
        roll_forward: bool = Field(True, description="Move a passed deadline to its next yearly recurrence")

    def reader(self) -> Reader:
        return YamlListReader(self.params.file, label=self.instance_name, also=tuple(self.params.also))

    def to_item(self, r: Record) -> Item:
        tags, deadline = list(r.tags), r.deadline
        if deadline and deadline < type(self).today() and self.params.roll_forward:
            deadline = roll_forward(deadline, type(self).today())
            tags.append("estimated")
        if not r.url or not r.deadline or "estimated" in tags:
            tags.append("to_confirm")
        notes = [r.note.strip() if r.note else None,
                 f"Opens {r.opens.isoformat()}." if r.opens else None,
                 f"Expected: {r.expected}." if r.expected and not r.deadline else None]
        return Item.new(
            url=r.url, title=r.title, source=self.instance_name, org=r.org, kind=r.kind, deadline=deadline,
            starts=r.starts, location=r.location, country=r.country, remote=r.remote,
            level=list(r.level), tags=tags, description=" ".join(n for n in notes if n),
        )
