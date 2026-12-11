"""Try a feed definition on the corpus before saving it: what would it keep, what would it reject, and why.

It runs the real `match` and `eligibility` stages in memory over the newest corpus items and writes nothing. It does not
rank (a score needs the feed's labels and model) and it cannot use embedding similarity (the draft has no vectors yet),
so a feed can match a little more once the worker has encoded its description."""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

from scout.core.feeds import NAME
from scout.core.item import Item
from scout.core.pipeline import Config, ConfigError, feed_stages, instantiate, load_feeds
from scout.core.plugin import Context
from scout.core.store import FeedQuery, Store

log = logging.getLogger("scout.preview")
GATES = ("topic", "keyword", "organisation", "similar", "shares words")


class DraftError(Exception):
    """The draft is not a valid feed or profile; the message says what is wrong, in the words `scout check` uses."""


def validate(config: Config, store: Store, kind: str, name: str, body: dict[str, Any], extra: tuple = ()):
    """Check a feed or profile as it would be saved, together with everything else that exists. Returns the FeedSet with
    the draft in it, or raises DraftError."""
    label = "profile" if kind == "profile" else "feed"
    if not NAME.match(name):
        raise DraftError(f"{label} {name}: the name must be lowercase letters, digits, - and _, starting with a letter")
    try:                                               # every feed must still load: those using a profile included
        feeds = load_feeds(config, drafts=[(kind, name, body), *extra])
    except ConfigError as exc:
        raise DraftError(_for(label, name, str(exc))) from None
    if kind == "profile":                              # its parameters must be ones the stages accept, even if no feed uses it yet
        for stage, overrides in {"eligibility": body.get("eligibility") or {}, **(body.get("stages") or {})}.items():
            for spec in (s for s in config.stages if s.use == stage):
                try:
                    instantiate(replace(spec, params={**spec.params, **overrides}))
                except ConfigError as exc:
                    raise DraftError(f"profile {name}: {exc}") from None
    users = [f for f in feeds if f.profile_name == name] if kind == "profile" else [feeds.get(name)]
    for feed in users:
        try:
            feed_stages(config, feed)                  # a bad eligibility, ranking or matching override fails here
        except ConfigError as exc:
            raise DraftError(f"{label} {name}: {exc}") from None
    return feeds


def preview(config: Config, store: Store, name: str, feed_body: dict[str, Any], profile_body: dict[str, Any] | None = None,
            *, scan: int = 3000, sample: int = 8) -> dict[str, Any]:
    """What this draft would do to the newest `scan` corpus items."""
    extra = ()
    if profile_body is not None:                       # the draft brings its own profile: check both together
        profile_name = feed_body.get("profile") or "draft-profile"
        feed_body = {**feed_body, "profile": profile_name}
        extra = (("profile", profile_name, profile_body),)
    feeds = validate(config, store, "feed", name, feed_body, extra)
    feed = feeds.get(name)
    stages, _ = feed_stages(config, feed, only=("match", "eligibility"))
    items = store.corpus(FeedQuery(everything=True, sort="newest", limit=scan))
    total = store.count_corpus(FeedQuery(everything=True))
    ctx = Context(http=None, store=store, device="cpu", log=log, base=config.base, data_dir=config.data_dir,
                  profile=feed.description, feed=feed.context())
    originals = {i.id: i for i in items}
    kept = items
    for spec, stage in stages:
        kept = stage.run(kept, ctx)
    kept_ids = {i.id for i in kept}
    dropped = [i for i in items if i.id not in kept_ids]
    gates = Counter(_gate(ctx.notes.get(i.id, {}).get("match", "")) for i in kept)
    verdicts = Counter(i.eligibility.get("verdict") or "none" for i in kept)
    reasons = Counter(ctx.drops.get(i.id, "removed").split(":")[0] + ": " + _category(ctx.drops.get(i.id, "")) for i in dropped)
    return {
        "feed": name, "corpus": total, "scanned": len(items), "kept": len(kept), "dropped": len(dropped),
        "gates": dict(gates), "verdicts": dict(verdicts), "dropped_by": dict(reasons.most_common()),
        "kept_sample": [_row(i, ctx.notes.get(i.id, {}).get("match"), i.eligibility.get("verdict")) for i in _spread(kept, sample)],
        "dropped_sample": [_row(originals[i.id], ctx.drops.get(i.id), None) for i in _near_misses(dropped, ctx, sample)],
        "note": "Scores need the feed's labels and the worker's models, so they are not shown here. Similarity to the "
                "description counts only once the worker has encoded it.",
    }


def _for(label: str, name: str, problems: str) -> str:
    """The load problems, the draft's own first and named the way `scout check` names it."""
    lines = problems.splitlines()
    own = [line.split(": ", 1)[-1] for line in lines if line.startswith(f"{label} {name}:")]
    others = [line for line in lines if not line.startswith(f"{label} {name}:")]
    return "; ".join([f"{label} {name}: {'; '.join(own)}"] if own else []
                     + [f"{line.split(':', 1)[0]} would break:{line.split(':', 1)[1]}" for line in others])


def _gate(match: str) -> str:
    return next((g for g in GATES if match.startswith(g)), "other" if match else "none")


def _category(reason: str) -> str:
    body = reason.split(": ", 1)[-1]
    for needle, label in (("kind ", "kind not accepted"), ("source ", "source not read"), ("no interest", "no interest matched")):
        if body.startswith(needle):
            return label
    return body.split(" (")[0] or "removed"


def _row(item: Item, why: str | None, verdict: str | None) -> dict[str, Any]:
    return {"id": item.id, "title": item.title, "org": item.org, "kind": item.kind, "topics": item.topics,
            "verdict": verdict, "why": why}


def _spread(items: list[Item], n: int) -> list[Item]:
    """An even spread through the list, so the sample is not just the newest few."""
    if len(items) <= n:
        return items
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


def _near_misses(dropped: list[Item], ctx: Context, n: int) -> list[Item]:
    """The rejections worth reading: those that failed on interest (the feed can be adjusted) before those that failed on
    kind, source or eligibility."""
    order = {"no interest": 0, "eligibility": 1}
    ranked = sorted(dropped, key=lambda i: next((v for k, v in order.items() if k in ctx.drops.get(i.id, "")), 2))
    return _spread(ranked[: max(n * 4, n)], n) if len(ranked) > n else ranked
