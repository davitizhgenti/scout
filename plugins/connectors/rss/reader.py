"""RssReader: RSS and Atom entries as plain dicts, shared by every feed-based source.

    RssReader(["https://programmes.eurodesk.eu/rss"], require=["id", "title"], require_entries=True,
              fields={"id": "guid", "title": "title", "summary": "description"})
"""

from __future__ import annotations

from typing import Iterable, Mapping, Sequence

import feedparser

from opp.core.plugin import Context

ENTRY_FIELDS = ("feed", "feed_title", "id", "link", "title", "summary", "published", "author", "tags")


class RssReader:
    """Reads every entry of each feed as {feed, feed_title, id, link, title, summary, published,
    author, tags}. `summary` is the full content when the feed has it.

    fields           keep only these entry fields, renamed (old -> new); default: all, unchanged
    require          skip entries where any of these fields is empty
    require_entries  treat a feed with no entries as an error (a layout change, not quiet news)
    """

    def __init__(self, feeds: list[str], *, fields: Mapping[str, str] | None = None,
                 require: Sequence[str] = (), require_entries: bool = False):
        self.feeds, self.fields, self.require, self.require_entries = list(feeds), fields, tuple(require), require_entries

    def targets(self) -> list[str]:
        return self.feeds

    def read(self, url: str, ctx: Context) -> Iterable[dict]:
        parsed = feedparser.parse(ctx.http.get(url).content)
        if parsed.bozo and not parsed.entries:
            raise ValueError(f"not a feed: {parsed.bozo_exception}")
        if self.require_entries and not parsed.entries:
            raise ValueError("the feed has no entries (not a feed, or the site changed)")
        for entry in parsed.entries:
            content = entry.get("content") or []
            base = {"feed": url, "feed_title": parsed.feed.get("title"), "id": entry.get("id"),
                    "link": entry.get("link"), "title": entry.get("title") or "",
                    "summary": content[0].get("value", "") if content else entry.get("summary", ""),
                    "published": entry.get("published"), "author": entry.get("author"),
                    "tags": [t.get("term", "") for t in entry.get("tags", []) if t.get("term")]}
            if any(not base.get(f) for f in self.require):
                continue
            yield {new: base[old] for old, new in self.fields.items()} if self.fields else base
