"""iCalendar (RFC 5545): one all-day event per item with a deadline."""

from __future__ import annotations

from datetime import timedelta

from pydantic import BaseModel, Field

from scout.core.sdk import Format, format, Item, utcnow


def escape(text: str) -> str:
    return (text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n"))


def fold(line: str) -> str:
    """Fold content lines at 75 octets without splitting UTF-8 sequences."""
    out, current = [], b""
    for ch in line:
        encoded = ch.encode()
        if len(current) + len(encoded) > (75 if not out else 74):
            out.append(current.decode())
            current = b""
        current += encoded
    out.append(current.decode())
    return "\r\n ".join(out)


@format("ics")
class Ics(Format):
    media_type = "text/calendar; charset=utf-8"

    class Params(BaseModel):
        name: str = Field("Opportunities", description="Calendar name shown by the calendar app")
        description_chars: int = Field(500, description="Characters of the description in each event")

    def render(self, items: list[Item]) -> str:
        stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//scout//feed//EN",
                 "CALSCALE:GREGORIAN", "METHOD:PUBLISH", f"X-WR-CALNAME:{escape(self.params.name)}"]
        for item in items:
            if item.deadline is None:
                continue
            title = f"{item.title} ({item.org})" if item.org else item.title
            if "to_confirm" in item.tags:
                title = f"[to confirm] {title}"
            details = "\n".join(p for p in (
                f"{item.kind or 'opportunity'} · score {item.score:.2f}" if item.score is not None else item.kind,
                item.url, item.description[: self.params.description_chars]) if p)
            lines += [
                "BEGIN:VEVENT",
                f"UID:{item.id}@opportunity-engine",          # kept from before the rename: a new UID would duplicate events
                f"DTSTAMP:{stamp}",
                f"DTSTART;VALUE=DATE:{item.deadline:%Y%m%d}",
                f"DTEND;VALUE=DATE:{item.deadline + timedelta(days=1):%Y%m%d}",
                f"SUMMARY:{escape('Deadline: ' + title)}",
                f"DESCRIPTION:{escape(details)}",
                *([f"URL:{item.url}"] if item.url else []),
                *([f"LOCATION:{escape(item.location)}"] if item.location else []),
                "TRANSP:TRANSPARENT",
                "END:VEVENT",
            ]
        lines.append("END:VCALENDAR")
        return "\r\n".join(fold(line) for line in lines) + "\r\n"
