"""Canonical URLs, clean text, parsed dates, country codes and a remote flag. Rules only."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from opp.core.item import KINDS, Item, canonical_url, make_id
from opp.core.plugin import Context, Stage
from opp.core.registry import stage
from opp.core.text import html_to_text, parse_loose_date

MAX_DESCRIPTION = 20_000

COUNTRIES = {
    "AT": ["austria", "österreich", "vienna", "wien", "graz", "linz", "salzburg", "innsbruck"],
    "BE": ["belgium", "belgique", "belgië", "brussels", "bruxelles", "antwerp", "ghent", "leuven"],
    "BG": ["bulgaria", "българия", "sofia", "софия", "plovdiv", "varna", "burgas"],
    "CH": ["switzerland", "schweiz", "suisse", "zurich", "zürich", "geneva", "genève", "basel",
           "lausanne", "bern", "zug", "lugano", "nyon", "kreuzlingen", "winterthur", "st. gallen"],
    "CZ": ["czech republic", "czechia", "prague", "praha", "brno"],
    "DE": ["germany", "deutschland", "berlin", "munich", "münchen", "frankfurt", "hamburg",
           "cologne", "köln", "stuttgart", "düsseldorf", "heidelberg", "aachen", "bonn"],
    "DK": ["denmark", "danmark", "copenhagen", "københavn", "aarhus"],
    "EE": ["estonia", "tallinn", "tartu"],
    "ES": ["spain", "españa", "madrid", "barcelona", "valencia"],
    "FI": ["finland", "helsinki", "espoo"],
    "FR": ["france", "paris", "lyon", "marseille", "toulouse", "grenoble", "nice"],
    "GB": ["united kingdom", "uk", "u.k.", "great britain", "england", "scotland", "wales",
           "london", "cambridge", "oxford", "manchester", "edinburgh", "bristol", "glasgow"],
    "GR": ["greece", "athens", "thessaloniki"],
    "HU": ["hungary", "budapest"],
    "IE": ["ireland", "dublin", "cork", "galway"],
    "IT": ["italy", "italia", "milan", "milano", "rome", "roma", "turin", "torino", "bologna"],
    "LU": ["luxembourg"],
    "NL": ["netherlands", "the netherlands", "nederland", "holland", "amsterdam", "rotterdam",
           "the hague", "den haag", "utrecht", "eindhoven", "delft", "leiden", "tilburg", "groningen"],
    "NO": ["norway", "norge", "oslo", "bergen"],
    "PL": ["poland", "polska", "warsaw", "warszawa", "krakow", "kraków", "wroclaw", "wrocław"],
    "PT": ["portugal", "lisbon", "lisboa", "porto"],
    "RO": ["romania", "bucharest", "cluj-napoca", "cluj"],
    "SE": ["sweden", "sverige", "stockholm", "gothenburg", "göteborg", "lund", "uppsala"],
    "CY": ["cyprus", "nicosia", "limassol"],
    "HR": ["croatia", "zagreb", "split"],
    "IS": ["iceland", "reykjavik", "reykjavík"],
    "LI": ["liechtenstein", "vaduz"],
    "LT": ["lithuania", "vilnius", "kaunas"],
    "LV": ["latvia", "riga"],
    "MT": ["malta", "valletta"],
    "SI": ["slovenia", "ljubljana"],
    "SK": ["slovakia", "bratislava"],
    "AL": ["albania", "tirana"],
    "BA": ["bosnia and herzegovina", "bosnia", "sarajevo"],
    "ME": ["montenegro", "podgorica"],
    "MK": ["north macedonia", "macedonia", "skopje"],
    "RS": ["serbia", "belgrade", "novi sad"],
    "XK": ["kosovo", "pristina", "prishtina"],
    "GE": ["georgia", "sakartvelo", "საქართველო", "tbilisi", "თბილისი", "batumi", "kutaisi"],
    "MD": ["moldova", "chisinau", "chișinău"],
    "UA": ["ukraine", "kyiv", "kiev", "lviv", "kharkiv", "odesa"],
    "AE": ["united arab emirates", "uae", "dubai", "abu dhabi"],
    "AU": ["australia", "sydney", "melbourne"],
    "CA": ["canada", "toronto", "montreal", "montréal", "vancouver", "waterloo"],
    "CN": ["china", "shanghai", "beijing", "shenzhen"],
    "HK": ["hong kong"],
    "IL": ["israel", "tel aviv"],
    "IN": ["india", "bangalore", "bengaluru", "mumbai", "hyderabad", "gurgaon", "gurugram", "pune",
           "gift city", "chennai", "new delhi"],
    "JP": ["japan", "tokyo"],
    "KR": ["south korea", "korea", "seoul"],
    "SG": ["singapore"],
    "TW": ["taiwan", "taipei"],
    "BR": ["brazil", "são paulo", "sao paulo"],
    "US": ["united states", "usa", "u.s.", "us", "america", "new york", "nyc", "chicago",
           "boston", "san francisco", "austin", "seattle", "miami", "philadelphia", "houston",
           "los angeles", "atlanta", "greenwich", "princeton", "new jersey", "jersey city", "bala cynwyd",
           "california", "texas", "illinois", "massachusetts", "pennsylvania", "washington, dc"],
}
US_STATES = frozenset("""AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT
NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC""".split())
_STATE_RE = re.compile(r",\s*([A-Z]{2})\b")
_PLACE_TO_CODE = {place: code for code, places in COUNTRIES.items() for place in places}
_PLACE_RE = re.compile(r"(?<![\w.])(" + "|".join(
    re.escape(p) for p in sorted(_PLACE_TO_CODE, key=len, reverse=True)) + r")(?![\w])", re.I)
_REMOTE_RE = re.compile(r"\b(remote|anywhere|worldwide|work from home|wfh|fully distributed|online)\b", re.I)
_HYBRID_RE = re.compile(r"\bhybrid\b", re.I)


def countries_in(location: str) -> list[str]:
    """ISO codes for every place named in a location string, in order of appearance."""
    codes: list[str] = []
    for match in _PLACE_RE.finditer(location):
        place = match.group(1).lower()
        # 'US'/'UK' only count when written in capitals, so 'us' in prose does not match.
        if place in ("us", "uk") and match.group(1) != match.group(1).upper():
            continue
        code = _PLACE_TO_CODE[place]
        if code not in codes:
            codes.append(code)
    # "Atlanta, Georgia" and "Georgia, USA" are the US state, not the country.
    if "GE" in codes and ("US" in codes or re.search(r",\s*GA\b", location)):
        codes = [c for c in codes if c != "GE"]
        if "US" not in codes:
            codes.append("US")
    # "Dallas, TX": a US state code after a comma. DE and IN are skipped because
    # "Heiligenhaus, DE" and "Pune, IN" mean Germany and India far more often.
    if not codes and any(m.group(1) in US_STATES - {"DE", "IN"} for m in _STATE_RE.finditer(location)):
        codes.append("US")
    return codes


@stage("normalize")
class Normalize(Stage):
    preview = True

    class Params(BaseModel):
        max_description: int = Field(MAX_DESCRIPTION, description="Longest description kept, in characters")

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        return [self.normalize(item) for item in items]

    def normalize(self, item: Item) -> Item:
        old_url = item.url
        item.url = canonical_url(item.url)
        for s in item.sightings:
            if s.get("url") == old_url:
                s["url"] = item.url
        item.title = re.sub(r"\s+", " ", html_to_text(item.title)).strip()
        item.id = make_id(item.url, item.source, item.title)
        item.description = html_to_text(item.description)[: self.params.max_description]
        if item.org:
            item.org = re.sub(r"\s+", " ", item.org).strip() or None
        item.kind = item.kind.lower().strip() if item.kind else None
        if item.kind not in KINDS:
            item.kind = None
        for field in ("deadline", "starts"):
            value = getattr(item, field)
            if isinstance(value, str):
                setattr(item, field, parse_loose_date(value))
        item.level = sorted({lvl.lower().strip() for lvl in item.level if lvl})
        item.tags = list(dict.fromkeys(t.strip() for t in item.tags if t and t.strip()))
        self._place(item)
        return item

    @staticmethod
    def _place(item: Item) -> None:
        location = (item.location or "").strip()
        item.location = location or None
        if location:
            codes = countries_in(location)
            if codes:
                item.country = item.country or codes[0]
                if len(codes) > 1:
                    item.eligibility.setdefault("countries", codes)
        if item.country:
            item.country = item.country.upper()
        if item.remote is None:
            if _REMOTE_RE.search(location) or _REMOTE_RE.search(item.title):
                item.remote = not _HYBRID_RE.search(location)
            elif location:
                item.remote = False
