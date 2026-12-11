"""The API: the only way data leaves the engine. Every response is typed in scout.core.schemas, so /docs and
/openapi.json describe each field.

A feed request is scoped before it reaches a handler: `/feeds/{feed}/...` is that feed, readable with its own token or the
operator's. Handlers get a `View`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import Body, Depends, FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from scout.core import digest as digestlib
from scout.core import plans
from scout.core import registry
from scout.core.catalog import Catalog
from scout.core.domains import DomainTree
from scout.core.feeds import NAME, FeedError, FeedRegistry, FeedSet, Personal, Principal, Tokens
from scout.core.feeds import explain as explain_item
from scout.core.item import Item, record_key, to_iso, utcnow
from scout.core.pipeline import Config, PluginSpec, feed_registry, instantiate, load_formats
from scout.core.plugin import Format
from scout.core.preview import DraftError, preview, validate
from scout.core.schemas import (Alive, CorpusItemDetail, CorpusResponse, DigestResponse, DomainsResponse, Explanation,
                              FollowIn, PathsResponse,
                              FeedDefinitionView, FeedDetail, FeedsResponse, HealthResponse, IngestResult,
                              ItemDetail, ItemsResponse, LabelResult, OpportunitiesResponse, OpportunityLabelResult,
                              PluginsResponse, PreviewResult, ProfileView, ProfilesResponse, RecordsResponse,
                              SchemaResponse, SourceDetail, SourcesResponse)
from scout.core.store import DROPPED, Combined, FeedQuery, Store
from scout.core.vocab import STATUS_ORDER, VERDICT_ORDER, Label, Status

COOKIE = "scout_token"          # set by the page's /login; read-only requests may use it, like ?token=
STALE_AFTER = timedelta(hours=6)


NOT_FOUND = {404: {"description": "Not found", "content": {"application/json": {"example": {"detail": "no item 'x'"}}}}}
DENIED = {401: {"description": "No valid token"}, 403: {"description": "The token belongs to another feed"}}
CALENDAR = {"text/calendar": {"schema": {"type": "string"}}, "application/atom+xml": {"schema": {"type": "string"}}}
ADMIN = Principal("admin")


class LabelIn(BaseModel):
    label: Label = Field(
        description="up/down: good or bad suggestion (teaches the ranker). saved, applied, dismissed: set the item's status; dismissed hides it. new: put it back as if untouched (undo)")


def item_summary(item: Item, sources: list[str]) -> dict[str, Any]:
    return {
        "id": item.id, "title": item.title, "org": item.org, "kind": item.kind, "url": item.url,
        "deadline": to_iso(item.deadline), "starts": to_iso(item.starts),
        "location": item.location, "country": item.country, "remote": item.remote,
        "level": item.level, "tags": item.tags, "topics": item.topics, "score": item.score,
        "eligibility": {"verdict": item.eligibility.get("verdict"),
                        "reasons": item.eligibility.get("reasons", [])},
        "why": {k: v for k, v in item.why.items() if k != "features"},
        "explore": item.explore, "serves": item.serves, "position": item.position, "slot": item.slot,
        "sources": sources or [item.source],
        "status": item.status, "first_seen": to_iso(item.first_seen),
    }


def corpus_summary(item: Item, sources: list[str]) -> dict[str, Any]:
    keep = ("id", "title", "org", "kind", "url", "deadline", "starts", "location", "country", "remote", "level",
            "tags", "topics", "first_seen")
    return {**{k: v for k, v in item_summary(item, sources).items() if k in keep}, "sources": sources or [item.source]}


def opportunity_entry(c: Combined, sources: list[str]) -> dict[str, Any]:
    """One item for the combined page: the best score, the most favourable verdict (with that feed's reasons), the
    status that matters most, and every feed that keeps it."""
    verdicts = [m for m in c.feeds if m.verdict]
    best = min(verdicts, key=lambda m: VERDICT_ORDER.index(m.verdict) if m.verdict in VERDICT_ORDER else 9, default=None)
    item = c.item
    item.score = c.score
    item.status = min((m.status for m in c.feeds), key=STATUS_ORDER.index, default="new")
    if best:
        item.eligibility = {**item.eligibility, "verdict": best.verdict, "reasons": best.reasons}
    return {**item_summary(item, sources), "source": item.source,
            "feeds": [{"feed": m.feed, "verdict": m.verdict, "reasons": m.reasons, "score": m.score, "status": m.status,
                       "match": m.match} for m in c.feeds]}


@dataclass
class View:
    """One feed's list of items as its reader sees it."""

    store: Store
    catalog: Catalog
    feed: str

    def list(self, q: FeedQuery) -> list[Item]:
        return self.store.feed_view(self.feed, q)

    def count(self, q: FeedQuery) -> int:
        return self.store.count_feed_view(self.feed, q)

    def get(self, item_id: str) -> Item:
        item = self.store.get_feed_item(self.feed, item_id)
        if item is None:
            raise HTTPException(404, f"no item {item_id!r} in this feed; "
                                     f"GET /feeds/{self.feed}/explain/{item_id} says whether the feed dropped it")
        return item


class Access:
    """Who may call what. Enforced only when `auth: tokens` and feeds exist; otherwise the API is open (one local user)."""

    def __init__(self, config: Config, store: Store, registry: FeedRegistry):
        self.config, self.store, self.registry = config, store, registry
        self.tokens = Tokens(store)
        self._bearer = HTTPBearer(auto_error=False, description="A feed token (sees its own feed) or the operator token. "
                                  "On GET, `?token=` also works, for calendars and feed readers that cannot set headers.")

    @property
    def feeds(self) -> FeedSet:
        """The feeds as they are now: files and the ones made in the page, reloaded when either changes."""
        return self.registry.current()

    @property
    def enforced(self) -> bool:
        return self.config.auth == "tokens" and len(self.feeds) > 0

    # dependencies, built so the OpenAPI document shows the lock

    def make(self):
        bearer = self._bearer

        def principal(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Principal:
            if not self.enforced:
                return ADMIN
            token = creds.credentials if creds else (
                (request.query_params.get("token") or request.cookies.get(COOKIE)) if request.method == "GET" else None)
            found = self.tokens.resolve(token)
            if found is None:
                raise HTTPException(401, "a valid token is required: send `Authorization: Bearer <token>` "
                                         "(on GET, `?token=` also works)", headers={"WWW-Authenticate": "Bearer"})
            return found

        def admin(p: Principal = Depends(principal)) -> Principal:
            if p.kind != "admin":
                raise HTTPException(403, "this needs the operator token")
            return p

        return principal, admin


def _feed_routes(app: FastAPI, access: Access, store: Store, catalog: Catalog, formats: dict[str, Format], config: Config) -> tuple:
    principal, admin = access.make()

    def scope(request: Request, who: Principal = Depends(principal)) -> View:
        name = request.path_params["feed"]
        if not who.can_read(name):                               # before the existence check: tokens learn nothing about other feeds
            raise HTTPException(403, "this token belongs to another feed")
        if access.feeds.get(name) is None:
            raise HTTPException(404, f"no feed {name!r} (defined: {', '.join(f.name for f in access.feeds) or 'none'})")
        return View(store, catalog, name)

    # -- feeds ---------------------------------------------------------------------------------

    def info(name: str) -> dict[str, Any]:
        resolved, record = access.feeds.get(name), store.get_feed(name)
        counts = store.feed_item_counts(name)
        dropped = counts.pop(DROPPED, 0)
        d = resolved.definition
        return {"origin": resolved.origin, "editable": editable(), "name": name, "title": resolved.title, "description": d.description or resolved.description[:200],
                "profile": resolved.profile_name, "topics": d.interests.topics, "kinds": d.kinds,
                "sources": sorted(resolved.allowed_sources) if resolved.allowed_sources is not None else None,
                "items": sum(counts.values()), "dropped": dropped, "verdicts": counts,
                "last_processed": to_iso(record.updated) if record and record.cursor else None,
                "scorer": store.get_meta(f"rank.report:{name}", {"live": "rules"})}

    @app.get("/feeds", tags=["feeds"], response_model=FeedsResponse, responses=DENIED)
    def feeds(who: Principal = Depends(principal)) -> dict[str, Any]:
        """The feeds you may see: all for the operator token, only its own for a feed token."""
        found = [info(f.name) for f in access.feeds if who.can_read(f.name)]
        return {"count": len(found), "feeds": found}

    @app.get("/feeds/{feed}", tags=["feeds"], response_model=FeedDetail, responses={**DENIED, **NOT_FOUND})
    def feed_detail(feed: str = Path(description="The feed's id"), view: View = Depends(scope)) -> dict[str, Any]:
        """One feed: what it wants, what it shows, how its ranker is doing and the labels it has been given."""
        labels: dict[str, int] = {}
        for lab in store.labels(feed=feed):
            labels[lab.label] = labels.get(lab.label, 0) + 1
        return {**info(feed), "definition": store.get_feed(feed).definition if store.get_feed(feed) else
                access.feeds.get(feed).stored_definition(), "labels": labels}

    # -- interests: the feeds and profiles you can change from the page --------------------------------
    # The page saves to personal/ (gitignored): a saved feed or profile replaces the shared file of the same name, and
    # deleting it brings the shared one back.

    personal = Personal(config.personal_dir) if config.personal_dir else None

    def editable() -> bool:
        return config.edit_interests and personal is not None

    def editor(who: Principal = Depends(admin)) -> Principal:
        if not editable():
            raise HTTPException(403, "editing interests is turned off (edit_interests: false in pipeline.yaml)")
        return who

    def definition_view(name: str) -> dict[str, Any]:
        feed = access.feeds.get(name)
        if feed is None:
            raise HTTPException(404, f"no feed {name!r}")
        return {"name": name, "origin": feed.origin, "editable": editable(),
                "definition": feed.definition.model_dump(mode="json", exclude_defaults=True),
                "description_text": feed.description,
                "profile": feed.profile.model_dump(mode="json") if feed.profile else None}

    def saved(kind: str, name: str, body: dict[str, Any]) -> None:
        try:
            validate(config, store, kind, name, body)
        except DraftError as exc:
            raise HTTPException(422, str(exc)) from None
        personal.write(kind, name, body)
        access.registry.reset()

    @app.get("/feeds/{feed}/definition", tags=["feeds"], response_model=FeedDefinitionView, responses={**DENIED, **NOT_FOUND})
    def feed_definition(feed: str = Path(description="The feed's id"), view: View = Depends(scope)) -> dict[str, Any]:
        """A feed as written, for editing: its interests, kinds, sources and overrides, and whether it can be changed."""
        return definition_view(feed)

    @app.put("/feeds/{feed}", tags=["feeds"], response_model=FeedDefinitionView, responses={**DENIED, 422: {"description": "The definition is invalid; the message says what is wrong"}})
    def put_feed(feed: str = Path(description="The feed's id: lowercase letters, digits, - and _"),
                 body: dict[str, Any] = Body(..., description="The feed, as in a feed file: title, profile, interests, kinds, sources ..."),
                 _: Principal = Depends(editor)) -> dict[str, Any]:
        """Create or replace a feed. It is checked exactly as `scout check` checks a file, saved as
        `personal/feeds/<feed>.yaml` (replacing a shared feed of the same name) and takes effect within about a minute."""
        saved("feed", feed, body)
        return definition_view(feed)

    @app.delete("/feeds/{feed}", tags=["feeds"], status_code=204, responses={**DENIED, **NOT_FOUND})
    def delete_feed(feed: str = Path(description="The feed's id"), _: Principal = Depends(editor)) -> Response:
        """Delete your own copy of a feed (personal/feeds). A shared feed of the same name comes back; otherwise the feed
        is gone. Its labels are kept, so making it again brings its history back."""
        if not personal.delete("feed", feed):
            raise HTTPException(404, f"no feed {feed!r} of your own (shared feeds live in config/feeds)")
        access.registry.reset()
        return Response(status_code=204)

    @app.post("/feeds/preview", tags=["feeds"], response_model=PreviewResult, responses={**DENIED, 422: {"description": "The draft is invalid"}})
    def preview_feed(body: dict[str, Any] = Body(..., description="{ name, feed: <a feed definition>, profile: <optional draft profile> }"),
                     _: Principal = Depends(admin)) -> dict[str, Any]:
        """Try a draft feed on the corpus without saving anything: how many of the newest items it would keep, by which
        interest, what verdicts a profile would give them, why the rest are rejected, and samples of both."""
        feed_body = body.get("feed")
        if not isinstance(feed_body, dict):
            raise HTTPException(422, "send {\"name\": ..., \"feed\": {...definition...}}")
        name = str(body.get("name") or "draft")
        if not NAME.match(name):
            raise HTTPException(422, "the name must be lowercase letters, digits, - and _, starting with a letter")
        try:
            return preview(config, store, name, feed_body, body.get("profile") if isinstance(body.get("profile"), dict) else None)
        except DraftError as exc:
            raise HTTPException(422, str(exc)) from None

    def profile_views() -> list[dict[str, Any]]:
        feeds = access.feeds
        return [{"name": n, "origin": feeds.profile_origins.get(n, "config"), "editable": editable(),
                 "definition": p.model_dump(mode="json"), "used_by": sorted(f.name for f in feeds if f.profile_name == n)}
                for n, p in sorted(feeds.profiles.items())]

    @app.get("/profiles", tags=["feeds"], response_model=ProfilesResponse, responses=DENIED)
    def profiles(_: Principal = Depends(admin)) -> dict[str, Any]:
        """The profiles (who a person is: citizenship, where they study, their year, where they may work) and the feeds that use each."""
        found = profile_views()
        return {"count": len(found), "profiles": found}

    @app.put("/profiles/{name}", tags=["feeds"], response_model=ProfileView, responses={**DENIED, 422: {"description": "Invalid"}})
    def put_profile(name: str = Path(description="The profile's id"),
                    body: dict[str, Any] = Body(..., description="The profile, as in a profile file: title, description, eligibility"),
                    _: Principal = Depends(editor)) -> dict[str, Any]:
        """Create or replace a profile, saved as `personal/profiles/<name>.yaml`; every feed that uses it is checked with it
        first."""
        saved("profile", name, body)
        return next(p for p in profile_views() if p["name"] == name)

    @app.delete("/profiles/{name}", tags=["feeds"], status_code=204, responses={**DENIED, **NOT_FOUND, 409: {"description": "In use, with no shared profile to fall back on"}})
    def delete_profile(name: str = Path(description="The profile's id"), _: Principal = Depends(editor)) -> Response:
        """Delete your own copy of a profile (personal/profiles). A shared profile of the same name comes back; without
        one, a profile still used by a feed cannot be deleted."""
        if not personal.path("profile", name).exists():
            raise HTTPException(404, f"no profile {name!r} of your own (shared profiles live in config/profiles)")
        shared = (config.profiles_dir / f"{name}.yaml").exists()
        users = sorted(f.name for f in access.feeds if f.profile_name == name)
        if users and not shared:
            raise HTTPException(409, f"profile {name!r} is used by {', '.join(users)}")
        personal.delete("profile", name)
        access.registry.reset()
        return Response(status_code=204)

    # -- a feed's items ------------------------------------------------------------------------------

    @app.get("/feeds/{feed}/items", tags=["feeds"], response_model=ItemsResponse,
             responses={**DENIED, **NOT_FOUND, 200: {"description": "JSON by default; with `format=ics` or `format=atom` a calendar or Atom document", "content": CALENDAR},
                        400: {"description": "Unknown format"}})
    def items(
        view: View = Depends(scope),
        kind: list[str] = Query(default=[], description="Only these kinds; repeat the parameter for several"),
        topic: list[str] = Query(default=[], description="Only items about these topics or anything below them (finance covers finance.quant)"),
        tag: list[str] = Query(default=[], description="Only items with any of these tags (eligible, needs_visa, check_eligibility, for_you, no_sponsorship, outside_region, or a source tag)"),
        not_tag: list[str] = Query(default=[], description="Skip items with any of these tags"),
        source: str | None = Query(None, description="An item source (greenhouse:imc) or a whole plugin (greenhouse)"),
        status: Status | None = Query(None, description="Only items with this status. Without it, dismissed and expired items are left out"),
        everything: bool = Query(False, description="Include dismissed and expired items"),
        min_score: float | None = Query(None, description="Only items scoring at least this (0-1)"),
        due_within: int | None = Query(None, ge=0, description="Only items whose deadline is within this many days"),
        since: datetime | None = Query(None, description="Only items first seen after this time, e.g. 2026-11-06T06:00:00Z"),
        q: str | None = Query(None, description="Full-text search over title, organisation and description"),
        sort: Literal["digest", "score", "deadline", "newest"] = Query("digest", description="digest: the feed's composed order (balanced across your goals, with stretch and explore places); score: best score first; deadline: soonest first; newest: most recently first seen"),
        limit: int = Query(50, ge=1, le=500, description="Page size"),
        offset: int = Query(0, ge=0, description="Items to skip"),
        format: str = Query("json", description="json, or a configured format: ics (calendar subscription) or atom (feed reader)"),
    ) -> Any:
        """A feed's ranked opportunities, best first: what to look at. Subscribe a calendar to `?format=ics&token=...`
        and a feed reader to `?format=atom&token=...`. Expired and dismissed items are hidden unless you filter by status."""
        query = FeedQuery(kinds=kind, topics=topic, tags=tag, not_tags=not_tag, source=source, status=status, everything=everything,
                          min_score=min_score, due_within=due_within, since=since, q=q, sort=sort, limit=limit, offset=offset)
        found = view.list(query)
        if format != "json":
            renderer = formats.get(format)
            if renderer is None:
                raise HTTPException(400, f"unknown format {format!r}; available: json, {', '.join(formats)}")
            return Response(renderer.render(found), media_type=renderer.media_type)
        sources = store.sources_for(i.id for i in found)
        return {"total": view.count(query), "offset": offset, "count": len(found),
                "items": [{**item_summary(i, sources.get(i.id, [])), "source": i.source} for i in found]}

    @app.get("/feeds/{feed}/items/{item_id}", tags=["feeds"], response_model=ItemDetail, responses={**DENIED, **NOT_FOUND})
    def item_detail(item_id: str = Path(description="The item's id, from any listing"), view: View = Depends(scope)) -> dict[str, Any]:
        """Everything known about one item as this feed sees it: all its fields, the verdict and score breakdown,
        every place that reported it with that source's native record, and the labels given to it in this feed."""
        view.get(item_id)
        return catalog.item(item_id, feed=view.feed)

    @app.post("/feeds/{feed}/items/{item_id}/label", tags=["feedback"], response_model=LabelResult, responses={**DENIED, **NOT_FOUND})
    def label(body: LabelIn, item_id: str = Path(description="The item's id"), view: View = Depends(scope)) -> dict[str, Any]:
        """Give feedback to this feed. `up` and `down` teach its ranker (keyword weights shift at once; a model is trained
        after about 100 labels). `saved`, `applied` and `dismissed` also set the item's status in this feed only."""
        view.get(item_id)
        store.add_label(item_id, body.label, feed=view.feed)
        return {"id": item_id, "label": body.label, "status": view.get(item_id).status}

    @app.get("/feeds/{feed}/explain/{item_id}", tags=["feeds"], response_model=Explanation, responses={**DENIED, **NOT_FOUND})
    def explain(feed: str = Path(description="The feed's id"), item_id: str = Path(description="Any item's id, kept or not"),
                view: View = Depends(scope)) -> dict[str, Any]:
        """Why an item is, or is not, in this feed: which interest let it in, the eligibility reasons, or the gate that rejected it."""
        found = explain_item(store, feed, item_id)
        if found is None:
            raise HTTPException(404, f"no item {item_id!r}")
        return found

    # -- digests -------------------------------------------------------------------------------------------

    def digest_body(d: digestlib.Digest) -> dict[str, Any]:
        sources = store.sources_for(e.item.id for e in d.entries)
        return {"id": d.id, "scope": d.scope, "period": d.period, "created": d.created, "done": d.done,
                "remaining": d.remaining,
                "items": [{**item_summary(e.item, sources.get(e.item.id, [])), "feed": e.feed, "label": e.label}
                          for e in d.entries]}

    @app.get("/feeds/{feed}/digest", tags=["digest"], response_model=DigestResponse, responses={**DENIED, **NOT_FOUND})
    def feed_digest(view: View = Depends(scope)) -> dict[str, Any]:
        """This period's digest of one feed: a fixed set of suggestions that stays the same until the next period
        (as often as the profile's `digest.cadence` says). Answer each item with a label and the digest is done."""
        feed = access.feeds.get(view.feed)
        spec = feed.context().digest
        return digest_body(digestlib.issue(store, f"feed:{view.feed}", [view.feed], spec))

    @app.get("/profiles/{profile}/digest", tags=["digest"], response_model=DigestResponse, responses={**DENIED, **NOT_FOUND},
             dependencies=[Depends(admin)])
    def profile_digest(profile: str = Path(description="A profile name: its digest combines every feed that uses it")) -> dict[str, Any]:
        """This period's digest of one person: the top of every feed that uses the profile, interleaved, each item once."""
        feeds = access.feeds
        if profile not in feeds.profiles:
            raise HTTPException(404, f"no profile {profile!r}")
        names = [f.name for f in feeds if f.profile_name == profile]
        return digest_body(digestlib.issue(store, f"profile:{profile}", names, feeds.profiles[profile].digest.spec()))

    @app.post("/digests/{digest_id}/done", tags=["digest"], response_model=DigestResponse,
              responses={**DENIED, **NOT_FOUND}, dependencies=[Depends(admin)])
    def digest_done(digest_id: int = Path(description="The digest's id")) -> dict[str, Any]:
        """Mark a digest finished even if some items have no answer; they count as passed over."""
        if store.digest(digest_id) is None:
            raise HTTPException(404, f"no digest {digest_id}")
        store.mark_digest_done(digest_id)
        return digest_body(digestlib.load(store, digest_id))

    # -- paths: opportunities as steps towards a goal ---------------------------------------------------

    pipeline_planner = instantiate(config.planner or PluginSpec("planner", "beam", "beam", {}))

    def playbooks() -> dict[str, Any]:
        try:
            return plans.load_playbooks(config.playbooks_dir, config.personal_dir)
        except FeedError as exc:
            raise HTTPException(500, str(exc)) from None

    def path_view(plan: Any, spec: Any, items: dict[str, Item], plan_id: int | None = None) -> dict[str, Any]:
        steps = {s.id: s for s in spec.steps}
        sources = store.sources_for(items)
        pairs = plan["steps"] if isinstance(plan, dict) else plan.steps
        return {"id": plan_id, "score": plan["score"] if isinstance(plan, dict) else plan.score,
                "why": plan.get("note", "") if isinstance(plan, dict) else plan.why,
                "steps": [{"step": step, "title": steps[step].title if step in steps else step,
                           "optional": steps[step].optional if step in steps else False,
                           "item": item_summary(items[item], sources.get(item, [])) if item in items else None}
                          for step, item in pairs]}

    def paths_body(profile: str) -> dict[str, Any]:
        feeds = access.feeds
        if profile not in feeds.profiles:
            raise HTTPException(404, f"no profile {profile!r}")
        books = playbooks()
        found = plans.paths(store, feeds, profile, books, pipeline_planner)
        names = [f.name for f in feeds if f.profile_name == profile]
        wanted = {item for g in found for p in ([g.following] if g.following else []) + (g.suggestions or [])
                  for _, item in (p["steps"] if isinstance(p, dict) else p.steps) if item}
        items = {}
        for feed in names:
            for item_id in wanted - set(items):
                found_item = store.get_feed_item(feed, item_id)
                if found_item is not None:
                    items[item_id] = found_item
        out = []
        for g in found:
            spec = books[g.playbook].spec(g.playbook) if g.playbook in books else None
            out.append({"goal": g.goal.id, "title": g.goal.title, "target_date": to_iso(g.goal.target_date),
                        "playbook": g.playbook, "problem": g.problem, "replanned": g.replanned,
                        "following": path_view(g.following, spec, items, g.following["id"]) if g.following else None,
                        "suggestions": [path_view(p, spec, items) for p in g.suggestions or []]})
        return {"profile": profile, "goals": out}

    @app.get("/profiles/{profile}/paths", tags=["paths"], response_model=PathsResponse, responses={**DENIED, **NOT_FOUND},
             dependencies=[Depends(admin)])
    def profile_paths(profile: str = Path(description="A profile name")) -> dict[str, Any]:
        """For each of the profile's goals: the path you follow (replanned first if one of its items closed, was dismissed
        or rejected you; steps you acted on stay), or two or three paths to choose from. A path fills each step of the
        goal's playbook with a real opportunity whose deadline falls in the step's window, in deadline order."""
        return paths_body(profile)

    @app.post("/profiles/{profile}/paths/{goal}/follow", tags=["paths"], response_model=PathsResponse,
              responses={**DENIED, **NOT_FOUND}, dependencies=[Depends(admin)])
    def follow_path(body: FollowIn, profile: str = Path(description="A profile name"),
                    goal: str = Path(description="One of its goals' ids")) -> dict[str, Any]:
        """Follow a path for a goal (one of the suggestions, as given). The path followed before is set aside."""
        definition = access.feeds.profiles.get(profile)
        target = next((g for g in definition.goals if g.id == goal), None) if definition else None
        if target is None or not target.playbook:
            raise HTTPException(404, f"no goal {goal!r} with a playbook in profile {profile!r}")
        store.follow_plan(profile, goal, target.playbook, [tuple(s) for s in body.steps], None)
        return paths_body(profile)

    @app.post("/plans/{plan_id}/abandon", tags=["paths"], status_code=204, responses={**DENIED, **NOT_FOUND},
              dependencies=[Depends(admin)])
    def abandon_path(plan_id: int = Path(description="The followed path's id")) -> Response:
        """Stop following a path; its goal shows suggestions again."""
        if not store.set_plan_status(plan_id, "abandoned"):
            raise HTTPException(404, f"no path {plan_id}")
        return Response(status_code=204)

    # -- every feed on one page -----------------------------------------------------------------------

    @app.get("/opportunities", tags=["feeds"], response_model=OpportunitiesResponse, responses=DENIED)
    def opportunities(
        _: Principal = Depends(admin),
        feed: list[str] = Query(default=[], description="Only what these feeds keep; repeat for several"),
        kind: list[str] = Query(default=[], description="Only these kinds"),
        topic: list[str] = Query(default=[], description="Only items about these topics or anything below them"),
        verdict: list[str] = Query(default=[], description="Only items some feed judged eligible, check_eligibility or needs_visa"),
        status: Status | None = Query(None, description="Only items with this status in some feed. Without it, dismissed and expired items are left out"),
        everything: bool = Query(False, description="Include dismissed and expired items"),
        q: str | None = Query(None, description="Full-text search over title, organisation and description"),
        due_within: int | None = Query(None, ge=0, description="Only items whose deadline is within this many days"),
        since: datetime | None = Query(None, description="Only items first seen after this time"),
        sort: Literal["score", "fit", "deadline", "newest"] = Query("score", description="score: best match first; fit: what you can apply to first (eligible, then check, then needs a visa), best match within each; deadline: soonest first; newest: most recently first seen"),
        limit: int = Query(50, ge=1, le=500, description="Page size"),
        offset: int = Query(0, ge=0, description="Items to skip"),
    ) -> dict[str, Any]:
        """Everything every feed keeps, **each item once**, on one list: its best score, its most favourable verdict and the
        feeds that keep it. This is what the web page shows. Needs the operator token when tokens are enforced, because it
        spans feeds."""
        unknown = [f for f in feed if access.feeds.get(f) is None]
        if unknown:
            raise HTTPException(404, f"no feed {unknown[0]!r} (defined: {', '.join(f.name for f in access.feeds) or 'none'})")
        query = FeedQuery(feeds=feed, kinds=kind, topics=topic, verdicts=verdict, status=status, everything=everything, q=q,
                          due_within=due_within, since=since, sort=sort, limit=limit, offset=offset)
        found = store.combined_view(query)
        sources = store.sources_for(c.item.id for c in found)
        return {"total": store.count_combined(query), "offset": offset, "count": len(found),
                "items": [opportunity_entry(c, sources.get(c.item.id, [])) for c in found]}

    @app.post("/opportunities/{item_id}/label", tags=["feedback"], response_model=OpportunityLabelResult,
              responses={**DENIED, **NOT_FOUND})
    def label_everywhere(body: LabelIn, item_id: str = Path(description="The item's id"), _: Principal = Depends(admin)) -> dict[str, Any]:
        """Give feedback in **every feed that keeps the item**: for one operator reading everything on one page, "dismiss"
        means dismiss. To label in one feed only, use `POST /feeds/{feed}/items/{id}/label`."""
        keeping = store.feeds_keeping(item_id)
        if not keeping:
            raise HTTPException(404, f"no feed keeps item {item_id!r}")
        for name in keeping:
            store.add_label(item_id, body.label, feed=name)
        statuses = [store.get_feed_item(name, item_id).status for name in keeping if store.get_feed_item(name, item_id)]
        return {"id": item_id, "label": body.label, "feeds": keeping,
                "status": min(statuses or ["new"], key=STATUS_ORDER.index)}

    @app.get("/healthz", tags=["operations"], response_model=Alive)
    def healthz() -> dict[str, str]:
        """Liveness: answers 200 while the process runs. For a supervisor to restart it. Unlike `/health` it says nothing
        about whether processing is current."""
        return {"status": "ok"}

    # -- the shared corpus -------------------------------------------------------------------------

    @app.get("/corpus/items", tags=["corpus"], response_model=CorpusResponse, responses=DENIED)
    def corpus(_: Principal = Depends(principal),
               kind: list[str] = Query(default=[], description="Only these kinds"),
               topic: list[str] = Query(default=[], description="Only these topics or anything below them"),
               source: str | None = Query(None, description="An item source (greenhouse:imc) or a whole plugin (greenhouse)"),
               q: str | None = Query(None, description="Full-text search"),
               since: datetime | None = Query(None, description="Only items first seen after this time"),
               everything: bool = Query(False, description="Include expired items"),
               sort: Literal["newest", "deadline"] = Query("newest", description="newest: most recently first seen; deadline: soonest first"),
               limit: int = Query(50, ge=1, le=500, description="Page size"),
               offset: int = Query(0, ge=0, description="Items to skip")) -> dict[str, Any]:
        """Every opportunity the engine knows, whoever it suits: facts only, with no feed's verdict, score or status."""
        query = FeedQuery(kinds=kind, topics=topic, source=source, q=q, since=since, everything=everything, sort=sort,
                          limit=limit, offset=offset)
        found = store.corpus(query)
        sources = store.sources_for(i.id for i in found)
        return {"total": store.count_corpus(query), "offset": offset, "count": len(found),
                "items": [corpus_summary(i, sources.get(i.id, [])) for i in found]}

    @app.get("/corpus/items/{item_id}", tags=["corpus"], response_model=CorpusItemDetail, responses={**DENIED, **NOT_FOUND})
    def corpus_item(item_id: str = Path(description="The item's id"), _: Principal = Depends(principal)) -> dict[str, Any]:
        """One opportunity as the engine knows it, with every source's native record and no feed's opinion of it."""
        data = catalog.item(item_id, corpus=True)
        if data is None:
            raise HTTPException(404, f"no item {item_id!r}")
        return data

    @app.get("/domains", tags=["corpus"], response_model=DomainsResponse, responses=DENIED)
    def domains(_: Principal = Depends(principal)) -> dict[str, Any]:
        """The topic vocabulary: what opportunities are about. Feeds choose topics by id."""
        if not config.domains.exists():
            return {"count": 0, "topics": []}
        tree = DomainTree.load(config.domains)
        rows = [{"id": t.id, "title": t.title, "description": t.description, "keywords": list(t.keywords), "parent": t.parent,
                 "items": store.count_corpus(FeedQuery(topics=[t.id], everything=True))} for t in tree.topics.values()]
        return {"count": len(rows), "topics": rows}

    return principal, admin


TAGS = [
    {"name": "feeds", "description": "A feed is one person's or interest's view of the opportunities: its ranked items (JSON, calendar or Atom), "
                                      "the full record of one item, and why an item is in or out. Send the feed's token as `Authorization: Bearer`."},
    {"name": "digest", "description": "A finite issue of suggestions per day or week, as the profile asks: the same items all period, "
                                       "balanced across your goals with a few stretch and exploration picks. Answer each one and it is done."},
    {"name": "paths", "description": "Opportunities as steps towards a goal: each goal with a playbook and a date gets paths "
                                      "of real opportunities in deadline order; follow one and it is replanned when a step breaks."},
    {"name": "corpus", "description": "What the engine knows regardless of who it suits: every opportunity with no verdict, score or status, and the topic vocabulary."},
    {"name": "sources", "description": "What each source provides, how it is doing, and the native records it fetched."},
    {"name": "plugins", "description": "The reusable parts: connectors, stages and formats."},
    {"name": "feedback", "description": "Labels you give items (they teach the ranker) and items pushed in from outside."},
    {"name": "operations", "description": "Health, for uptime checkers."},
]


class IngestIn(BaseModel):
    """One item to add. Page watchers (changedetection.io), scripts and bookmarklets send these."""

    url: str = Field(min_length=1, description="Address of the opportunity; it identifies the item", examples=["https://www.imc.com/prosperity"])
    title: str = Field(min_length=1, description="Name of the opportunity", examples=["IMC Prosperity 4"])
    source: str = Field("ingest", description="Label for where it came from; shown as the item's source", examples=["watch:imc"])
    org: str | None = Field(None, description="Organisation offering it")
    kind: str | None = Field(None, description="job, internship, competition, scholarship, exchange, summer_school, research or event; guessed from the title when omitted")
    description: str = Field("", description="Free text; deadlines and eligibility are read from it")
    location: str | None = Field(None, description="Where it takes place; mapped to a country")
    deadline: str | None = Field(None, description="Application deadline in any common date format")
    tags: list[str] = Field(default_factory=list, description="Free-form labels")


def create_app(config: Config, store: Store) -> FastAPI:
    formats = load_formats(config)
    catalog = Catalog(config, store)
    source_names = [s.name for s in config.sources]
    access = Access(config, store, feed_registry(config))
    app = FastAPI(
        title="Scout API", version="0.2.0", openapi_tags=TAGS,
        description="Opportunities (internships, competitions, scholarships, exchanges, research programmes, jobs) found "
                    "once from shared sources, then filtered, checked against who each reader is, and ranked per feed. "
                    "Each feed has its own token. Read-only except for labelling items and pushing new ones in. "
                    "Dates are ISO 8601, times UTC.")
    principal, admin = _feed_routes(app, access, store, catalog, formats, config)

    from scout.web import pages                       # the page: Digest and Profile, server-rendered
    app.mount("/static", StaticFiles(directory=pages.STATIC), name="static")
    app.include_router(pages.router(access, store, config))

    @app.get("/sources", tags=["sources"], response_model=SourcesResponse, responses=DENIED, dependencies=[Depends(principal)])
    def sources() -> dict[str, Any]:
        """Every concrete source (a real site) and every connector usable as a source, configured or
        not: what it is, which connector it reads with, and how it is doing."""
        return {"sources": [catalog.summary(n) for n in catalog.plugin_names("source")],
                "connectors": [catalog.summary(n) for n in catalog.plugin_names("connector")], **catalog.totals()}

    @app.get("/plugins", tags=["plugins"], response_model=PluginsResponse, response_model_exclude_none=True, responses=DENIED,
             dependencies=[Depends(principal)])
    def plugins(kind: Literal[registry.PLUGIN_SUBDIRS] | None = Query(None, description="Only this group")) -> dict[str, Any]:
        """The reusable parts: connectors (how data is read), stages (processing) and formats
        (feed renderers), with their manifests, parameters, users and whether they are enabled."""
        return catalog.plugins(kind)

    @app.get("/sources/{name}", tags=["sources"], response_model=SourceDetail, responses={**DENIED, **NOT_FOUND},
             dependencies=[Depends(principal)])
    def source_detail(name: str = Path(description="A source or connector name; former names such as recurring also work")) -> dict[str, Any]:
        """One source: manifest, the JSON Schema of its native records, the fields with how often each
        is filled, its configured instances and their health, and an example record."""
        name = registry.canonical("source", name)            # former names still work
        if name not in catalog.plugin_names():
            raise HTTPException(404, f"no source {name!r} (known: {', '.join(catalog.plugin_names())})")
        return catalog.detail(name)

    @app.get("/sources/{name}/records", tags=["sources"], response_model=RecordsResponse, responses={**DENIED, **NOT_FOUND},
             dependencies=[Depends(principal)])
    def source_records(name: str = Path(description="A source or connector name"),
                       instance: str | None = Query(None, description="Only the records of one configured entry (an instance name from pipeline.yaml)"),
                       q: str | None = Query(None, description="Text to find inside the record"),
                       limit: int = Query(50, ge=1, le=500, description="Page size"),
                       offset: int = Query(0, ge=0, description="Records to skip")) -> dict[str, Any]:
        """The latest native record of each posting, exactly as the source sent it."""
        name = registry.canonical("source", name)
        if name not in catalog.plugin_names():
            raise HTTPException(404, f"no source {name!r}")
        try:
            return catalog.records(name, instance, q, limit, offset)
        except KeyError as exc:
            raise HTTPException(404, exc.args[0]) from None

    @app.get("/schema", tags=["sources"], response_model=SchemaResponse, responses=DENIED, dependencies=[Depends(principal)])
    def schema() -> dict[str, Any]:
        """The whole data model: the Item schema, every vocabulary, and every source's record schema."""
        return catalog.schema()

    @app.post("/ingest", tags=["feedback"], status_code=202, response_model=IngestResult, responses=DENIED, dependencies=[Depends(admin)])
    def ingest(body: IngestIn | list[IngestIn] = Body(...)) -> dict[str, int]:
        """Push one item, or a list, in from outside (page watchers, scripts, a bookmarklet). They are stored
        as native records of the `push` connector and join the feed at the next processing run (within 15 minutes)."""
        entries = body if isinstance(body, list) else [body]
        cls = registry.get("source", "ingest")
        push, db = cls(cls.Params()), store.source_db("ingest", cls.Record)
        new = 0
        for entry in entries:
            record = push.validate(entry.model_dump())
            item = push.to_item(record)
            new += db.add(item.source, record_key(item.url, item.title), item.url, record.model_dump(mode="json"),
                          schema_version=push.schema_version)
        return {"accepted": len(entries), "new": new}

    @app.get("/health", tags=["operations"], response_model=HealthResponse,
             responses={503: {"model": HealthResponse, "description": "The process job has not succeeded in the last 6 hours"}})
    def health() -> JSONResponse:
        """Per-source last success and counts, job status, each feed's live scorer and the device. Answers 503 when
        processing is stale, so any uptime checker can watch it."""
        now = utcnow()
        counts = store.item_counts_by_source()
        sources = {name: {**catalog.health(name, counts), "interval_s": store.get_meta(f"interval:{name}")}
                   for name in source_names}
        jobs = {}
        for job in ("process", "train", "backup"):
            runs = store.runs(job, limit=1)
            jobs[job] = {"last_run": runs[0]["finished"] if runs else None,
                         "ok": bool(runs[0]["ok"]) if runs else None,
                         "last_success": to_iso(store.last_success(job))}
        feeds = {}
        for f in access.feeds:
            runs = store.runs(f"feed:{f.name}", limit=1)
            feeds[f.name] = {"last_run": runs[0]["finished"] if runs else None,
                             "ok": bool(runs[0]["ok"]) if runs else None,
                             "last_success": to_iso(store.last_success(f"feed:{f.name}")),
                             "scorer": store.get_meta(f"rank.report:{f.name}", {"live": "rules"})}
        last_process = store.last_success("process")
        healthy = last_process is not None and now - last_process <= STALE_AFTER
        body = {
            "status": "ok" if healthy else "stale",
            "items": store.count_items(),
            "device": store.get_meta("device", "unknown"),
            "sources": sources,
            "jobs": jobs,
            "feeds": feeds,
        }
        return JSONResponse(body, status_code=200 if healthy else 503)

    return app
