"""Microsoft Sway newsletters. Many career centres publish the weekly letter as a Sway and email only the
link. The page is script-rendered, but its content is one anonymous POST away, so a Sway is turned into
simple HTML (chapter titles -> <h2>, bold lead-ins -> <h3>, other paragraphs -> <p>) and cut up by the
same `split_newsletter` as an email body. Sophos/Proofpoint-style link wrappers are unwrapped."""

from __future__ import annotations

import base64
import gzip
import html
import json
import re
from urllib.parse import parse_qs, urlparse

SWAY_LINK = re.compile(r"https?://sway\.(?:cloud\.microsoft|office\.com)/(?:s/)?([A-Za-z0-9]{12,24})", re.I)
_WRAPPED = re.compile(r"protection\.sophos\.com", re.I)


def sway_ids(*bodies: str | None) -> list[str]:
    """Distinct Sway ids linked from email bodies, in order of appearance."""
    seen: dict[str, None] = {}
    for body in bodies:
        for m in SWAY_LINK.finditer(body or ""):
            seen.setdefault(m.group(1))
    return list(seen)


def sway_id(url_or_id: str) -> str:
    m = SWAY_LINK.search(url_or_id)
    return m.group(1) if m else url_or_id.strip()


def fetch_sway_html(http, url_or_id: str) -> tuple[str, str]:
    """(title, html) of one Sway, fetched anonymously."""
    sid = sway_id(url_or_id)
    r = http.post(f"https://sway.cloud.microsoft/s/{sid}/get?currentClientVersion=201",
                  data={"clientDevice": "0", "width": "1200", "height": "900", "viewOptionOverrides": "{}"})
    raw = r.content
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return sway_to_html(json.loads(raw))


def _unwrap(url: str | None) -> str | None:
    if url and _WRAPPED.search(url):
        u = parse_qs(urlparse(url).query).get("u", [""])[0]
        try:
            return base64.b64decode(u + "=" * (-len(u) % 4)).decode() or url
        except ValueError:
            return url
    return url


def _paragraphs(node, out: list[list[dict]]) -> None:
    if isinstance(node, dict):
        if node.get("type") == "Node-TextParagraph":
            runs = [r["props"] for edge in node.get("children", []) for r in edge.get("children", [])
                    if r.get("type") == "Node-TextRunElement"]
            if runs:
                out.append(runs)
        for v in node.values():
            _paragraphs(v, out)
    elif isinstance(node, list):
        for v in node:
            _paragraphs(v, out)


def sway_to_html(story: dict) -> tuple[str, str]:
    paras: list[list[dict]] = []
    _paragraphs(story, paras)
    title = ""
    parts: list[str] = []
    chapter: list[str] = []

    def flush() -> None:
        if chapter:
            parts.append(f"<h2>{html.escape(' '.join(chapter))}</h2>")
            chapter.clear()

    for runs in paras:
        text = "".join(r.get("Text") or "" for r in runs).strip()
        if not text:
            continue
        font = runs[0].get("FontKey") or ""
        if font.startswith("StoryTitle"):
            title = f"{title} {text}".strip()
        elif font.startswith("ChapterTitle"):
            chapter.append(text)
        else:
            flush()
            body = "".join(
                f'<a href="{html.escape(_unwrap(r["HyperlinkUri"]), quote=True)}">{html.escape(r.get("Text") or "")}</a>'
                if r.get("HyperlinkUri") else html.escape(r.get("Text") or "") for r in runs)
            lead_only = all((r.get("FontKey") or "").endswith("Emph") for r in runs) and not any(r.get("HyperlinkUri") for r in runs)
            parts.append(f"<h3>{body}</h3>" if lead_only else f"<p>{body}</p>")
    flush()
    return title, f"<html><body>{''.join(parts)}</body></html>"
