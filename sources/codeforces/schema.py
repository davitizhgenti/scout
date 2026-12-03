from __future__ import annotations

from pydantic import Field

from scout.core.sdk import Record as Base


class Record(Base):
    """One contest from `contest.list`."""

    id: int = Field(description="Contest id; the page is codeforces.com/contests/{id}")
    name: str = Field(description="Contest name")
    type: str = Field(description="Scoring system: CF, IOI or ICPC")
    phase: str = Field(description="BEFORE, CODING, PENDING_SYSTEM_TEST, SYSTEM_TEST or FINISHED")
    frozen: bool = Field(False, description="Whether the standings are frozen")
    durationSeconds: int = Field(description="Contest length")
    startTimeSeconds: int | None = Field(None, description="Start, epoch seconds (UTC)")
    relativeTimeSeconds: int | None = Field(None, description="Seconds since the start; negative before it")
    freezeDurationSeconds: int | None = Field(None, description="How long before the end the standings freeze")
    preparedBy: str | None = Field(None, description="Handle of the problem setter, when published")
    websiteUrl: str | None = Field(None, description="Contest website, for external contests")
    description: str | None = Field(None, description="Description, when published")
    difficulty: int | None = Field(None, description="1 (easiest) to 5")
    kind: str | None = Field(None, description="e.g. Official ICPC Contest, Training Camp")
    icpcRegion: str | None = Field(None, description="ICPC region, for ICPC contests")
    country: str | None = Field(None, description="Host country, for on-site contests")
    city: str | None = Field(None, description="Host city, for on-site contests")
    season: str | None = Field(None, description="Season, e.g. 2026-2027")
