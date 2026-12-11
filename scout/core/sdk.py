"""Everything a plugin may use from the core, in one place.

    from scout.core.sdk import Item, Record, Source, source

Plugins (sources, connectors, stages, formats) import only this module, so they stay independent of each other and of
how the core is arranged inside. A source reaches its connector's Readers through `self.connector`, never by import.
"""

from scout.core.domains import DomainTree, covers
from scout.core.item import (KINDS, Item, canonical_url, make_id, parse_date, parse_datetime, record_key, to_iso,
                           utcnow)
from scout.core.plugin import (Candidate, CheckResult, Context, DigestSpec, FeedContext, Format, GoalSpec, Notice, Notifier,
                               Plan, PlanRequest, PlaybookSpec, Planner, Reader, Record, Source, Stage, StepSpec)
from scout.core.registry import format, notifier, planner, source, stage  # noqa: A004 - mirrors the plugin kind
from scout.core.text import from_timestamp, html_to_text, parse_loose_date, tokenize
from scout.core.vocab import APPLIED, DERIVED_TAGS, VERDICTS

__all__ = [
    "APPLIED", "KINDS", "CheckResult", "Context", "DERIVED_TAGS", "DigestSpec", "DomainTree", "FeedContext", "Format",
    "Candidate", "GoalSpec", "Item", "Notice", "Notifier", "Plan", "PlanRequest", "PlaybookSpec", "Planner", "Reader",
    "Record", "StepSpec",
    "Source", "Stage", "VERDICTS", "canonical_url", "covers", "format", "from_timestamp", "html_to_text", "make_id", "notifier", "planner",
    "parse_date", "parse_datetime", "parse_loose_date", "record_key", "source", "stage", "to_iso", "tokenize", "utcnow",
]
