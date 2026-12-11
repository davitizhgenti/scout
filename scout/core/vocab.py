"""The controlled vocabularies of the engine, in one place.

Stages write these values and the API publishes them (GET /schema), so what a client can
rely on is defined here and nowhere else.
"""

from __future__ import annotations

from typing import Literal

from scout.core.item import KINDS, OUTCOMES, SLOTS, STATUSES

LEVELS = {
    "bachelor": "open to bachelor's students",
    "master": "open to master's students",
    "phd": "doctoral level",
    "postdoc": "postdoctoral level",
    "school": "for school pupils (never fits a university student)",
    "any": "no level restriction",
}

LABELS = {
    "up": "good suggestion (teaches the ranker)",
    "down": "bad suggestion (teaches the ranker)",
    "saved": "keep for later (sets status)",
    "applied": "you applied (sets status)",
    "dismissed": "hide it (sets status)",
    "interview": "you were invited to interview (sets status)",
    "accepted": "you got it: offer or admission (sets status)",
    "won": "you won it (sets status)",
    "rejected": "you applied and it did not work out (sets status)",
    "new": "put it back as if untouched (undo; sets status)",
}
# Across feeds, the status that matters most first.
STATUS_ORDER = ("accepted", "won", "interview", "applied", "rejected", "saved", "new", "dismissed")
APPLIED = frozenset({"applied", *OUTCOMES})                       # every status that means you applied

SLOT_DESCRIPTIONS = {
    "core": "one of the best matches for your goals",
    "stretch": "outside your goals, worth a look: an adjacent field or a bigger reach",
    "explore": "an uncertain pick the ranker is testing, to learn what you like",
}

VERDICTS = {
    "eligible": "nothing stands in the way",
    "needs_visa": "possible, but a work permit or visitor visa is needed",
    "check_eligibility": "the wording is ambiguous: read the call",
}
VERDICT_ORDER = ("eligible", "check_eligibility", "needs_visa")   # across feeds, the most favourable first

# The same values as types, for request and response models.
Status = Literal[STATUSES]
Label = Literal[tuple(LABELS)]

DERIVED_TAGS = {
    "for_you": "aimed at your nationality or region, or reachable through your university",
    "no_sponsorship": "the posting refuses visa sponsorship or wants an existing right to work",
    "outside_region": "onsite outside your configured region",
}

# Keys written into Item.eligibility, by the extract stage unless noted.
ELIGIBILITY_KEYS = {
    "citizenship": "nationality the posting requires: EU, US, GB or BG",
    "enrolment": "where the applicant must be enrolled: EU or BG",
    "open_to_all": "true when all nationalities are explicitly welcome",
    "targets": "groups the call is aimed at: GE (Georgians), EAP (Eastern Partnership)",
    "ambiguous_eu": "true when it says 'EU students' without saying citizenship or enrolment",
    "exchange": "exchange routes mentioned: erasmus, isep, bilateral",
    "clearance": "true when a security clearance is required",
    "visa_support": "true when visa or travel costs are said to be covered",
    "work_authorization": "existing right to work required: US, GB or EU",
    "no_sponsorship": "true when visa sponsorship is refused",
    "year_min": "minimum year of study (1-4)",
    "final_year": "true when only final-year students may apply",
    "graduate_role_year": "graduating class a full-time graduate role is for",
    "graduation": "[first, last] graduation years accepted",
    "countries": "ISO codes when a location names several countries (set by normalize)",
    "verdict": "eligibility verdict, one of the VERDICTS (set by the eligibility stage)",
    "reasons": "human-readable reasons behind the verdict (set by the eligibility stage)",
}

KIND_DESCRIPTIONS = {
    "job": "a regular job", "internship": "internship, traineeship or placement",
    "competition": "contest, hackathon, olympiad, datathon", "scholarship": "scholarship, grant or bursary",
    "exchange": "exchange semester or study abroad", "summer_school": "summer or winter school",
    "research": "research fellowship, thesis project or lab placement", "event": "webinar, workshop, fair or talk",
}


def vocabularies() -> dict[str, dict[str, str]]:
    """Everything above as plain dicts, for the API and the generated docs."""
    return {
        "kinds": {k: KIND_DESCRIPTIONS.get(k, "") for k in KINDS},
        "statuses": {s: "" for s in STATUSES},
        "outcomes": {o: LABELS[o] for o in OUTCOMES},
        "slots": {s: SLOT_DESCRIPTIONS[s] for s in SLOTS},
        "levels": LEVELS, "labels": LABELS, "verdicts": VERDICTS,
        "derived_tags": DERIVED_TAGS, "eligibility_keys": ELIGIBILITY_KEYS,
    }
