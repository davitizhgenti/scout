"""Fill `deadline`, `starts`, `level` and `eligibility` from the text.

1. Structured fields from the source win: nothing already set is overwritten.
2. Regex around trigger words plus dateparser, preferring future dates.
3. Optional (ML extra): GLiNER, only for items still missing a deadline.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Callable, ClassVar

from pydantic import BaseModel, Field

from opp.core.item import Item
from opp.core.plugin import Context, Stage
from opp.core.registry import stage
from opp.core.text import parse_loose_date

_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_DATE = re.compile(
    r"\b(?:"
    r"\d{4}-\d{2}-\d{2}"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH},?(?:\s+\d{{4}})?"
    rf"|{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?"
    r"|\d{1,2}[./]\d{1,2}[./]\d{2,4}"
    r")\b", re.I)
_DEADLINE_TRIGGER = re.compile(
    r"\b(?:application\s+deadline|deadline|apply\s+(?:by|before|until)|"
    r"applications?\s+(?:close|closes|closing|are\s+due|due|open\s+until)|closing\s+date|"
    r"submit(?:ted)?\s+(?:by|before)|due\s+(?:date|by)|until|no\s+later\s+than|"
    r"register\s+by|registration\s+(?:closes|deadline|ends))\b", re.I)
_START_TRIGGER = re.compile(
    r"\b(?:start(?:ing)?\s+date|starts?\s+(?:on|in)|starting(?:\s+(?:on|in))?|commenc\w+(?:\s+on)?|"
    r"programme\s+(?:runs|starts|begins)|program\s+(?:runs|starts|begins)|begins?\s+(?:on|in))\b", re.I)
WINDOW = 80

_LEVELS = {
    "bachelor": re.compile(r"\b(?:bachelor'?s?|undergraduates?|undergrad|b\.?sc|BA|BS)\b", re.I),
    "master": re.compile(r"\b(?:master'?s?|m\.?sc|mphil|msc)\b", re.I),
    "phd": re.compile(r"\b(?:ph\.?\s?d\.?|doctoral|doctorate)\b", re.I),
    "postdoc": re.compile(r"\b(?:post-?doc(?:toral)?)\b", re.I),
    "school": re.compile(r"\b(?:high[- ]school|secondary[- ](?:school\s+)?(?:students?|pupils?)|secondary[- ]school|school\s+pupils?|pupils)\b", re.I),
}
_CASE_SENSITIVE = {"BA", "BS"}
# Requirements on who you are (nationality) ...
_CITIZENSHIP = [
    ("US", re.compile(r"\b(?:u\.?s\.?|united states)\s+(?:citizens?|citizenship|persons?)\b(?:\s+only|\s+(?:is\s+)?required)?|"
                      r"must\s+be\s+(?:a\s+)?(?:u\.?s\.?|united states)\s+citizen", re.I)),
    ("GB", re.compile(r"\b(?:uk|british)\s+(?:citizens?|nationals?)\s+only\b", re.I)),
    ("EU", re.compile(r"\b(?:only|exclusively|restricted\s+to|reserved\s+for)\s+(?:open\s+to\s+)?(?:eu|eea|eu/eea)\s+"
                      r"(?:citizens|nationals)|\b(?:eu|eea|eu/eea)\s+(?:citizens|nationals)\s+only|"
                      r"\bmust\s+(?:be|hold)\s+(?:an?\s+)?(?:eu|eea|eu/eea)\s+(?:citizen|national|passport)|"
                      r"\bcitizens?\s+of\s+(?:an?\s+)?(?:eu|european\s+union)\s+member\s+states?\s+only", re.I)),
    ("BG", re.compile(r"\bbulgarian\s+(?:citizens|nationals)\s+only|\bmust\s+be\s+(?:a\s+)?bulgarian\s+(?:citizen|national)|"
                      r"\bbulgarian\s+citizenship\s+(?:is\s+)?required", re.I)),
]
# ... versus where you study, which is a different test.
_ENROLMENT = [
    ("EU", re.compile(r"\b(?:enrolled|studying|registered)\s+(?:at|in)\s+(?:an?\s+)?(?:eu|european|eu/eea)\s+"
                      r"(?:universit|higher\s+education|institution)|"
                      r"\bstudents?\s+(?:at|of|from)\s+(?:an?\s+)?(?:eu|european)\s+universit|"
                      r"\b(?:eu|european)[- ]based\s+universit", re.I)),
    ("BG", re.compile(r"\bbulgarian\s+universit|\buniversit\w*\s+in\s+bulgaria|\bstudents?\s+in\s+bulgaria", re.I)),
]
_OPEN_TO_ALL = re.compile(
    r"\b(?:all|any)\s+nationalities\b|\bregardless\s+of\s+(?:nationality|citizenship)|"
    r"\bopen\s+to\s+(?:international\s+students|(?:all\s+)?students\s+(?:from\s+)?(?:worldwide|all\s+countries))|"
    r"\binternational\s+(?:students|applicants)\s+(?:are\s+)?(?:welcome|eligible|encouraged)", re.I)
_TARGETS = [
    ("GE", re.compile(r"\bgeorgian\s+(?:citizens?|nationals?|students?)|\b(?:students?|applicants?)\s+from\s+georgia\b", re.I)),
    ("EAP", re.compile(r"\beastern\s+partnership\b|\beap\s+countries\b|\beuropean\s+neighbou?rhood\b|\bsouth(?:ern)?\s+caucasus\b", re.I)),
]
# "European students" or a bare "EU citizens" may be a requirement, a fee rule or
# about enrolment; the reader has to check.
_AMBIGUOUS_EU = re.compile(r"\b(?:eu|european)\s+students\b|\b(?:eu|eea|eu/eea)\s+(?:citizens|nationals)\b|"
                           r"\bbulgarian\s+(?:citizens|nationals)\b", re.I)
# Exchange routes that go through your home university.
_EXCHANGES = [
    ("erasmus", re.compile(r"\berasmus\b", re.I)),
    ("isep", re.compile(r"\bISEP\b|\binternational\s+student\s+exchange\s+programs?\b")),
    ("bilateral", re.compile(r"\bbilateral\s+(?:exchange|agreement)|\bexchange\s+agreement|\bpartner\s+universit|"
                             r"\bnominated\s+by\s+(?:your|their|the\s+home)\s+universit|\bindividual\s+exchange", re.I)),
]
_VISA_SUPPORT = re.compile(
    r"\bvisa\s+(?:expenses|costs?|fees?)?\s*(?:will\s+be\s+|are\s+|is\s+)?(?:covered|paid|reimbursed|provided)|"
    r"\b(?:covers?|cover|pays?|reimburs\w+)\s+(?:your\s+)?(?:travel\s+and\s+)?visa\b|"
    r"\bvisa\s+(?:support|assistance|sponsorship\s+(?:is\s+)?(?:available|provided))|"
    r"\b(?:we|will)\s+(?:help|assist|support)[^.]{0,40}\bvisa\b", re.I)
_CLEARANCE = re.compile(r"\bsecurity\s+clearance\b|\b(?:ts/sci|top\s+secret)\b", re.I)
_WORK_AUTH = re.compile(
    r"\b(?:authori[sz]ed|eligible|right|permission)\s+to\s+work\s+in\s+(?:the\s+)?"
    r"(u\.?s\.?|united states|uk|united kingdom|eu|european union|eea)\b", re.I)
_NO_SPONSOR = re.compile(r"\b(?:no|not|unable\s+to|cannot|will\s+not|do\s+not)\s+(?:provide\s+|offer\s+)?(?:visa\s+)?sponsor(?:ship)?\b", re.I)
_ORDINAL = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4}
_YEAR_MIN = re.compile(
    r"\b(first|second|third|fourth|1st|2nd|3rd|4th)[-\s]year\s+(?:students?\s+)?(?:or\s+(?:above|higher|later)|and\s+above|onwards)", re.I)
_RISING = {"rising sophomore": 1, "rising junior": 2, "rising senior": 3, "penultimate year": 2}
_FINAL_YEAR = re.compile(r"\bfinal[- ]year\s+(?:students?|undergraduates?|bachelor)", re.I)
# Graduation requirements, not "Graduate Software Engineer": verb phrases only, up to the sentence end.
_GRADUATION = re.compile(
    r"\b(?:graduating|(?:to|will|who)\s+graduate|graduation\s+(?:date|year)|expected\s+graduation|"
    r"graduate\s+(?:in|between|by|from|before|after)|class\s+of)\b([^.;!?\n]{0,60})", re.I)
# "Graduate Trader 2027", "New Grad 2027": full-time roles starting that year.
_GRADUATE_ROLE = re.compile(
    r"\b(?:graduate|new\s+grad)\b(?!\s+(?:school|in|between|by|from|before|after)\b)[^\n.;!?]{0,60}?\b(20[2-4]\d)\b|"
    r"\b(20[2-4]\d)\b[^\n.;!?]{0,30}?\b(?:graduate|new\s+grad)\s+(?:program|role|position|scheme|hire)", re.I)
_LATER = re.compile(r"\b(?:or\s+(?:later|after)|onwards|and\s+beyond|or\s+beyond)\b", re.I)
_EARLIER = re.compile(r"\b(?:or\s+(?:earlier|before))\b", re.I)
_YEAR = re.compile(r"\b(20[2-4]\d)\b")
_AUTH_CODES = {"us": "US", "u.s.": "US", "united states": "US", "uk": "GB", "united kingdom": "GB",
               "eu": "EU", "european union": "EU", "eea": "EU"}


def find_dates(text: str, trigger: re.Pattern, today: date) -> list[date]:
    """Dates that follow a trigger phrase within a short window."""
    found = []
    for m in trigger.finditer(text):
        window = text[m.end(): m.end() + WINDOW]
        if d := _DATE.search(window):
            parsed = _parse(d.group(0), today)
            if parsed:
                found.append(parsed)
    return found


def _parse(text: str, today: date) -> date | None:
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text, flags=re.I).replace(" of ", " ")
    numeric = re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{2,4})", text)
    if numeric:   # European day-first order
        day, month, year = (int(g) for g in numeric.groups())
        year += 2000 if year < 100 else 0
        try:
            return date(year, month, day)
        except ValueError:
            return None
    return parse_loose_date(text, today=today)


def pick(dates: list[date], today: date) -> date | None:
    """The earliest future date; failing that, the most recent past one."""
    future = [d for d in dates if d >= today]
    if future:
        return min(future)
    return max(dates) if dates else None


def detect_levels(text: str) -> list[str]:
    levels = []
    for level, pattern in _LEVELS.items():
        for m in pattern.finditer(text):
            if m.group(0) in _CASE_SENSITIVE or m.group(0).upper() not in _CASE_SENSITIVE:
                levels.append(level)
                break
    return sorted(levels)


def detect_eligibility(text: str) -> dict[str, Any]:
    """Who may apply, as stated in the text. The eligibility stage judges it against you."""
    out: dict[str, Any] = {}
    for code, pattern in _CITIZENSHIP:
        if pattern.search(text):
            out["citizenship"] = code
            break
    for code, pattern in _ENROLMENT:
        if pattern.search(text):
            out["enrolment"] = code
            break
    if _OPEN_TO_ALL.search(text):
        out["open_to_all"] = True
    targets = [code for code, pattern in _TARGETS if pattern.search(text)]
    if targets:
        out["targets"] = targets
    if _AMBIGUOUS_EU.search(text) and "citizenship" not in out and "enrolment" not in out:
        out["ambiguous_eu"] = True
    exchanges = [name for name, pattern in _EXCHANGES if pattern.search(text)]
    if exchanges:
        out["exchange"] = exchanges
    if _CLEARANCE.search(text):
        out["clearance"] = True
    if _VISA_SUPPORT.search(text):
        out["visa_support"] = True
    if m := _WORK_AUTH.search(text):
        out["work_authorization"] = _AUTH_CODES.get(m.group(1).lower().rstrip("."), m.group(1).upper())
    if _NO_SPONSOR.search(text):
        out["no_sponsorship"] = True
    lowered = text.lower()
    year_min = [n for phrase, n in _RISING.items() if phrase in lowered]
    year_min += [_ORDINAL[m.group(1).lower()] for m in _YEAR_MIN.finditer(text)]
    if year_min:
        out["year_min"] = min(year_min)
    if _FINAL_YEAR.search(text):
        out["final_year"] = True
    title = text.split("\n", 1)[0]
    if m := _GRADUATE_ROLE.search(title):
        out["graduate_role_year"] = int(m.group(1) or m.group(2))
    for m in _GRADUATION.finditer(text):
        years = [int(y) for y in _YEAR.findall(m.group(1))]
        if years:
            low, high = min(years), max(years)
            if _LATER.search(m.group(1)):
                high = 2100
            if _EARLIER.search(m.group(1)):
                low = 2000
            out["graduation"] = [low, high]
            break
    return out


@stage("extract")
class Extract(Stage):
    preview = True
    today: ClassVar[Callable[[], date]] = date.today
    GLINER_LABELS: ClassVar[list[str]] = ["application deadline", "start date", "degree level",
                                          "nationality requirement"]

    class Params(BaseModel):
        model: str | None = Field(None, description="GLiNER model that fills deadlines still missing after the rules (ml extra), e.g. urchade/gliner_multi-v2.1; null uses rules only")
        threshold: float = Field(0.5, description="Minimum GLiNER confidence for an entity")
        max_chars: int = Field(3000, description="Characters of text given to GLiNER")

    def __init__(self, params: Params):
        super().__init__(params)
        self._gliner: Any = None
        self._gliner_unavailable = False

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        today = type(self).today()
        for item in items:
            self.extract(item, today)
        missing = [i for i in items if i.deadline is None]
        if self.params.model and missing:
            self._run_gliner(missing, ctx, today)
        return items

    def extract(self, item: Item, today: date) -> Item:
        text = f"{item.title}\n{item.description}"
        if item.deadline is None:
            item.deadline = pick(find_dates(text, _DEADLINE_TRIGGER, today), today)
        if item.starts is None:
            item.starts = pick(find_dates(text, _START_TRIGGER, today), today)
        if not item.level:
            item.level = detect_levels(text)
        for key, value in detect_eligibility(text).items():
            item.eligibility.setdefault(key, value)
        return item

    def _model(self, ctx: Context) -> Any:
        if self._gliner is None and not self._gliner_unavailable:
            try:
                from gliner import GLiNER
            except ImportError:
                ctx.log.warning("gliner is not installed; extract uses rules only")
                self._gliner_unavailable = True
                return None
            self._gliner = GLiNER.from_pretrained(self.params.model).to(ctx.device)
        return self._gliner

    def _run_gliner(self, items: list[Item], ctx: Context, today: date) -> None:
        model = self._model(ctx)
        if model is None:
            return
        for item in items:
            text = f"{item.title}\n{item.description}"[: self.params.max_chars]
            entities = model.predict_entities(text, self.GLINER_LABELS, threshold=self.params.threshold)
            by_label: dict[str, list[dict]] = {}
            for e in sorted(entities, key=lambda e: -e["score"]):
                by_label.setdefault(e["label"], []).append(e)
            if item.deadline is None:
                item.deadline = pick([d for e in by_label.get("application deadline", [])
                                      if (d := _parse(e["text"], today))], today)
            if item.starts is None:
                item.starts = pick([d for e in by_label.get("start date", [])
                                    if (d := _parse(e["text"], today))], today)
            if not item.level:
                item.level = sorted({lvl for e in by_label.get("degree level", [])
                                     for lvl in detect_levels(e["text"])})
            if nationality := by_label.get("nationality requirement"):
                item.eligibility.setdefault("nationality_note", nationality[0]["text"])
