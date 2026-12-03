from datetime import datetime, timezone

import pytest

from scout.testing import make_item
from scout_plugins.formats.ics.plugin import Ics, escape, fold


@pytest.fixture
def items():
    seen = datetime(2026, 10, 24, 6, 0, tzinfo=timezone.utc)
    return [
        make_item("Quant Intern, Amsterdam; 2027", org="Optiver", days=10, score=0.8, kind="internship",
                  location="Amsterdam", description="Line one\nLine two", first_seen=seen, last_seen=seen),
        make_item("No deadline role", score=0.5, first_seen=seen),
        make_item("CERN Summer Student Programme", url="", source="recurring", days=60, tags=["to_confirm"]),
    ]


class TestIcs:
    def test_one_all_day_event_per_deadline(self, items):
        text = Ics(Ics.Params()).render(items)
        assert text.startswith("BEGIN:VCALENDAR\r\n") and text.endswith("END:VCALENDAR\r\n")
        assert text.count("BEGIN:VEVENT") == 2
        d = items[0].deadline
        assert f"DTSTART;VALUE=DATE:{d:%Y%m%d}" in text
        assert f"UID:{items[0].id}@opportunity-engine" in text
        assert "SUMMARY:Deadline: Quant Intern\\, Amsterdam\\; 2027 (Optiver)" in text
        assert "[to confirm] CERN" in text

    def test_lines_are_folded(self, items):
        items[0].description = "x" * 400
        for line in Ics(Ics.Params()).render(items).split("\r\n"):
            assert len(line.encode()) <= 75

    def test_escape_and_fold(self):
        assert escape("a,b;c\\d\ne") == "a\\,b\\;c\\\\d\\ne"
        folded = fold("é" * 60)
        assert all(len(part.encode()) <= 75 for part in folded.split("\r\n"))
        assert folded.replace("\r\n ", "") == "é" * 60
