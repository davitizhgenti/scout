"""Decide what you can apply to. Rules only; never overridden by a model.

You are described on three separate axes, because listings mix them up:

- citizenship   who you are ("EU citizens only" vs "Georgian nationals")
- study_country where you are enrolled ("students at EU universities", Erasmus+)
- work/visa     where you may work (`work_countries`) or travel briefly (`visa_free`)

Every surviving item gets one verdict, kept as a tag and in `eligibility.verdict`
with human-readable `eligibility.reasons`:

    eligible           nothing stands in the way
    needs_visa         possible, but a work permit or travel visa is needed
                       (also tagged no_sponsorship when the posting refuses to sponsor)
    check_eligibility  the wording is ambiguous; read the call

Items that are clearly impossible are dropped. Items from `keep_sources` (default:
recurring) are only ever dropped for being expired; otherwise they get a verdict too.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, ClassVar

from pydantic import BaseModel, Field, field_validator

from opp.core.item import Item
from opp.core.plugin import Context, Stage
from opp.core.registry import stage
from opp.core.vocab import DERIVED_TAGS, VERDICTS

EU = frozenset("AT BE BG CY CZ DE DK EE ES FI FR GR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split())
# Free movement: EU citizens may work in the EEA and Switzerland without a permit.
EU_WORK = EU | {"IS", "LI", "NO", "CH"}
EASTERN_PARTNERSHIP = frozenset({"AM", "AZ", "BY", "GE", "MD", "UA"})
WORK_KINDS = frozenset({"job", "internship", "research"})       # need a right to work on site
TRAVEL_KINDS = frozenset({"competition", "summer_school", "event"})   # short stays
DEFAULT_EXCLUDE = [r"\bsenior\b", r"\bsr\.?\s", r"\bstaff\b", r"\bprincipal\b", r"\bdirector\b",
                   r"\bhead\s+of\b", r"\bvice\s+president\b", r"\bpost-?doc", r"\bmanaging\s+director\b"]


@dataclass
class Assessment:
    verdict: str                                   # one of VERDICTS
    reasons: list[str]
    tags: list[str] = field(default_factory=list)  # extra tags: for_you, no_sponsorship


def work_countries(citizenship: str) -> frozenset[str]:
    """Where a citizen may work without a permit, by citizenship alone."""
    code = citizenship.upper()
    if code == "EU" or code in EU:
        return EU_WORK | ({code} if code != "EU" else set())
    return frozenset({code})


def _codes(values: list[str]) -> list[str]:
    return [v.upper() for v in values]


@stage("eligibility")
class Eligibility(Stage):
    today: ClassVar[Callable[[], date]] = date.today

    class Params(BaseModel):
        citizenship: str = Field("EU", description="Your citizenship: an ISO code (GE, BG ...) or EU. Rules out postings that require another nationality")
        study_country: str | None = Field(None, description="Country of the university you are enrolled at; makes 'students at EU universities' and Erasmus+ count you in. Unknown never excludes")
        levels: list[str] = Field(["bachelor", "any"], description="Degree levels you can apply for; items open only to other levels are dropped")
        year_of_study: int | None = Field(None, description="Your current year; drops items needing a later year or final-year students")
        program_years: int = Field(4, description="Length of your programme; 'final-year students' means year_of_study equals this")
        graduation_year: int | None = Field(None, description="Your graduation year; drops items for other graduation years and graduate roles for earlier classes")
        work_countries: list[str] | None = Field(None, description="Countries where you may work without sponsorship; default derived from citizenship (EU citizens: EU, EEA and Switzerland)")
        visa_free: list[str] | None = Field(None, description="Countries you may visit briefly without a visa (competitions, summer schools, events); default: work_countries")
        countries: list[str] = Field([], description="Countries you accept onsite; empty accepts anywhere. Items elsewhere are dropped unless remote")
        region: list[str] = Field([], description="Your home region; items onsite outside it are kept but tagged outside_region")
        allow_remote: bool = Field(True, description="Remote items skip the country and permit rules")
        # Hide postings that refuse sponsorship or need an existing right to work.
        # Off: they stay, tagged no_sponsorship, for you to judge.
        drop_no_sponsorship: bool = Field(True, description="Drop postings that refuse sponsorship or want an existing right to work. Off: they stay, tagged no_sponsorship")
        exchanges: list[str] = Field([], description="Exchange routes your university offers (erasmus, isep, bilateral); matching calls are tagged for_you")
        exclude_titles: list[str] = Field(DEFAULT_EXCLUDE, description="Regular expressions; titles matching one are dropped as too senior")
        keep_sources: list[str] = Field(["recurring"], description="Sources dropped only when expired, never for other rules (your hand-maintained programmes)")

        @field_validator("countries", "region", "work_countries", "visa_free")
        @classmethod
        def _upper(cls, value: list[str] | None) -> list[str] | None:
            return None if value is None else _codes(value)

    def __init__(self, params: Params):
        super().__init__(params)
        self._exclude = [re.compile(p, re.I) for p in params.exclude_titles]
        self._citizen = params.citizenship.upper()
        self._work = (frozenset(params.work_countries) if params.work_countries is not None
                      else work_countries(params.citizenship))
        self._visa_free = frozenset(params.visa_free) | self._work if params.visa_free is not None else self._work
        self._study = params.study_country.upper() if params.study_country else None

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        today = type(self).today()
        kept, dropped, verdicts = [], Counter(), Counter()
        for item in items:
            reason = self.reason_to_drop(item, today)
            if reason:
                dropped[reason] += 1
                ctx.drop(item.id, f"eligibility: {reason}")
                ctx.log.debug("dropped %s (%s): %s", item.id, reason, item.title)
                continue
            assessment = self.assess(item)
            self._label(item, assessment)
            verdicts[assessment.verdict] += 1
            kept.append(item)
        if dropped:
            ctx.log.info("dropped %d items: %s", sum(dropped.values()), dict(dropped))
        if verdicts:
            ctx.log.info("verdicts: %s", dict(verdicts))
        return kept

    # -- hard rules -------------------------------------------------------

    def reason_to_drop(self, item: Item, today: date) -> str | None:
        """The first rule an item clearly breaks, or None if you might apply."""
        if item.deadline is not None and item.deadline < today:
            return "expired"
        if self._kept_source(item):
            return None
        if any(p.search(item.title) for p in self._exclude):
            return "seniority"
        if item.level and "any" not in item.level and not set(item.level) & set(self.params.levels):
            return "level"
        rules = item.eligibility
        if not self._citizenship_ok(rules.get("citizenship")):
            return "citizenship"
        if rules.get("enrolment") and not self._enrolment_ok(rules["enrolment"]):
            return "enrolment"
        if rules.get("clearance"):
            return "clearance"
        if self.params.drop_no_sponsorship:
            if self._lacks_authorization(item):
                return "work_authorization"
            if self._refuses_sponsorship(item):
                return "sponsorship"
        if not self._location_ok(item):
            return "location"
        year = self.params.year_of_study
        if year and rules.get("year_min") and rules["year_min"] > year:
            return "year_of_study"
        if year and rules.get("final_year") and year < self.params.program_years:
            return "year_of_study"
        role_year = rules.get("graduate_role_year")
        if self.params.graduation_year and role_year and role_year < self.params.graduation_year:
            return "graduation_year"   # a full-time graduate role for an earlier class
        grad = rules.get("graduation")
        if self.params.graduation_year and grad and not grad[0] <= self.params.graduation_year <= grad[-1]:
            return "graduation_year"
        return None

    # -- verdicts ---------------------------------------------------------

    def assess(self, item: Item) -> Assessment:
        """A verdict for an item that survived the hard rules, with the reasons for it."""
        rules = item.eligibility
        reasons: list[str] = []
        tags: list[str] = []
        check = visa = False

        if self._kept_source(item):
            # Hand-maintained programs skip the hard rules, so state their conflicts here.
            if not self._citizenship_ok(rules.get("citizenship")):
                reasons.append(f"says {rules['citizenship']} citizens only")
                check = True
            if rules.get("enrolment") and not self._enrolment_ok(rules["enrolment"]):
                reasons.append(f"needs enrolment in {rules['enrolment']}")
                check = True
        if rules.get("enrolment") and self._enrolment_ok(rules["enrolment"]):
            reasons.append(f"open to students enrolled in {rules['enrolment']}; you study in {self._study}")
        routes = [r for r in rules.get("exchange") or [] if r in self.params.exchanges]
        if routes:
            reasons.append(f"you can apply through your university ({', '.join(routes)})")
            tags.append("for_you")
        elif rules.get("exchange"):
            reasons.append(f"goes through a home university ({', '.join(rules['exchange'])}): "
                           "check that yours takes part")
            check = True
        if rules.get("open_to_all"):
            reasons.append("open to all nationalities")
        targets = rules.get("targets") or []
        if self._citizen in targets or ("EAP" in targets and self._citizen in EASTERN_PARTNERSHIP):
            reasons.append("aimed at your nationality or region")
            tags.append("for_you")
        if rules.get("ambiguous_eu") and not rules.get("open_to_all"):
            reasons.append("mentions EU/European students or citizens: check whether it means citizenship "
                           "or where you study")
            check = True

        if not self._onsite_countries(item) and not self._remote_ok(item) and item.kind in WORK_KINDS:
            reasons.append("location not stated: you may need a work permit wherever it is")
            check = True

        if self._lacks_authorization(item):
            reasons.append(f"asks for an existing right to work in {rules['work_authorization']}")
            tags.append("no_sponsorship")
            visa = True
        elif self._refuses_sponsorship(item):
            reasons.append(f"says it will not sponsor a visa (onsite in {item.country})")
            tags.append("no_sponsorship")
            visa = True
        elif self._needs_permit(item):
            reasons.append(f"onsite in {item.country}: needs a work permit the employer must sponsor")
            visa = True
        elif self._needs_travel_visa(item):
            reasons.append(f"onsite in {item.country}: needs a visitor visa")
            visa = True

        if visa and rules.get("visa_support"):
            reasons.append("the posting says visa or travel costs are covered")
        if check:
            return Assessment("check_eligibility", reasons, tags)
        if visa:
            return Assessment("needs_visa", reasons, tags)
        return Assessment("eligible", reasons or ["no restrictions found"], tags)

    def _label(self, item: Item, assessment: Assessment) -> None:
        tags = [t for t in item.tags if t not in VERDICTS and t not in DERIVED_TAGS]
        tags += [assessment.verdict, *dict.fromkeys(assessment.tags)]
        onsite = self._onsite_countries(item)
        if self.params.region and onsite and not any(c in self.params.region for c in onsite):
            tags.append("outside_region")
        item.tags = tags
        item.eligibility = {**item.eligibility, "verdict": assessment.verdict, "reasons": assessment.reasons}

    # -- helpers ----------------------------------------------------------

    def _kept_source(self, item: Item) -> bool:
        return item.source.split(":", 1)[0] in self.params.keep_sources

    def _citizenship_ok(self, required: str | None) -> bool:
        if not required:
            return True
        if required == "EU":
            return self._citizen == "EU" or self._citizen in EU
        return required == self._citizen

    def _enrolment_ok(self, required: str) -> bool:
        if self._study is None:
            return True    # unknown: do not exclude
        return required == self._study or (required == "EU" and self._study in EU)

    def _authorized(self, auth: str) -> bool:
        if auth == "EU":
            return bool(self._work & EU)
        return auth in self._work

    def _onsite_countries(self, item: Item) -> list[str]:
        return item.eligibility.get("countries") or ([item.country] if item.country else [])

    def _remote_ok(self, item: Item) -> bool:
        return bool(item.remote) and self.params.allow_remote

    def _lacks_authorization(self, item: Item) -> bool:
        auth = item.eligibility.get("work_authorization")
        return bool(auth) and not self._authorized(auth) and not item.remote

    def _refuses_sponsorship(self, item: Item) -> bool:
        return bool(item.eligibility.get("no_sponsorship")) and self._outside_work_countries(item)

    def _outside_work_countries(self, item: Item) -> bool:
        """Onsite somewhere you have no right to work."""
        countries = self._onsite_countries(item)
        return bool(countries) and not self._remote_ok(item) and not any(c in self._work for c in countries)

    def _needs_permit(self, item: Item) -> bool:
        return item.kind in WORK_KINDS and self._outside_work_countries(item)

    def _needs_travel_visa(self, item: Item) -> bool:
        countries = self._onsite_countries(item)
        return (item.kind in TRAVEL_KINDS and bool(countries) and not self._remote_ok(item)
                and not any(c in self._visa_free for c in countries))

    def _location_ok(self, item: Item) -> bool:
        if not self.params.countries or self._remote_ok(item):
            return True
        countries = self._onsite_countries(item)
        return not countries or any(c in self.params.countries for c in countries)
