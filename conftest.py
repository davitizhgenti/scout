"""Shared pytest fixtures for the engine tests (tests/) and the source tests (sources/*/tests/)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

import pytest

from scout.core import registry
from scout.core.plugin import Context
from scout.core.store import Store
from scout.testing import FAKE_ROUTES, PLUGINS, SOURCES, FakeWeb, fixture_json, make_http

registry.use_plugins_dir(PLUGINS)
registry.use_sources_dir(SOURCES)
registry.discover()          # before test modules import plugin code (scout_plugins.*, scout_sources.*)


@pytest.fixture
def web() -> FakeWeb:
    return FakeWeb()


@pytest.fixture
def store(tmp_path: Path) -> Store:
    s = Store(tmp_path / "data" / "scout.db")
    yield s
    s.close()


@pytest.fixture
def make_ctx(store: Store, web: FakeWeb, tmp_path: Path) -> Callable[..., Context]:
    def build(profile: str = "", base: Path | None = None, feed=None) -> Context:
        return Context(http=make_http(web), store=store, device="cpu", log=logging.getLogger("test"),
                       base=base or tmp_path, data_dir=tmp_path / "data", profile=profile, feed=feed)
    return build


@pytest.fixture
def ctx(make_ctx) -> Context:
    return make_ctx()


@pytest.fixture
def fake_sources(web: FakeWeb) -> FakeWeb:
    for route, name in FAKE_ROUTES.items():
        web.routes[route] = fixture_json(name)
    return web
