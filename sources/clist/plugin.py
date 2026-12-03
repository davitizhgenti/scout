"""Upcoming contests from many sites at once via the CLIST.by API ($CLIST_USERNAME, $CLIST_API_KEY)."""

from __future__ import annotations

import os
from pydantic import BaseModel, Field

from opp.core.feed import Feed
from opp.core.item import Item, parse_datetime, utcnow
from opp.core.plugin import Reader
from opp.core.registry import source

from opp_plugins.connectors.json_api.reader import JsonReader

from .schema import Record

API = "https://clist.by/api/v4/contest/"
DEFAULT_RESOURCES = ["atcoder.jp", "codechef.com", "leetcode.com", "icpc.global", "topcoder.com",
                     "hackerrank.com", "hackerearth.com", "projecteuler.net", "codingcompetitions.withgoogle.com"]


def _auth() -> dict[str, str]:
    user, key = os.environ.get("CLIST_USERNAME"), os.environ.get("CLIST_API_KEY")
    if not (user and key):
        raise RuntimeError("clist needs $CLIST_USERNAME and $CLIST_API_KEY")
    return {"Authorization": f"ApiKey {user}:{key}"}


@source("clist")
class Clist(Feed):
    Record = Record

    class Params(BaseModel):
        resources: list[str] = Field(DEFAULT_RESOURCES, description="Sites to keep (by hostname)")
        limit: int = Field(200, description="Contests requested per run")

    def reader(self) -> Reader:
        wanted = set(self.params.resources)
        return JsonReader(API, targets=[self.instance_name], items="objects", headers=_auth, params=lambda: {
            "upcoming": "true", "format": "json", "order_by": "start", "limit": self.params.limit,
            "start__gt": utcnow().strftime("%Y-%m-%dT%H:%M:%S")},
            keep=lambda c: not wanted or (c.get("resource") or c.get("host")) in wanted)

    def to_item(self, r: Record) -> Item:
        start = parse_datetime(r.start)
        resource = r.resource or r.host or ""
        return Item.new(
            url=r.href, title=r.event, source=f"clist:{resource}", org=resource, kind="competition", remote=True,
            deadline=start.date(), starts=start.date(),
            description=f"Contest on {resource}, starts {start:%Y-%m-%d %H:%M} UTC."
                        + (f" {r.n_problems} problems." if r.n_problems else ""),
            tags=["competitive programming", resource],
        )
