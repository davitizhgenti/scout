"""Generic text helpers shared by plugins: HTML to text, tokens, loose date parsing."""

from __future__ import annotations

import html
import re
from datetime import date, datetime, timezone

from selectolax.lexbor import LexborHTMLParser as HTMLParser

STOPWORDS = frozenset("""
a about above after again all also am an and any are as at be been before being below between
both but by can could did do does doing down during each few for from further had has have
having he her here hers him his how i if in into is it its itself just me more most my no nor
not now of off on once only or other our ours out over own same she should so some such than
that the their them then there these they this those through to too under until up very was
we were what when where which while who whom why will with would you your yours
""".split())

_BLOCK_TAGS = ("p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
               "tr", "table", "section", "article", "header", "footer", "blockquote")
_TOKEN = re.compile(r"[a-z0-9][a-z0-9+#.]*[a-z0-9+#]|[a-z0-9]")


def html_to_text(markup: str | None) -> str:
    """Readable plain text from HTML (entities decoded, scripts dropped, blocks on new lines)."""
    if not markup:
        return ""
    # Some APIs return HTML that is itself entity-escaped (&lt;p&gt;).
    if "&lt;" in markup and markup.count("&lt;") > markup.count("<"):
        markup = html.unescape(markup)
    if "<" not in markup:
        return _squeeze(html.unescape(markup))
    tree = HTMLParser(markup)
    for node in tree.css("script, style, noscript"):
        node.decompose()
    for tag in _BLOCK_TAGS:
        for node in tree.css(tag):
            node.insert_before("\n")
            node.insert_after("\n")
    root = tree.body or tree.root
    return _squeeze(root.text(separator="") if root else "")


def _squeeze(text: str) -> str:
    lines = (re.sub(r"[ \t ]+", " ", line).strip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def tokenize(text: str, stopwords: bool = True) -> list[str]:
    """Lowercase word tokens; keeps 'c++', 'c#' and dotted terms like 'node.js'."""
    tokens = _TOKEN.findall(text.lower())
    return [t for t in tokens if t not in STOPWORDS] if stopwords else tokens


def parse_loose_date(text: str | None, prefer_future: bool = True,
                     today: date | None = None) -> date | None:
    """Parse a human date ('30 Nov 2026', 'November 30', '2026-11-30') with dateparser."""
    if not text or not text.strip():
        return None
    text = text.strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    import dateparser  # imported lazily: it is slow to load

    base = datetime.combine(today or date.today(), datetime.min.time())
    settings = {"PREFER_DATES_FROM": "future" if prefer_future else "current_period",
                "RELATIVE_BASE": base, "PREFER_DAY_OF_MONTH": "last", "RETURN_AS_TIMEZONE_AWARE": False}
    parsed = dateparser.parse(text, settings=settings)
    return parsed.date() if parsed else None


def from_timestamp(value: float | int | None) -> date | None:
    if value in (None, ""):
        return None
    value = float(value)
    if value > 1e12:   # milliseconds
        value /= 1000
    return datetime.fromtimestamp(value, tz=timezone.utc).date()
