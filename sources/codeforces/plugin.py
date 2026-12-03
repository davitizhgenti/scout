"""Upcoming Codeforces contests from the official API."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pydantic import BaseModel, Field

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Reader
from opp.core.registry import source

from opp_plugins.connectors.json_api.reader import JsonReader

from .schema import Record

API = "https://codeforces.com/api/contest.list"


def _api_ok(body: dict) -> None:
    if body.get("status") != "OK":
        raise RuntimeError(f"codeforces API: {body.get('comment', body.get('status'))}")


@source("codeforces")
class Codeforces(Feed):
    Record = Record
    volatile_fields = frozenset({"relativeTimeSeconds"})      # a countdown: changes on every fetch

    class Params(BaseModel):
        gym: bool = Field(False, description="Read training-camp (gym) contests instead")

    def reader(self) -> Reader:
        return JsonReader(API, targets=[self.instance_name], params={"gym": str(self.params.gym).lower()},
                          items="result", check=_api_ok,
                          keep=lambda c: c.get("phase") == "BEFORE" and bool(c.get("startTimeSeconds")))

    def to_item(self, r: Record) -> Item:
        start = datetime.fromtimestamp(r.startTimeSeconds, tz=timezone.utc)
        return Item.new(
            url=f"https://codeforces.com/contests/{r.id}", title=r.name, source="codeforces", org="Codeforces",
            kind="competition", remote=True,
            # Registration closes when the round starts, so the start is the deadline.
            deadline=start.date(), starts=start.date(),
            description=f"{r.type} round, starts {start:%Y-%m-%d %H:%M} UTC, lasts {timedelta(seconds=r.durationSeconds)}."
                        + (f" {r.description}" if r.description else ""),
            tags=["codeforces", "competitive programming"],
        )
