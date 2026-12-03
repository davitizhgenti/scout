from __future__ import annotations

from pydantic import Field

from scout.core.sdk import Record as Base


class Record(Base):
    """One programme from the Eurodesk RSS feed."""

    guid: str = Field(description="Programme address on programmes.eurodesk.eu (its identity)")
    title: str = Field(description="Programme name")
    description: str = Field("", description="One-line summary")
    author: str | None = Field(None, description="Feed author label (always EPD)")
    pubDate: str | None = Field(None, description="Time the feed entry was generated (RFC 822), not the programme date")
    link: str | None = Field(None, description="Always the feed address itself, so unusable as a programme link")
