from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from scout.core.sdk import Record as Base


class PostalAddress(BaseModel):
    model_config = ConfigDict(extra="allow")
    addressCountry: str | None = None
    addressRegion: str | None = None
    addressLocality: str | None = None
    postalCode: str | None = None


class Address(BaseModel):
    model_config = ConfigDict(extra="allow")
    postalAddress: PostalAddress | None = None


class SecondaryLocation(BaseModel):
    model_config = ConfigDict(extra="allow")
    location: str | None = None
    address: Address | None = None


class Record(Base):
    """One posting from `GET /posting-api/job-board/{board}`."""

    board: str = Field(description="Board slug it was read from (added by the engine, not Ashby)")
    id: str = Field(description="Posting UUID")
    title: str = Field(description="Job title")
    department: str | None = Field(None, description="Department name")
    team: str | None = Field(None, description="Team name")
    employmentType: str | None = Field(None, description="FullTime, PartTime, Intern, Contract or Temporary")
    location: str | None = Field(None, description="Primary location, free text")
    secondaryLocations: list[SecondaryLocation] = Field([], description="Other locations the job is open in")
    address: Address | None = Field(None, description="Structured postal address of the primary location")
    publishedAt: str | None = Field(None, description="Publication time, ISO 8601")
    isListed: bool = Field(True, description="False for postings hidden from the public board")
    isRemote: bool | None = Field(None, description="True when the job can be done remotely")
    workplaceType: str | None = Field(None, description="OnSite, Hybrid or Remote")
    jobUrl: str = Field(description="Public posting page")
    applyUrl: str | None = Field(None, description="Direct application page")
    descriptionHtml: str = Field("", description="Full description, HTML")
    descriptionPlain: str = Field("", description="Full description, plain text")
