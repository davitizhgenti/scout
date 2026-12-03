"""Everything a plugin may use from the core, in one place.

    from opp.core.sdk import Item, Record, Source, source

Plugins (sources, connectors, stages, formats) import only this module, so they stay independent of each other and of
how the core is arranged inside. A source reaches its connector's Readers through `self.connector`, never by import.
"""

from opp.core.domains import DomainTree, covers
from opp.core.item import (KINDS, Item, canonical_url, make_id, parse_date, parse_datetime, record_key, to_iso,
                           utcnow)
from opp.core.plugin import CheckResult, Context, FeedContext, Format, Reader, Record, Source, Stage
from opp.core.registry import format, source, stage  # noqa: A004 - mirrors the plugin kind
from opp.core.text import from_timestamp, html_to_text, parse_loose_date, tokenize
from opp.core.vocab import DERIVED_TAGS, VERDICTS

__all__ = [
    "KINDS", "CheckResult", "Context", "DERIVED_TAGS", "DomainTree", "FeedContext", "Format", "Item", "Reader", "Record",
    "Source", "Stage", "VERDICTS", "canonical_url", "covers", "format", "from_timestamp", "html_to_text", "make_id",
    "parse_date", "parse_datetime", "parse_loose_date", "record_key", "source", "stage", "to_iso", "tokenize", "utcnow",
]
