from __future__ import annotations

from pydantic import Field

from scout.core.sdk import Record as Base


class Record(Base):
    """One opportunity found on a listing page by CSS selectors."""

    page: str = Field(description="Listing page it was found on")
    title: str = Field(description="Text of the title element")
    link: str = Field(description="Absolute address of the item")
    description: str = Field("", description="Text of the description element, if a selector was given")
    deadline: str | None = Field(None, description="Text of the deadline element, if a selector was given")
