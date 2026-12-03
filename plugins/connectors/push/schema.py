from __future__ import annotations

from pydantic import Field

from scout.core.sdk import Record as Base


class Record(Base):
    """One item pushed through POST /ingest."""

    url: str = Field(description="Address of the opportunity (its identity)")
    title: str = Field(description="Name of the opportunity")
    source: str = Field("ingest", description="Label for where it came from, e.g. watch:imc")
    org: str | None = Field(None, description="Organisation offering it")
    kind: str | None = Field(None, description="job | internship | competition | scholarship | exchange | summer_school | research | event")
    description: str = Field("", description="Free text; eligibility and dates are extracted from it")
    location: str | None = Field(None, description="Where it takes place; mapped to a country by normalize")
    deadline: str | None = Field(None, description="Any date format; parsed by the normalize stage")
    tags: list[str] = Field([], description="Free-form labels")
