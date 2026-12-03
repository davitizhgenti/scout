"""Reading web pages: PageLoader (direct, or through FlareSolverr in one browser session) and
ListingReader (opportunities found on a listing page by CSS selectors).

Sources whose markup needs real parsing (SIROP) use PageLoader for the fetching and keep their
parsing; simple listing pages need only ListingReader.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from typing import Callable, Iterable, Iterator, Literal
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from opp.core.plugin import Context

Via = Literal["direct", "solver"]


class PageLoader:
    """Loads page HTML. `via="solver"` goes through FlareSolverr (config key `solver:`) for pages
    behind a Cloudflare challenge; `session()` keeps one browser session for stateful sites."""

    def __init__(self, via: Via = "direct"):
        self.via = via

    def load(self, url: str, ctx: Context) -> str:
        return ctx.http.solve(url).text if self.via == "solver" else ctx.http.get(url).text

    @contextmanager
    def session(self, ctx: Context) -> Iterator[Callable[[str], str]]:
        """A `load(url) -> html` function whose calls share cookies and server-side state."""
        if self.via == "direct":
            yield lambda url: ctx.http.get(url).text
            return
        with ctx.http.solver_session() as session:
            yield lambda url: ctx.http.solve(url, session=session).text


def text_of(node: LexborNode | None) -> str:
    return re.sub(r"\s+", " ", node.text(separator=" ")).strip() if node is not None else ""


class ListingReader:
    """One dict per element matching `item` on each page: {page, title, link, description, deadline}.
    `link` defaults to the title element; relative links are resolved against the page."""

    def __init__(self, pages: list[str], *, item: str, title: str, link: str | None = None,
                 description: str | None = None, deadline: str | None = None, via: Via = "direct"):
        self.pages, self.item, self.title, self.link = list(pages), item, title, link
        self.description, self.deadline = description, deadline
        self.loader = PageLoader(via)

    def targets(self) -> list[str]:
        return self.pages

    def read(self, url: str, ctx: Context) -> Iterable[dict]:
        nodes = LexborHTMLParser(self.loader.load(url, ctx)).css(self.item)
        if not nodes:
            raise ValueError(f"selector {self.item!r} matched nothing on {url} (blocked page or changed layout?)")
        for node in nodes:
            title_node = node.css_first(self.title)
            link_node = node.css_first(self.link) if self.link else title_node
            href = link_node.attributes.get("href") if link_node is not None else None
            if not text_of(title_node) or not href:
                continue
            yield {"page": url, "title": text_of(title_node), "link": urljoin(url, href),
                   "description": text_of(node.css_first(self.description)) if self.description else "",
                   "deadline": text_of(node.css_first(self.deadline)) if self.deadline else None}
