from __future__ import annotations

from datetime import date

from pydantic import ConfigDict, Field, field_validator

from opp.core.feed import Record as Base
from opp.core.item import KINDS


class Record(Base):
    """One entry of recurring.yaml. Unknown keys are rejected so typos are caught."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(description="Programme name")
    org: str | None = Field(None, description="Organisation running it")
    kind: str | None = Field(None, description="One of the Item kinds")
    url: str | None = Field(None, description="Official page; entries without one are tagged to_confirm")
    opens: date | None = Field(None, description="When applications open")
    deadline: date | None = Field(None, description="Application deadline; a passed one rolls forward a year")
    starts: date | None = Field(None, description="When the programme starts")
    expected: str | None = Field(None, description="Free-text expected timing while there is no firm deadline")
    note: str | None = Field(None, description="Your notes, e.g. eligibility rules")
    location: str | None = Field(None, description="Where it takes place")
    country: str | None = Field(None, description="ISO country code")
    remote: bool | None = Field(None, description="True when it can be done remotely")
    level: list[str] = Field([], description="bachelor, master, phd ...")
    tags: list[str] = Field([], description="Free-form labels")

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str | None) -> str | None:
        if value is not None and value not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        return value
