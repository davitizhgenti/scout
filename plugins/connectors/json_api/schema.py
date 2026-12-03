from __future__ import annotations

from pydantic import Field

from scout.core.sdk import Record as Base


class Record(Base):
    """A generic API has no fixed schema: the record is the JSON object exactly as the API sent it."""

    data: dict = Field(description="The raw JSON object; `map` in pipeline.yaml says which of its fields become Item fields")
