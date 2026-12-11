"""The page: three screens, server-rendered, for a phone or a laptop.

    /digest    this period's suggestions, one card each; answer them and the digest is done. Below it, what you are
               tracking (saved and applied) with buttons for what came of it.
    /profile   your goals and how you want suggestions, and how Scout is doing by the numbers that matter.

Pages are HTML with htmx (vendored, pinned): every button posts and gets back the piece of page it changed. Nothing is
loaded from elsewhere (Content-Security-Policy: default-src 'self'). A change posted without htmx's header is refused,
which, with no CORS, stops other sites from posting on your behalf. Profiles are saved to personal/profiles.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from scout.core import metrics, plans, stream, train
from scout.core.pipeline import PluginSpec, instantiate
from scout.core.feeds import FeedSet, Personal, ProfileDefinition
from scout.core.item import KINDS, parse_datetime, to_iso, utcnow
from scout.core.preview import DraftError, validate
from scout.core.store import Store
from scout.web.why import why_line

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
HTMX = "htmx-2.0.11.min.js"
COOKIE = "scout_token"
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")
DIGEST_LABELS = [("saved", "Save"), ("applied", "Applied"), ("up", "Good pick"), ("dismissed", "Not for me")]
OUTCOME_LABELS = [("interview", "Interview"), ("accepted", "Got it"), ("won", "Won"), ("rejected", "Rejected")]
TRACKED = ("saved", "applied", "interview")
CHECKIN = "Did Scout help you make progress this month?"

templates = Jinja2Templates(directory=str(HERE / "templates"))
templates.env.globals["today"] = date.today
templates.env.filters["safe_url"] = lambda url: url if urlsplit(url or "").scheme in ("http", "https") else ""


def router(access, store: Store, config) -> APIRouter:
    r = APIRouter(include_in_schema=False)
    personal = Personal(config.personal_dir) if config.personal_dir else None
    planner = instantiate(config.planner or PluginSpec("planner", "beam", "beam", {}))

    # -- who and for whom ---------------------------------------------------------------------------

    def allowed(request: Request) -> bool:
        """The page is the operator's: open with `auth: none`, otherwise the operator token in the cookie."""
        if not access.enforced:
            return True
        found = access.tokens.resolve(request.cookies.get(COOKIE))
        return found is not None and found.kind == "admin"

    def guard(request: Request, change: bool = False) -> None:
        if not allowed(request):
            raise HTTPException(401, "open /login?token=<operator token> first")
        if change and request.headers.get("HX-Request") != "true":
            raise HTTPException(403, "changes come from the page")

    def person(feeds: FeedSet, wanted: str | None) -> tuple[str | None, list[str]]:
        """The profile the page is for (asked for, or the first one a feed uses) and its feeds."""
        used = [f.profile_name for f in feeds if f.profile_name]
        name = wanted if wanted in feeds.profiles else (used[0] if used else next(iter(sorted(feeds.profiles)), None))
        names = [f.name for f in feeds if f.profile_name == name] if name else [f.name for f in feeds]
        return name, names

    def render(request: Request, template: str, **context: Any) -> HTMLResponse:
        feeds = access.feeds
        response = templates.TemplateResponse(request, template, {"htmx": HTMX, "profiles": sorted(feeds.profiles),
                                                                  **context})
        response.headers["Content-Security-Policy"] = CSP
        response.headers["Cache-Control"] = "no-cache"
        return response

    def goal_titles(feeds: FeedSet, profile: str | None) -> dict[str, str]:
        return {g.id: g.title or g.id for g in feeds.profiles[profile].goals} if profile else {}

    # -- the suggestions list ---------------------------------------------------------------------

    def context(feeds: FeedSet, profile: str | None) -> dict[str, Any]:
        goals = feeds.profiles[profile].goals if profile else []
        return {"titles": {g.id: g.title or g.id for g in goals}, "goals": goals, "kinds": KINDS}

    def row_context(request: Request, profile: str | None, names: list[str], filters: stream.Filters, offset: int,
                    now: datetime) -> dict[str, Any]:
        found = stream.page(store, names, filters, offset)
        stream.log_shown(store, found.rows, now)
        titles = context(access.feeds, profile)["titles"]
        return {"rows": found.rows, "closed": found.closed, "more": found.more, "floor_hid": found.floor_hid, "offset": offset,
                "next": offset + stream.PAGE, "filters": filters, "titles": titles, "first": offset == 0,
                "since": to_iso(now), "profile": profile}

    @r.get("/", include_in_schema=False)
    @r.get("/digest", include_in_schema=False)
    def home() -> RedirectResponse:
        return RedirectResponse("/suggestions", status_code=303)

    @r.get("/login")
    def login(token: str = "") -> Response:
        found = access.tokens.resolve(token)
        if found is None or found.kind != "admin":
            raise HTTPException(401, "that is not the operator token (`scout feed token --admin`)")
        response = RedirectResponse("/suggestions", status_code=303)
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=400 * 86400,
                            secure=False, path="/")
        return response

    @r.get("/suggestions", response_class=HTMLResponse)
    def suggestions_page(request: Request, profile: str | None = None) -> HTMLResponse:
        if not allowed(request):
            return render(request, "login.html")
        feeds = access.feeds
        name, names = person(feeds, profile)
        filters = stream.Filters.from_query(request.query_params)
        rows = row_context(request, name, names, filters, 0, utcnow())
        return render(request, "suggestions.html", status_filters=stream.STATUS_FILTERS, sorts=stream.SORTS,
                      views=stream.VIEWS, counts=stream.counts(store, names),
                      checkin=metrics.checkin_due(store, f"profile:{name}") if name else False,
                      question=CHECKIN, **{**context(feeds, name), **rows})

    @r.get("/suggestions/rows", response_class=HTMLResponse)
    def suggestion_rows(request: Request, offset: int = 0, profile: str | None = None) -> HTMLResponse:
        guard(request)
        name, names = person(access.feeds, profile)
        filters = stream.Filters.from_query(request.query_params)
        return render(request, "_rows.html", **row_context(request, name, names, filters, max(offset, 0), utcnow()))

    @r.get("/suggestions/new", response_class=HTMLResponse)
    def suggestions_new(request: Request, since: str, profile: str | None = None) -> HTMLResponse:
        guard(request)
        name, names = person(access.feeds, profile)
        when = parse_datetime(since) or utcnow()
        return render(request, "_fresh.html", count=store.count_new_since(names, when), since=since, profile=name)

    @r.get("/train", response_class=HTMLResponse)
    def train_page(request: Request, profile: str | None = None) -> HTMLResponse:
        if not allowed(request):
            return render(request, "login.html")
        feeds = access.feeds
        name, names = person(feeds, profile)
        return render(request, "train.html", profile=name, **train_context(feeds, name, names))

    @r.get("/train/cards", response_class=HTMLResponse)
    def train_cards(request: Request, profile: str | None = None) -> HTMLResponse:
        guard(request)
        feeds = access.feeds
        name, names = person(feeds, profile)
        return render(request, "_train_cards.html", profile=name, **train_context(feeds, name, names))

    def train_context(feeds: FeedSet, name: str | None, names: list[str]) -> dict[str, Any]:
        goals = tuple(g.spec() for g in feeds.profiles[name].goals) if name else ()
        cards = train.next_cards(store, names, goals, seed=name or "all")
        store.log_shown([(c.feed, c.item.id, 0, train.SLOT, None, c.item.score) for c in cards], utcnow(),
                        quiet_for=timedelta(0))
        titles = context(feeds, name)["titles"]
        return {"cards": [{"feed": c.feed, "item": c.item, "why": (lambda w: w[:1].upper() + w[1:])(why_line(c.item, titles)),
                           "text": " ".join((c.item.description or "").split())[:400],
                           "goal": titles.get(c.goal) if c.goal else None} for c in cards]}

    @r.get("/suggestions/{feed}/{item_id}", response_class=HTMLResponse)
    def suggestion_detail(request: Request, feed: str, item_id: str, view: str = "suggested") -> HTMLResponse:
        guard(request)
        return render(request, "_detail.html", **detail(feed, item_id, view))

    def detail(feed: str, item_id: str, view: str = "suggested") -> dict[str, Any]:
        feeds = access.feeds
        resolved = feeds.get(feed)
        item = store.get_feed_item(feed, item_id) if resolved else None
        if item is None:
            raise HTTPException(404, "no such item in that feed")
        titles = context(feeds, resolved.profile_name)["titles"]
        return {"feed": feed, "item": item, "why": why_line(item, titles), "labels": DIGEST_LABELS,
                "filters": stream.Filters(view=view if view in stream.VIEWS else "suggested"),
                "outcomes": OUTCOME_LABELS, "tracked": item.status in TRACKED,
                "sources": store.sources_for([item.id]).get(item.id, [item.source]), "titles": titles,
                "text": (item.description or "").strip()[:1500]}

    @r.post("/ui/label/{feed}/{item_id}/{label}")
    def label(request: Request, feed: str, item_id: str, label: str, view: str = "suggested") -> HTMLResponse:
        guard(request, change=True)
        if store.get_feed_item(feed, item_id) is None:
            raise HTTPException(404, "no such item in that feed")
        try:
            store.add_label(item_id, label, feed=feed)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        d = detail(feed, item_id, view)
        return render(request, "_label_result.html", **d)

    @r.post("/ui/checkin")
    def checkin(request: Request, profile: str = Form(), answer: str = Form()) -> HTMLResponse:
        guard(request, change=True)
        if answer not in ("yes", "somewhat", "no"):
            raise HTTPException(422, "answer yes, somewhat or no")
        store.add_checkin(f"profile:{profile}", answer)
        return HTMLResponse('<p class="quiet">Thanks. Asked again in a month.</p>')

    @r.get("/profile", response_class=HTMLResponse)
    def profile_page(request: Request, profile: str | None = None, error: str = "") -> HTMLResponse:
        if not allowed(request):
            return render(request, "login.html")
        feeds = access.feeds
        name, names = person(feeds, profile)
        definition = feeds.profiles.get(name) if name else None
        goals = definition.goals if definition else []
        return render(request, "profile.html", profile=name, definition=definition, goals=goals, feeds=names,
                      kinds=KINDS, playbooks=sorted(plans.load_playbooks(config.playbooks_dir, config.personal_dir)),
                      stats=metrics.summary(store, f"profile:{name}", names, tuple(g.spec() for g in goals)) if name else None,
                      editable=personal is not None and config.edit_interests, error=error)

    def save_profile(name: str, change) -> None:
        """Apply `change` to the profile's definition and save it to personal/profiles, after checking it."""
        if personal is None or not config.edit_interests:
            raise HTTPException(403, "editing is turned off")
        current = access.feeds.profiles.get(name)
        if current is None:
            raise HTTPException(404, f"no profile {name!r}")
        body = current.model_dump(mode="json", exclude_defaults=True)
        change(body)
        try:
            ProfileDefinition.model_validate(body)
            validate(config, store, "profile", name, body)
        except (ValidationError, DraftError) as exc:
            raise HTTPException(422, str(exc)) from None
        personal.write("profile", name, body)
        access.registry.reset()

    @r.post("/ui/profile/{name}/goals")
    def put_goal(request: Request, name: str, id: str = Form(), title: str = Form(""), kinds: list[str] = Form([]),
                 topics: str = Form(""), keywords: str = Form(""), weight: float = Form(1.0),
                 target_date: str = Form(""), playbook: str = Form("")) -> Response:
        guard(request, change=True)
        goal = {"id": id.strip(), "title": title.strip(), "kinds": kinds, "topics": _words(topics),
                "keywords": _words(keywords), "weight": weight, **({"target_date": target_date} if target_date else {}),
                **({"playbook": playbook} if playbook else {})}

        def change(body: dict) -> None:
            goals = [g for g in body.get("goals", []) if g["id"] != goal["id"]]
            existing = next((g for g in body.get("goals", []) if g["id"] == goal["id"]), None)
            position = body.get("goals", []).index(existing) if existing else len(goals)
            goals.insert(position, {k: v for k, v in goal.items() if v not in ("", [], None)})
            body["goals"] = goals
        save_profile(name, change)
        return Response(headers={"HX-Redirect": f"/profile?profile={name}"})

    @r.post("/ui/profile/{name}/goals/{goal_id}/delete")
    def delete_goal(request: Request, name: str, goal_id: str) -> Response:
        guard(request, change=True)
        def change(body: dict) -> None:
            body["goals"] = [g for g in body.get("goals", []) if g["id"] != goal_id]
            if not body["goals"]:
                del body["goals"]
        save_profile(name, change)
        return Response(headers={"HX-Redirect": f"/profile?profile={name}"})

    @r.post("/ui/profile/{name}/digest")
    def put_digest(request: Request, name: str, size: int = Form(), cadence: str = Form(), stretch: int = Form(),
                   explore: int = Form()) -> Response:
        guard(request, change=True)
        save_profile(name, lambda body: body.update(digest={"size": size, "cadence": cadence, "stretch": stretch,
                                                            "explore": explore}))
        return Response(headers={"HX-Redirect": f"/profile?profile={name}"})

    @r.get("/paths", response_class=HTMLResponse)
    def paths_page(request: Request, profile: str | None = None) -> HTMLResponse:
        if not allowed(request):
            return render(request, "login.html")
        feeds = access.feeds
        name, names = person(feeds, profile)
        if name is None:
            return render(request, "paths.html", profile=None, goals=[])
        books = plans.load_playbooks(config.playbooks_dir, config.personal_dir)
        found = plans.paths(store, feeds, name, books, planner)
        wanted = {item for g in found for p in ([g.following] if g.following else []) + (g.suggestions or [])
                  for _, item in (p["steps"] if isinstance(p, dict) else p.steps) if item}
        items: dict[str, Item] = {}
        for feed in names:
            for item_id in wanted - set(items):
                if (got := store.get_feed_item(feed, item_id)) is not None:
                    items[item_id] = got
        goals = []
        for g in found:
            steps = {st.id: st for st in books[g.playbook].steps} if g.playbook in books else {}
            def view(p: Any) -> dict:
                pairs = p["steps"] if isinstance(p, dict) else p.steps
                return {"id": p["id"] if isinstance(p, dict) else None, "why": "" if isinstance(p, dict) else p.why,
                        "pairs": json.dumps([list(x) for x in pairs]),
                        "steps": [{"title": steps[st].title if st in steps else st,
                                   "optional": steps[st].optional if st in steps else False,
                                   "item": items.get(item) if item else None} for st, item in pairs]}
            goals.append({"goal": g.goal, "playbook": books.get(g.playbook), "problem": g.problem,
                          "replanned": g.replanned, "following": view(g.following) if g.following else None,
                          "suggestions": [view(p) for p in g.suggestions or []]})
        return render(request, "paths.html", profile=name, goals=goals, playbooks=books)

    @r.post("/ui/paths/{name}/{goal}/follow")
    def follow(request: Request, name: str, goal: str, steps: str = Form()) -> Response:
        guard(request, change=True)
        definition = access.feeds.profiles.get(name)
        target = next((g for g in definition.goals if g.id == goal), None) if definition else None
        if target is None or not target.playbook:
            raise HTTPException(404, "no such goal with a playbook")
        store.follow_plan(name, goal, target.playbook, [tuple(x) for x in json.loads(steps)], None)
        return Response(headers={"HX-Redirect": f"/paths?profile={name}"})

    @r.post("/ui/plans/{plan_id}/abandon")
    def abandon(request: Request, plan_id: int, profile: str = Form()) -> Response:
        guard(request, change=True)
        store.set_plan_status(plan_id, "abandoned")
        return Response(headers={"HX-Redirect": f"/paths?profile={profile}"})

    # -- installing it as an app ----------------------------------------------------------------------

    @r.get("/manifest.webmanifest")
    def manifest() -> Response:
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    @r.get("/sw.js")
    def service_worker() -> Response:
        return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    return r


def _words(text: str) -> list[str]:
    return [w.strip() for w in text.replace("\n", ",").split(",") if w.strip()]
