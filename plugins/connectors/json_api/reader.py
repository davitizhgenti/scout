"""JsonReader: reading lists of JSON records over HTTP, shared by every API source.

    JsonReader("https://boards-api.greenhouse.io/v1/boards/{target}/jobs", targets=boards,
               fallbacks=["https://boards-api.eu.greenhouse.io/v1/boards/{target}/jobs"],
               params={"content": "true"}, items="jobs", annotate="board")
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping

import httpx

from opp.core.plugin import Context

Values = Mapping[str, Any] | Callable[[], Mapping[str, Any]]


def dig(data: Any, path: str) -> Any:
    """Follow a dotted path ('a.b.0.c') through dicts and lists; None if missing."""
    if not path:
        return data
    for part in path.split("."):
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


def _resolve(values: Values | None) -> dict[str, Any]:
    if values is None:
        return {}
    return dict(values() if callable(values) else values)


class JsonReader:
    """Reads the list at `items` from `url` for each target.

    url, fallbacks   may contain {target}; a fallback is tried when a URL answers 404, and the URL
                     that worked is remembered per target
    params, headers  dicts, or callables returning them (evaluated per read: secrets, timestamps)
    page_param       page-number paging: read up to `max_pages` pages, stopping on an empty page or
                     once `total_key` (a count in the body) is reached
    check            called with each response body; raise to reject it (e.g. an API error status)
    keep             records it returns False for are skipped
    annotate         field name that receives the target (e.g. "board")
    """

    def __init__(self, url: str, *, targets: list[str] | None = None, fallbacks: list[str] = (),
                 items: str = "", params: Values | None = None, headers: Values | None = None,
                 page_param: str | None = None, total_key: str | None = None, max_pages: int = 1,
                 check: Callable[[Any], None] | None = None, keep: Callable[[dict], bool] | None = None,
                 annotate: str | None = None):
        self.url, self.fallbacks, self.items = url, list(fallbacks), items
        self._targets = targets
        self.params, self.headers = params, headers
        self.page_param, self.total_key = page_param, total_key
        self.max_pages = max_pages if page_param else 1
        self.check, self.keep, self.annotate = check, keep, annotate
        self._chosen: dict[str, str] = {}      # target -> URL that answered

    def targets(self) -> list[str]:
        return list(self._targets) if self._targets is not None else [self.url]

    def read(self, target: str, ctx: Context) -> Iterable[dict]:
        params, headers = _resolve(self.params), _resolve(self.headers)
        seen = 0
        for page in range(1, self.max_pages + 1):
            query = {**params, self.page_param: page} if self.page_param else params
            body = self._get(target, ctx, query, headers)
            if self.check:
                self.check(body)
            records = dig(body, self.items)
            if not isinstance(records, list):
                raise ValueError(f"{self.items!r} is not a list in the response")
            for record in records:
                if not isinstance(record, dict) or (self.keep and not self.keep(record)):
                    continue        # e.g. RemoteOK's leading legal notice is not a dict
                yield {**record, self.annotate: target} if self.annotate else record
            seen += len(records)
            if not records or (self.total_key and seen >= (body.get(self.total_key) or 0)):
                break

    def _get(self, target: str, ctx: Context, params: dict, headers: dict) -> Any:
        urls = ([self._chosen[target]] if target in self._chosen
                else [u.format(target=target) for u in (self.url, *self.fallbacks)])
        for url in urls:
            try:
                response = ctx.http.get(url, params=params or None, headers=headers or None)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404 and url != urls[-1]:
                    continue
                raise
            self._chosen[target] = url
            return response.json()
        raise AssertionError("unreachable")
