"""The one line under each suggestion that says why it is there, in plain words."""

from __future__ import annotations

from datetime import date

from scout.core.item import Item

VERDICT_WORDS = {"eligible": "you can apply", "check_eligibility": "check you are eligible", "needs_visa": "needs a visa or permit"}


def why_line(item: Item, goal_titles: dict[str, str], today: date | None = None) -> str:
    parts: list[str] = []
    if item.slot == "stretch":
        parts.append("Stretch: outside your goals")
    elif item.slot == "explore":
        parts.append("Exploring: tell Scout whether this fits")
    served = [goal_titles.get(g, g) for g in item.serves]
    if served:
        parts.append("For " + " and ".join(served))
    verdict = item.eligibility.get("verdict")
    if verdict in VERDICT_WORDS:
        parts.append(VERDICT_WORDS[verdict])
    if item.deadline:
        days = (item.deadline - (today or date.today())).days
        parts.append("closes today" if days == 0 else f"{days} days left" if 0 < days <= 60
                     else f"closes {item.deadline:%-d %b %Y}" if days > 60 else "closed")
    terms = (item.why or {}).get("terms") or []
    if terms:
        parts.append("mentions " + ", ".join(f"'{t}'" for t in terms[:2]))
    return " · ".join(parts)
