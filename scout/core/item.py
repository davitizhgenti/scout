"""The Item schema: the only data structure plugins share."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

KINDS = ("job", "internship", "competition", "scholarship", "exchange",
         "summer_school", "research", "event")
OUTCOMES = ("interview", "accepted", "won", "rejected")      # what came of an application
STATUSES = ("new", "saved", "applied", "dismissed", *OUTCOMES)
SLOTS = ("core", "stretch", "explore")                       # why an item holds its place in a digest

_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:(?!\d)", re.I)     # a scheme, not host:port
TRACKING_PARAMS = frozenset({
    "gclid", "fbclid", "msclkid", "yclid", "igshid", "mc_cid", "mc_eid",
    "_hsenc", "_hsmi", "gh_src", "ref", "referrer",
})


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def to_iso(value: date | datetime | None) -> str | None:
    """Dates as YYYY-MM-DD, datetimes as UTC YYYY-MM-DDTHH:MM:SSZ (sortable as text)."""
    if value is None or isinstance(value, str):
        return value   # unparsed source strings pass through for normalize to handle
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return value.isoformat()


def parse_datetime(value: str | datetime | None) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_date(value: str | date | None) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(value[:10])


def canonical_url(url: str | None) -> str:
    """Lowercase scheme and host, drop default ports, fragments, tracking params
    and trailing slashes, and sort the query so equal URLs compare equal. Anything that is not a web address
    (javascript:, mailto:, data: ...) has no canonical form: ''."""
    url = (url or "").strip()
    if not url or (_SCHEME.match(url) and not url.lower().startswith(("http://", "https://"))):
        return ""
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:                   # "host:abc": not a port, not a usable address
        return ""
    if port and (scheme, port) not in (("http", 80), ("https", 443)):
        host = f"{host}:{port}"
    path = parts.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    query = sorted(
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    )
    return urlunsplit((scheme, host, path, urlencode(query), ""))


def make_id(url: str | None, source: str = "", title: str = "") -> str:
    """sha1 of the canonical URL; items without a URL fall back to source + title."""
    key = canonical_url(url) or f"{source}|{title.strip().lower()}"
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def record_key(url: str | None, title: str) -> str:
    """Identity of a posting within one source: its URL, or its title when it has none (hand-written
    entries). Links an item's sighting to the native record it came from."""
    url = canonical_url(url)
    return url or f"title:{title.strip().lower()}"


_DATE_FIELDS = ("deadline", "starts")
_DATETIME_FIELDS = ("first_seen", "last_seen")


@dataclass
class Item:
    id: str                       # sha1 of the canonical URL
    url: str
    title: str
    source: str                   # e.g. "greenhouse:optiverus"
    org: str | None = None
    kind: str | None = None       # one of KINDS
    description: str = ""
    location: str | None = None
    country: str | None = None    # ISO 3166-1 alpha-2
    remote: bool | None = None
    deadline: date | None = None
    starts: date | None = None
    level: list[str] = field(default_factory=list)    # bachelor | master | phd | any
    eligibility: dict = field(default_factory=dict)   # citizenship, year_min, ...
    tags: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)   # subject areas, from config/domains.yaml: finance.quant, cs.ml ...
    # One feed's decisions about the item (empty on corpus items):
    score: float | None = None
    why: dict = field(default_factory=dict)           # what the score is made of
    explore: bool = False
    serves: list[str] = field(default_factory=list)   # ids of the profile's goals it serves
    position: int | None = None   # its place in the feed's composed list (None: not a candidate for the digest)
    slot: str | None = None       # one of SLOTS
    status: str = "new"           # one of STATUSES
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    simhash: int | None = None    # set by dedup, stored for later comparisons
    sightings: list[dict] = field(default_factory=list)  # {source, url, seen_at}, new ones only

    def clear_personal(self) -> None:
        """Forget every feed's decisions, so a feed starts from the plain corpus facts."""
        self.score, self.why, self.explore, self.status = None, {}, False, "new"
        self.serves, self.position, self.slot = [], None, None

    @classmethod
    def new(cls, url: str | None, title: str, source: str, **kw: Any) -> Item:
        url = canonical_url(url)
        return cls(id=make_id(url, source, title), url=url, title=title.strip(),
                   source=source, **kw)

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe dict; the inverse of from_dict."""
        d = asdict(self)
        for name in _DATE_FIELDS + _DATETIME_FIELDS:
            d[name] = to_iso(d[name])
        for s in d["sightings"]:
            if isinstance(s.get("seen_at"), datetime):
                s["seen_at"] = to_iso(s["seen_at"])
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Item:
        known = {f.name for f in fields(cls)}
        d = {k: v for k, v in data.items() if k in known}
        for name in _DATE_FIELDS:
            if name in d and not isinstance(d[name], date):
                d[name] = _lenient_date(d[name])
        for name in _DATETIME_FIELDS:
            if name in d:
                d[name] = parse_datetime(d[name])
        d.setdefault("id", make_id(d.get("url"), d.get("source", ""), d.get("title", "")))
        return cls(**d)


def _lenient_date(value: Any) -> date | str | None:
    """Keep unparseable strings so the normalize stage can try harder."""
    if value is None or value == "":
        return None
    try:
        return parse_date(value)
    except (TypeError, ValueError):
        return value
