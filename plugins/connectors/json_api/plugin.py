"""Any public JSON API, configured by a field map. No code per site.

    - use: json_api
      name: remotive
      url: https://remotive.com/api/remote-jobs
      items: jobs                          # dotted path to the list ("" = the root)
      map: {title: title, org: company_name, url: url, description: description}
"""

from __future__ import annotations

from typing import Any, Iterable

from pydantic import BaseModel, Field, field_validator

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Context, Reader
from opp.core.registry import source

from .reader import JsonReader, dig
from .schema import Record

MAPPABLE = frozenset({"title", "url", "org", "description", "location", "country",
                      "remote", "deadline", "starts", "kind", "tags"})


def _clean(name: str, value: Any) -> Any:
    if value is None:
        return None
    if name == "tags":
        return [str(v) for v in value] if isinstance(value, list) else [str(value)]
    if name == "remote":
        return bool(value)
    if isinstance(value, list):
        return ", ".join(str(v) for v in value if v)
    return value if name in ("deadline", "starts") else str(value)


@source("json_api")
class JsonApi(Feed):
    Record = Record

    class Params(BaseModel):
        url: str = Field(description="API address")
        items: str = Field("", description="Dotted path to the list of records in the response ('' = the root)")
        map: dict[str, str] = Field(description="Item field -> dotted path in a record; title and url are required")
        kind: str | None = Field(None, description="Kind given to every record")
        query: dict[str, str] = Field({}, description="Query parameters")

        @field_validator("map")
        @classmethod
        def _check_map(cls, value: dict[str, str]) -> dict[str, str]:
            missing = {"title", "url"} - set(value)
            if missing:
                raise ValueError(f"map must include {', '.join(sorted(missing))}")
            unknown = set(value) - MAPPABLE
            if unknown:
                raise ValueError(f"cannot map {', '.join(sorted(unknown))}; allowed: {', '.join(sorted(MAPPABLE))}")
            return value

    def reader(self) -> Reader:
        m = self.params.map
        return JsonReader(self.params.url, items=self.params.items, params=self.params.query,
                          keep=lambda r: bool(dig(r, m["title"]) and dig(r, m["url"])))

    def fetch_target(self, target: str, ctx: Context) -> Iterable[dict]:
        # A generic API has no schema of its own: the record is the raw JSON object.
        return ({"data": record} for record in super().fetch_target(target, ctx))

    def to_item(self, r: Record) -> Item:
        fields = {name: _clean(name, dig(r.data, path)) for name, path in self.params.map.items()}
        title, url = fields.pop("title"), fields.pop("url")
        if self.params.kind and fields.get("kind") is None:
            fields["kind"] = self.params.kind
        return Item.new(url=str(url), title=str(title), source=self.instance_name,
                        **{k: v for k, v in fields.items() if v is not None})
