"""Paths: a goal with a playbook and a date gets paths of real opportunities; follow one, and it is replanned when a
step breaks, keeping the steps you acted on."""

from datetime import date, timedelta

import pytest
import yaml
from fastapi.testclient import TestClient

from scout.core import plans
from scout.core.api import create_app
from scout.core.feeds import FeedError, Personal
from scout.core.pipeline import Config, Pipeline
from scout.core.store import FeedItemRow
from scout.testing import make_item, write_project

TODAY = date.today()
TARGET = TODAY + timedelta(days=500)
PLAYBOOK = {"title": "Funded master's", "steps": [
    {"id": "build", "title": "A summer school", "kinds": ["summer_school"], "window": [-17, -8]},
    {"id": "fund", "title": "The scholarship", "kinds": ["scholarship"], "window": [-9, -1]}]}


@pytest.fixture
def setup(tmp_path, store):
    config = Config.load(write_project(tmp_path), data_dir=tmp_path / "data")
    config.auth = "none"
    (config.playbooks_dir).mkdir(parents=True)
    (config.playbooks_dir / "masters.yaml").write_text(yaml.safe_dump(PLAYBOOK))
    Personal(config.personal_dir).write("profile", "me", {"title": "Me", "goals": [
        {"id": "masters", "title": "A funded master's", "kinds": ["scholarship"], "target_date": TARGET.isoformat(),
         "playbook": "masters"},
        {"id": "loose", "title": "Something without a plan"}]})
    pipeline = Pipeline(config, store, device="cpu")
    pipeline.sync_feeds()
    school = make_item("Summer school A", kind="summer_school", deadline=TARGET - timedelta(days=300))
    school2 = make_item("Summer school B", kind="summer_school", deadline=TARGET - timedelta(days=330))
    grant = make_item("Big scholarship", kind="scholarship", deadline=TARGET - timedelta(days=120))
    grant2 = make_item("Small scholarship", kind="scholarship", deadline=TARGET - timedelta(days=100))
    items = [school, school2, grant, grant2]
    store.save_items(items)
    store.save_feed_items("me", [FeedItemRow(i.id, "eligible", score=s, serves=["masters"] if i.kind == "scholarship" else [])
                                 for i, s in zip(items, (0.8, 0.6, 0.9, 0.5))])
    return TestClient(create_app(config, store)), config, store, {i.title: i for i in items}


def test_a_goal_with_a_playbook_and_a_date_gets_paths_of_real_items(setup):
    client, *_ , items = setup
    body = client.get("/profiles/me/paths").json()
    masters, loose = body["goals"]
    assert loose["problem"].startswith("give this goal a playbook") and not loose["suggestions"]
    best = masters["suggestions"][0]
    assert [s["item"]["title"] for s in best["steps"]] == ["Summer school A", "Big scholarship"]
    assert len(masters["suggestions"]) >= 2 and masters["following"] is None


def test_following_a_path_and_replanning_when_a_step_breaks(setup):
    client, config, store, items = setup
    best = client.get("/profiles/me/paths").json()["goals"][0]["suggestions"][0]
    steps = [[s["step"], s["item"]["id"]] for s in best["steps"]]
    followed = client.post("/profiles/me/paths/masters/follow", json={"steps": steps}).json()["goals"][0]
    assert followed["following"]["id"] and not followed["suggestions"]
    store.add_label(items["Summer school A"].id, "applied", feed="me")          # done: it stays
    store.add_label(items["Big scholarship"].id, "dismissed", feed="me")        # broken: replanned
    again = client.get("/profiles/me/paths").json()["goals"][0]
    titles = [s["item"]["title"] for s in again["following"]["steps"]]
    assert titles == ["Summer school A", "Small scholarship"] and "Big scholarship was dismissed" in again["replanned"]
    assert again["following"]["id"] != followed["following"]["id"]
    assert client.get("/profiles/me/paths").json()["goals"][0]["replanned"] == ""     # settled: no churn


def test_abandoning_a_path_brings_the_suggestions_back(setup):
    client, *_ = setup
    best = client.get("/profiles/me/paths").json()["goals"][0]["suggestions"][0]
    plan = client.post("/profiles/me/paths/masters/follow",
                       json={"steps": [[s["step"], s["item"]["id"]] for s in best["steps"]]}).json()["goals"][0]["following"]
    assert client.post(f"/plans/{plan['id']}/abandon").status_code == 204
    assert client.get("/profiles/me/paths").json()["goals"][0]["suggestions"]


def test_a_broken_playbook_is_reported_with_its_file(tmp_path):
    (tmp_path / "playbooks").mkdir()
    (tmp_path / "playbooks" / "bad.yaml").write_text("title: Bad\nsteps:\n  - {id: x, window: [3, -3]}\n")
    with pytest.raises(FeedError, match="bad.yaml: .*window"):
        plans.load_playbooks(tmp_path / "playbooks", None)


def test_the_shipped_playbooks_load():
    from scout.testing import REPO
    books = plans.load_playbooks(REPO / "config" / "playbooks", None)
    assert {"funded-masters", "internship", "research-career", "exchange-semester"} <= set(books)
