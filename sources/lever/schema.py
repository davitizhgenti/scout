from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from scout.core.sdk import Record as Base


class Categories(BaseModel):
    model_config = ConfigDict(extra="allow")
    commitment: str | None = Field(None, description="Employment type, e.g. 'Regular Full Time', 'Intern'")
    department: str | None = None
    team: str | None = None
    location: str | None = None
    allLocations: list[str] = []


class Salary(BaseModel):
    model_config = ConfigDict(extra="allow")
    min: float | None = None
    max: float | None = None
    currency: str | None = None
    interval: str | None = Field(None, description="e.g. per-year-salary")


class ListBlock(BaseModel):
    model_config = ConfigDict(extra="allow")
    text: str = Field("", description="Heading of the list, e.g. 'Requirements:'")
    content: str = Field("", description="HTML list items")


class Record(Base):
    """One posting from `GET /v0/postings/{company}?mode=json`."""

    company: str = Field(description="Company slug it was read from (added by the engine, not Lever)")
    id: str = Field(description="Posting UUID")
    text: str = Field(description="Job title")
    hostedUrl: str = Field(description="Public posting page")
    applyUrl: str | None = Field(None, description="Direct application page")
    categories: Categories = Field(default_factory=Categories, description="Commitment, department, team, location")
    country: str | None = Field(None, description="ISO country code of the location")
    workplaceType: str | None = Field(None, description="onsite, hybrid or remote")
    createdAt: int | None = Field(None, description="Publication time, epoch milliseconds")
    description: str = Field("", description="Introduction, HTML")
    descriptionPlain: str = Field("", description="Introduction, plain text")
    descriptionBody: str = Field("", description="Full description body, HTML")
    descriptionBodyPlain: str = Field("", description="Full description body, plain text")
    opening: str = Field("", description="Opening paragraph, HTML")
    openingPlain: str = Field("", description="Opening paragraph, plain text")
    additional: str = Field("", description="Closing text, HTML")
    additionalPlain: str = Field("", description="Closing text, plain text")
    lists: list[ListBlock] = Field([], description="Requirement and benefit lists")
    salaryRange: Salary | None = Field(None, description="Pay range when published")
