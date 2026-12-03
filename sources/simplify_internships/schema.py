from __future__ import annotations

from pydantic import Field

from scout.core.sdk import Record as Base


class Record(Base):
    """One listing from `.github/scripts/listings.json`."""

    id: str = Field(description="Listing UUID")
    title: str = Field(description="Role title")
    company_name: str = Field(description="Hiring company")
    company_url: str | None = Field(None, description="Company page on Simplify")
    url: str = Field(description="Application page")
    category: str | None = Field(None, description="Quant, Software, AI/ML/Data, Hardware, Product ...")
    locations: list[str] = Field([], description="Where the role is based, one entry per office")
    terms: list[str] = Field([], description="Intake terms, e.g. Summer 2027")
    degrees: list[str] = Field([], description="Degrees accepted: Bachelor's, Master's, PhD")
    sponsorship: str | None = Field(None, description="Offers Sponsorship, Does Not Offer Sponsorship, U.S. Citizenship is Required or Other")
    active: bool = Field(True, description="False once the listing is closed")
    is_visible: bool = Field(True, description="False for hidden listings")
    source: str | None = Field(None, description="Where Simplify found it")
    date_posted: int | None = Field(None, description="Posting time, epoch seconds")
    date_updated: int | None = Field(None, description="Last update, epoch seconds")
