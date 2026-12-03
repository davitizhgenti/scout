from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from scout.core.sdk import Record as Base


class Named(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: int | None = None
    name: str | None = None


class Location(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str | None = Field(None, description="Free-text location, e.g. 'New York, New York, United States'")


class Office(Named):
    location: str | None = None
    parent_id: int | None = None


class Department(Named):
    parent_id: int | None = None


class Metadata(BaseModel):
    """A custom field the company defined (Employment Type, Duration, Min salary, Max salary ...)."""

    model_config = ConfigDict(extra="allow")
    id: int | None = None
    name: str
    value: Any = Field(None, description="Text, a list, true/false or an object, depending on value_type")
    value_type: str | None = Field(None, description="short_text, single_select, multi_select, date, yes_no ...")


class Record(Base):
    """One job posting, as returned by `GET /v1/boards/{board}/jobs?content=true`."""

    board: str = Field(description="Board slug it was read from (added by the engine, not Greenhouse)")
    id: int = Field(description="Greenhouse job id")
    internal_job_id: int | None = Field(None, description="Id of the job inside the company's account")
    requisition_id: str | None = Field(None, description="Company requisition number")
    title: str = Field(description="Job title")
    absolute_url: str = Field(description="Public posting and application page")
    company_name: str | None = Field(None, description="Company display name")
    location: Location | None = Field(None, description="Main location of the job")
    content: str = Field("", description="Full description, HTML-escaped")
    updated_at: str | None = Field(None, description="Last edit, ISO 8601 with offset")
    first_published: str | None = Field(None, description="First publication, ISO 8601 with offset")
    application_deadline: str | None = Field(None, description="Closing date when the company sets one")
    employment: str | None = Field(None, description="Whether work history is required, optional or not asked (some boards only)")
    language: str | None = Field(None, description="Posting language code")
    education: str | None = Field(None, description="Whether education is required, optional or not asked")
    departments: list[Department] = Field([], description="Departments, with parent ids")
    offices: list[Office] = Field([], description="Offices the job is open in")
    metadata: list[Metadata] = Field([], description="Company-defined fields: employment type, duration, salary range ...")
    data_compliance: list[dict] = Field([], description="GDPR and retention settings of the application form")
    ai_disclaimer: str | None = Field(None, description="AI-use notice shown on the application form, when set")
    include_ai_disclaimer: bool | None = Field(None, description="Whether that notice is shown")
    ai_opt_out_request_url: str | None = Field(None, description="Where applicants can opt out of AI processing")
