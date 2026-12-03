"""Helpers for tests of the engine and of source folders (the "testing kit").

    from opp.testing import FakeWeb, make_item, source_fixture

Kept inside the package so tests under `sources/<name>/tests/` use exactly the same tools
as the core tests, and `opp new-source` can scaffold tests that work out of the box.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

import httpx
from opp.core.http import Http
from opp.core.item import Item

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures"            # fixtures shared by core tests
SOURCES = REPO / "sources"
PLUGINS = REPO / "plugins"
TODAY = date.today()


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


def fixture_json(name: str) -> Any:
    return json.loads(fixture_text(name))


def source_fixture(test_file: str, name: str) -> str:
    """Text of `fixtures/<name>` next to the tests/ directory of the source that `test_file` is in."""
    return (Path(test_file).resolve().parent.parent / "fixtures" / name).read_text()


class FakeSolver:
    """Speaks FlareSolverr's /v1 protocol. `request.get` replies are served in order."""

    def __init__(self, pages: list[str], fail_first: bool = False):
        self.pages = list(pages)
        self.fail_first = fail_first
        self.calls: list[dict] = []
        self.sessions: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.calls.append(body)
        if body["cmd"] == "sessions.create":
            self.sessions.add(body["session"])
        elif body["cmd"] == "sessions.destroy":
            self.sessions.discard(body["session"])
        elif body["cmd"] == "request.get":
            assert body["session"] in self.sessions, "request outside a live session"
            if self.fail_first:
                return httpx.Response(200, json={"status": "error", "message": "Cloudflare challenge not solved"})
            return httpx.Response(200, json={"status": "ok", "solution": {
                "status": 200, "url": body["url"], "response": self.pages.pop(0)}})
        return httpx.Response(200, json={"status": "ok"})

    @property
    def loads(self) -> list[dict]:
        return [c for c in self.calls if c["cmd"] == "request.get"]


Route = Callable[[httpx.Request], httpx.Response] | httpx.Response | Any


class FakeWeb:
    """Maps 'host/path' prefixes to canned responses and records every request."""

    def __init__(self, routes: dict[str, Route] | None = None):
        self.routes: dict[str, Route] = dict(routes or {})
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = f"{request.url.host}{request.url.path}"
        for prefix in sorted(self.routes, key=len, reverse=True):
            if key.startswith(prefix):
                route = self.routes[prefix]
                if callable(route):
                    return route(request)
                if isinstance(route, httpx.Response):
                    return route
                if isinstance(route, (dict, list)):
                    return httpx.Response(200, json=route)
                return httpx.Response(200, text=str(route))
        return httpx.Response(404, text=f"no route for {key}")


def make_http(web: FakeWeb) -> Http:
    return Http(contact="test@example.com", transport=httpx.MockTransport(web),
                min_delay=0, sleep=lambda _: None, retries=1)


REPO_CONFIG = REPO / "config"

PIPELINE_YAML = """
profile: config/profile.md
contact: test@example.com
sources:
  - use: recurring
  - use: greenhouse
    every: 6h
    boards: [janestreet]
  - use: json_api
    name: remotive
    every: auto
    min: 1h
    max: 12h
    url: https://remotive.com/api/remote-jobs
    items: jobs
    map: {title: title, org: company_name, url: url, description: description,
          location: candidate_required_location}
stages:
  - use: normalize
  - use: dedup
  - use: extract
  - use: classify
    model: null
  - use: eligibility
    citizenship: EU
    countries: [NL, CH, DE, GB]
  - use: rank
    explore: 1
    protect_top: 1
formats: [atom, ics]
jobs:
  process: 15m
"""

FAKE_ROUTES = {
    "boards-api.greenhouse.io/v1/boards/janestreet/jobs": "greenhouse_janestreet.json",
    "remotive.com/api/remote-jobs": "remotive.json",
}


def write_project(root: Path, pipeline_yaml: str = PIPELINE_YAML) -> Path:
    """A config/ directory like the shipped one, with a test pipeline.yaml. The repo's
    sources/ and plugins/ folders are used unless the yaml sets them itself."""
    if "sources_dir" not in pipeline_yaml:
        pipeline_yaml = f"sources_dir: {SOURCES}\n" + pipeline_yaml
    if "plugins_dir" not in pipeline_yaml:
        pipeline_yaml = f"plugins_dir: {PLUGINS}\n" + pipeline_yaml
    config = root / "config"
    config.mkdir(parents=True, exist_ok=True)
    for name in ("profile.md", "taxonomy.yaml", "recurring.yaml", "kind_examples.yaml"):
        (config / name).write_text((REPO_CONFIG / name).read_text())
    (config / "pipeline.yaml").write_text(pipeline_yaml)
    return config / "pipeline.yaml"


def make_item(title: str = "Quantitative Trader Intern", url: str | None = None,
              source: str = "greenhouse:test", days: int | None = None, **kw: Any) -> Item:
    """An item with a deadline `days` from today (None for no deadline)."""
    url = url if url is not None else f"https://example.com/{title.lower().replace(' ', '-')}"
    if days is not None:
        kw.setdefault("deadline", TODAY + timedelta(days=days))
    return Item.new(url=url, title=title, source=source, **kw)
