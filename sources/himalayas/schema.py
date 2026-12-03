from __future__ import annotations

from pydantic import Field

from scout.core.sdk import Record as Base


class Record(Base):
    """One job from `GET /jobs/api/search?q=...`."""

    guid: str = Field(description="Canonical job page address, also the job's identity")
    title: str = Field(description="Job title")
    excerpt: str | None = Field(None, description="One-sentence summary")
    description: str = Field("", description="Full description, HTML")
    companyName: str | None = Field(None, description="Hiring company")
    companySlug: str | None = Field(None, description="Himalayas company id")
    companyLogo: str | None = Field(None, description="Logo image address")
    employmentType: str | None = Field(None, description="Full Time, Part Time, Contract, Intern, Temporary ...")
    seniority: list[str] = Field([], description="Levels, e.g. Entry-level, Mid-level, Senior")
    categories: list[str] = Field([], description="Himalayas job categories")
    parentCategories: list[str] = Field([], description="Broader categories")
    locationRestrictions: list[str] = Field([], description="Countries applicants must live in; empty = anywhere")
    timezoneRestrictions: list[float] = Field([], description="UTC offsets applicants may work in")
    minSalary: float | None = Field(None, description="Lower end of the pay range")
    maxSalary: float | None = Field(None, description="Upper end of the pay range")
    currency: str | None = Field(None, description="Currency code of the pay range")
    salaryPeriod: str | None = Field(None, description="annual, monthly, hourly ...")
    pubDate: int | None = Field(None, description="Publication time, epoch seconds")
    expiryDate: int | None = Field(None, description="When the posting expires, epoch seconds")
    applicationLink: str | None = Field(None, description="Apply link (carries a tracking parameter)")
