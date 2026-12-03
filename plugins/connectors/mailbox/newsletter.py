"""Splitting one email into separate opportunities: at headings and list items in HTML, at
paragraphs and bullets in plain text. Each section's first meaningful link becomes its address;
unsubscribe, social and view-in-browser links are ignored."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode as Node

HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
BLOCKS = frozenset({"p", "div", "td", "th", "li", "table", "tbody", "thead", "tr", "ul", "ol",
                    "section", "article", "blockquote", "center", "header", "footer", "main"}) | HEADINGS
_BLOCK_SELECTOR = ", ".join(sorted(BLOCKS))
_SKIP_LINK = re.compile(
    r"unsubscribe|optout|opt-out|manage[-_ ]?preferences|view[-_ ]?(in|this)[-_ ]?(browser|email)|"
    r"mailto:|facebook\.com|twitter\.com|x\.com/|instagram\.com|linkedin\.com/(company|school)|"
    r"youtube\.com|list-manage\.com/(profile|unsubscribe)", re.I)
_URL = re.compile(r"https?://[^\s<>\"')\]]+")
_BULLET = re.compile(r"^\s*(?:[-*•▪◦]|\d{1,2}[.)])\s+")
MIN_SECTION_CHARS = 25


@dataclass
class Section:
    title: str
    url: str
    text: str


@dataclass
class _Block:
    kind: str                 # heading | item | para
    text: str
    links: list[tuple[str, str]] = field(default_factory=list)   # (href, anchor text)
    title: str | None = None


def split_newsletter(html: str | None, text: str | None) -> list[Section]:
    """Split one email into opportunity sections, preferring the HTML part."""
    sections = _split_html(html) if html and html.strip() else []
    if not sections and text:
        sections = _split_text(text)
    seen: set[str] = set()
    unique = []
    for s in sections:
        if s.url not in seen:
            seen.add(s.url)
            unique.append(s)
    return unique


def _good_links(links: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(h, t) for h, t in links if h.startswith(("http://", "https://")) and not _SKIP_LINK.search(h)]


def _node_links(node: Node) -> list[tuple[str, str]]:
    links = [(a.attributes.get("href") or "", a.text(strip=True)) for a in node.css("a")]
    if node.tag == "a":
        links.insert(0, (node.attributes.get("href") or "", node.text(strip=True)))
    return links


def _node_text(node: Node) -> str:
    return re.sub(r"\s+", " ", node.text(separator=" ")).strip()


def _has_block_inside(node: Node) -> bool:
    # lexbor's css() also matches the node itself, so compare identities.
    return any(d.mem_id != node.mem_id for d in node.css(_BLOCK_SELECTOR))


def _walk(node: Node, out: list[_Block]) -> None:
    for child in node.iter():
        tag = child.tag
        if tag in HEADINGS:
            out.append(_Block("heading", _node_text(child), _node_links(child)))
        elif tag == "li":
            out.append(_Block("item", _node_text(child), _node_links(child)))
        elif tag in BLOCKS:
            if _has_block_inside(child):
                _walk(child, out)
            elif text := _node_text(child):
                out.append(_Block("para", text, _node_links(child)))


def _split_html(html: str) -> list[Section]:
    tree = HTMLParser(html)
    for node in tree.css("script, style, head"):
        node.decompose()
    blocks: list[_Block] = []
    _walk(tree.body or tree.root, blocks)

    sections: list[Section] = []
    current: _Block | None = None   # an open heading section

    def close() -> None:
        nonlocal current
        if current is not None:
            _emit(current, sections)
            current = None

    for block in blocks:
        if block.kind == "heading":
            close()
            current = _Block("heading", block.text, list(block.links), title=block.text)
        elif block.kind == "item":
            _emit(block, sections)
        elif current is not None:
            current.text += "\n" + block.text
            current.links += block.links
        elif _good_links(block.links):
            _emit(block, sections)
    close()
    return sections


def _emit(block: _Block, sections: list[Section]) -> None:
    links = _good_links(block.links)
    if not links or len(block.text) < MIN_SECTION_CHARS:
        return
    href, anchor = links[0]
    title = block.title or (anchor if len(anchor.split()) >= 3 else None) \
        or _first_line(block.text)
    sections.append(Section(title=title, url=href, text=block.text.strip()))


def _first_line(text: str, limit: int = 120) -> str:
    line = re.split(r"(?<=[.!?])\s|\n", text.strip(), maxsplit=1)[0]
    return line if len(line) <= limit else line[: limit - 1].rsplit(" ", 1)[0] + "…"


def _split_text(text: str) -> list[Section]:
    chunks: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        lines = para.strip().splitlines()
        if sum(bool(_BULLET.match(line)) for line in lines) >= 2:
            chunks += [_BULLET.sub("", line) for line in lines if line.strip()]
        elif para.strip():
            chunks.append(para.strip())
    sections = []
    for chunk in chunks:
        links = _good_links([(u.rstrip(".,;"), "") for u in _URL.findall(chunk)])
        body = _URL.sub("", chunk).strip(" :-\n")
        if links and len(body) >= MIN_SECTION_CHARS:
            sections.append(Section(title=_first_line(body), url=links[0][0], text=body))
    return sections


