"""The feed API: the only way data leaves the engine. Every response is typed in opp.core.schemas,
so /docs and /openapi.json describe each field."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path as FsPath
from typing import Any, Literal

from fastapi import Body, Depends, FastAPI, HTTPException, Path, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from opp.core import registry
from opp.core.api_feeds import DENIED, NOT_FOUND, Access, item_summary, register  # noqa: F401  (item_summary: re-exported)
from opp.core.details import Catalog
from opp.core.item import to_iso, utcnow
from opp.core.pipeline import Config, feed_registry, load_formats
from opp.core.schemas import (HealthResponse, IngestResult, PluginsResponse, RecordsResponse, SchemaResponse, SourceDetail,
                              SourcesResponse)
from opp.core.store import Store

PAGE = FsPath(__file__).resolve().parent.parent / "web" / "index.html"
STALE_AFTER = timedelta(hours=6)
EMPTY_RUNS_FLAG = 3

TAGS = [
    {"name": "feeds", "description": "A feed is one person's or interest's view of the opportunities: its ranked items (JSON, calendar or Atom), "
                                      "the full record of one item, and why an item is in or out. Send the feed's token as `Authorization: Bearer`."},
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
    access = Access(config, store, feed_registry(config, store))
    app = FastAPI(
        title="Opportunity Engine API", version="0.2.0", openapi_tags=TAGS,
        description="Opportunities (internships, competitions, scholarships, exchanges, research programmes, jobs) found "
                    "once from shared sources, then filtered, checked against who each reader is, and ranked per feed. "
                    "Each feed has its own token. Read-only except for labelling items and pushing new ones in. "
                    "Dates are ISO 8601, times UTC.")
    if config.cors_origins:       # opt-in: lets a web page (e.g. viewer/index.html) read, never write
        app.add_middleware(CORSMiddleware, allow_origins=config.cors_origins, allow_methods=["GET"], allow_headers=["Authorization"])
    principal, admin = register(app, access, store, catalog, formats, config)

    @app.get("/", include_in_schema=False)
    def page() -> HTMLResponse:
        """The web page: every feed's opportunities on one list, the interests editor, and what the server is doing."""
        return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})

    @app.get("/sources", tags=["sources"], response_model=SourcesResponse, responses=DENIED, dependencies=[Depends(principal)])
    def sources() -> dict[str, Any]:
        """Every concrete source (a real site) and every connector usable as a source, configured or
        not: what it is, which connector it reads with, and how it is doing."""
        return {"sources": [catalog.summary(n) for n in catalog.plugin_names("source")],
                "connectors": [catalog.summary(n) for n in catalog.plugin_names("connector")], **catalog.totals()}

    @app.get("/plugins", tags=["plugins"], response_model=PluginsResponse, response_model_exclude_none=True, responses=DENIED,
             dependencies=[Depends(principal)])
    def plugins(kind: Literal["connectors", "stages", "formats"] | None = Query(None, description="Only this group")) -> dict[str, Any]:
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
                       feed: str | None = Query(None, description="Only the records of one configured entry (an instance name from pipeline.yaml)"),
                       q: str | None = Query(None, description="Text to find inside the record"),
                       limit: int = Query(50, ge=1, le=500, description="Page size"),
                       offset: int = Query(0, ge=0, description="Records to skip")) -> dict[str, Any]:
        """The latest native record of each posting, exactly as the source sent it."""
        name = registry.canonical("source", name)
        if name not in catalog.plugin_names():
            raise HTTPException(404, f"no source {name!r}")
        try:
            return catalog.records(name, feed, q, limit, offset)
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
        feed = cls(cls.Params())
        new = 0
        for entry in entries:
            record = feed.validate(entry.model_dump())
            item = feed.to_item(record)
            new += store.add_raw("ingest", item, record.model_dump(mode="json"), schema_version=feed.schema_version)
        return {"accepted": len(entries), "new": new}

    @app.get("/health", tags=["operations"], response_model=HealthResponse,
             responses={503: {"model": HealthResponse, "description": "The process job has not succeeded in the last 6 hours"}})
    def health() -> JSONResponse:
        """Per-source last success and counts, job status, the live scorer and the device. Answers 503 when
        processing is stale, so any uptime checker can watch it."""
        now = utcnow()
        counts = store.item_counts_by_source()
        sources = {}
        for name in source_names:
            runs = store.runs(f"source:{name}", limit=EMPTY_RUNS_FLAG)
            empty = len(runs) == EMPTY_RUNS_FLAG and all(not r["ok"] or not r["count"] for r in runs)
            last_ok = store.last_success(f"source:{name}")
            sources[name] = {
                "last_success": to_iso(last_ok),
                "last_count": runs[0]["count"] if runs else None,
                "last_error": runs[0]["error"] if runs and not runs[0]["ok"] else None,
                "items": counts.get(name, 0),
                "flagged": empty,
                "interval_s": store.get_meta(f"interval:{name}"),
            }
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
                             "last_success": to_iso(store.last_success(f"feed:{f.name}"))}
        last_process = store.last_success("process")
        healthy = last_process is not None and now - last_process <= STALE_AFTER
        body = {
            "status": "ok" if healthy else "stale",
            "items": store.count_items(),
            "device": store.get_meta("device", "unknown"),
            "model": store.get_meta("rank.report", {"live": "rules"}),
            "sources": sources,
            "jobs": jobs,
            "feeds": feeds,
        }
        return JSONResponse(body, status_code=200 if healthy else 503)

    return app
