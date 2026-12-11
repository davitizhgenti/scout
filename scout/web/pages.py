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
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from scout.core import digest as digestlib
from scout.core import metrics, plans
from scout.core.pipeline import PluginSpec, instantiate
from scout.core.feeds import FeedSet, Personal, ProfileDefinition
from scout.core.item import KINDS, Item
from scout.core.plugin import DigestSpec
from scout.core.preview import DraftError, validate
from scout.core.store import FeedQuery, Store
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

    def card(request: Request, feed: str, item: Item, titles: dict[str, str], label: str | None,
             tracking: bool) -> HTMLResponse:
        return render(request, "_card.html", feed=feed, item=item, why=why_line(item, titles), label=label,
                      actions=OUTCOME_LABELS if tracking else DIGEST_LABELS, tracking=tracking)

    # -- pages --------------------------------------------------------------------------------------

    @r.get("/")
    def home() -> RedirectResponse:
        return RedirectResponse("/digest", status_code=303)

    @r.get("/login")
    def login(token: str = "") -> Response:
        found = access.tokens.resolve(token)
        if found is None or found.kind != "admin":
            raise HTTPException(401, "that is not the operator token (`scout feed token --admin`)")
        response = RedirectResponse("/digest", status_code=303)
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=400 * 86400,
                            secure=False, path="/")
        return response

    @r.get("/digest", response_class=HTMLResponse)
    def digest_page(request: Request, profile: str | None = None) -> HTMLResponse:
        if not allowed(request):
            return render(request, "login.html")
        feeds = access.feeds
        name, names = person(feeds, profile)
        spec = feeds.profiles[name].digest.spec() if name else DigestSpec()
        issue = digestlib.issue(store, f"profile:{name}" if name else "all", names, spec)
        titles = goal_titles(feeds, name)
        tracking = [(f, i) for f in names for status in TRACKED
                    for i in store.feed_view(f, FeedQuery(status=status, sort="deadline", limit=50))]
        seen: set[str] = set()
        tracking = [(f, i) for f, i in tracking if not (i.id in seen or seen.add(i.id))]
        return render(request, "digest.html", profile=name, issue=issue, titles=titles, why=why_line,
                      tracking=tracking, labels=DIGEST_LABELS, outcomes=OUTCOME_LABELS,
                      checkin=metrics.checkin_due(store, f"profile:{name}") if name else False, question=CHECKIN)

    @r.post("/ui/label/{feed}/{item_id}/{label}")
    def label(request: Request, feed: str, item_id: str, label: str, tracking: bool = False) -> HTMLResponse:
        guard(request, change=True)
        feeds = access.feeds
        resolved = feeds.get(feed)
        if resolved is None or store.get_feed_item(feed, item_id) is None:
            raise HTTPException(404, "no such item in that feed")
        try:
            store.add_label(item_id, label, feed=feed)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        item = store.get_feed_item(feed, item_id)
        shown = None if label == "new" else label
        return card(request, feed, item, goal_titles(feeds, resolved.profile_name), shown, tracking)

    @r.post("/ui/digest/{digest_id}/done")
    def done(request: Request, digest_id: int) -> Response:
        guard(request, change=True)
        store.mark_digest_done(digest_id)
        return Response(headers={"HX-Redirect": "/digest"})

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
