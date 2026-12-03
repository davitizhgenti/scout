from __future__ import annotations

from pydantic import Field

from scout.core.sdk import Record as Base


class Record(Base):
    """One project row of a saved-search feed."""

    feed: str = Field(description="Feed address it was read from (added by the engine)")
    label: str = Field(description="Name of the saved search (last keyword of the feed page)")
    title: str = Field(description="Project title")
    url: str = Field(description="Project page, sirop.org/app/<uuid>")
    abstract: str = Field("", description="Short description")
