from __future__ import annotations

from pydantic import Field

from scout.core.sdk import Record as Base


class Record(Base):
    """One contest from `GET /api/v4/contest/`."""

    id: int = Field(description="CLIST contest id")
    event: str = Field(description="Contest name")
    href: str = Field(description="Contest page on the hosting site")
    resource: str = Field(description="Hosting site, e.g. atcoder.jp")
    resource_id: int | None = Field(None, description="CLIST id of the hosting site")
    host: str | None = Field(None, description="Hostname of the hosting site")
    start: str = Field(description="Start time, ISO 8601 (UTC)")
    end: str | None = Field(None, description="End time, ISO 8601 (UTC)")
    duration: int | None = Field(None, description="Length in seconds")
    n_problems: int | None = Field(None, description="Number of problems, when known")
    n_statistics: int | None = Field(None, description="Number of participants with results")
    parsed_at: str | None = Field(None, description="When CLIST last refreshed the contest")
