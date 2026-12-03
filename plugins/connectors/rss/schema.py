from __future__ import annotations

from pydantic import Field

from scout.core.sdk import Record as Base


class Record(Base):
    """One entry of an RSS or Atom feed."""

    feed: str = Field(description="Feed address it was read from (added by the engine)")
    feed_title: str | None = Field(None, description="Title of the feed")
    id: str | None = Field(None, description="Entry guid / id")
    link: str | None = Field(None, description="Entry link")
    title: str = Field(description="Entry title")
    summary: str = Field("", description="Entry summary or full content (HTML)")
    published: str | None = Field(None, description="Publication time as the feed gives it")
    author: str | None = Field(None, description="Entry author")
    tags: list[str] = Field([], description="Entry categories")
