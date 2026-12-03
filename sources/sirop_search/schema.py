from __future__ import annotations

from pydantic import Field

from scout.core.sdk import Record as Base


class Record(Base):
    """One SIROP project: the search-result row, plus its project page when `details` is on."""

    url: str = Field(description="Project page, sirop.org/app/<uuid> (session tokens removed)")
    title: str = Field(description="Project title")
    university: str = Field("", description="Host university or institute, e.g. ETH Zurich")
    department: str = Field("", description="Group or department, with 'Other organizations' when several")
    abstract: str = Field("", description="Short description from the result list")
    fields: str = Field("", description="Scientific fields, comma separated, from the result list")
    types: list[str] = Field([], description="Project types (Bachelor Thesis, Master Thesis, Semester Project, "
                                             "Internship, Lab Practice, PhD Placement) and programme names")
    detail_loaded: bool = Field(False, description="Whether the project page was read")
    custom_fields: dict[str, str] = Field({}, description="Free-form fields the poster filled in, by label: "
                                                          "Application deadline, Program Website, Description, Goal ...")
    earliest_start: str | None = Field(None, description="Calendar: earliest start (YYYY-MM-DD); a past date means 'any time'")
    latest_end: str | None = Field(None, description="Calendar: latest end (YYYY-MM-DD)")
    labels: list[str] = Field([], description="Labels on the project page (types and programmes)")
    topics: list[str] = Field([], description="Topic tree entries, e.g. Information, Computing and Communication Sciences")
    unit: str | None = Field(None, description="Location block: the organisation unit hosting the project")
    other_organizations: list[str] = Field([], description="Other involved organisations")
