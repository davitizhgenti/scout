"""Editing interests from the page: creating, checking, previewing, deleting; and what the worker then does."""

import pytest
import yaml
from fastapi.testclient import TestClient

from scout.core.api import create_app
from scout.core.feeds import Tokens
from scout.core.preview import DraftError, preview, validate
from scout.core.store import FeedQuery
from scout.testing import TODAY
from tests.test_feed_pipeline import corpus_item, pipeline  # noqa: F401  (three feeds over four items)


@pytest.fixture
def api(pipeline):  # noqa: F811
    pipeline.process_feeds()
    pipeline.config.auth = "none"
    return TestClient(create_app(pipeline.config, pipeline.store)), pipeline


DRAFT = {"title": "Reading list", "interests": {"topics": ["finance.quant"]}}


def saved_file(pipeline, kind, name):
    return pipeline.config.personal_dir / ("feeds" if kind == "feed" else "profiles") / f"{name}.yaml"


class TestCreatingAndChanging:
    def test_a_feed_made_in_the_page_is_saved_to_personal_and_listed(self, api):
        client, pipeline = api
        r = client.put("/feeds/reading", json=DRAFT)
        assert r.status_code == 200 and r.json()["origin"] == "personal" and r.json()["editable"] is True
        assert r.json()["definition"]["interests"]["topics"] == ["finance.quant"]
        assert yaml.safe_load(saved_file(pipeline, "feed", "reading").read_text())["title"] == "Reading list"
        listed = {f["name"]: f for f in client.get("/feeds").json()["feeds"]}
        assert listed["reading"]["origin"] == "personal" and listed["quant"]["origin"] == "config"

    def test_it_can_be_replaced_and_read_back(self, api):
        client, _ = api
        client.put("/feeds/reading", json=DRAFT)
        client.put("/feeds/reading", json={**DRAFT, "title": "Renamed", "kinds": ["job"]})
        got = client.get("/feeds/reading/definition").json()
        assert got["definition"]["title"] == "Renamed" and got["definition"]["kinds"] == ["job"]

    def test_the_worker_then_builds_it_and_the_page_list_includes_it(self, api):
        client, pipeline = api
        client.put("/feeds/reading", json={"title": "Reading", "interests": {"topics": ["cs.ml"]}})
        pipeline.process_feeds()
        names = {i["title"]: {m["feed"] for m in i["feeds"]} for i in client.get("/opportunities").json()["items"]}
        assert "reading" in names["ML Researcher"] and "reading" not in names["Quant Trader"]

    @pytest.mark.parametrize("body, message", [
        ({"interests": {"topics": ["no.such"]}}, "unknown topics"),
        ({"colour": "red"}, "colour"),
        ({"profile": "ghost"}, "ghost"),
        ({"kinds": ["spaceflight"]}, "unknown kinds"),
        ({"ranking": {"no_such_param": 1}}, "no_such_param"),
        ({"sources": {"names": ["nowhere"]}}, "unknown sources"),
    ])
    def test_an_invalid_feed_is_refused_with_the_reason_and_nothing_is_stored(self, api, body, message):
        client, pipeline = api
        r = client.put("/feeds/bad", json=body)
        assert r.status_code == 422 and message in r.json()["detail"]
        assert not saved_file(pipeline, "feed", "bad").exists()

    def test_names_are_checked(self, api):
        assert api[0].put("/feeds/Bad Name", json={}).status_code == 422

    def test_saving_a_shared_feed_makes_your_own_copy_and_deleting_it_brings_the_shared_one_back(self, api):
        client, pipeline = api
        shared = client.get("/feeds/quant/definition").json()
        assert shared["origin"] == "config" and client.delete("/feeds/quant").status_code == 404
        mine = client.put("/feeds/quant", json={**shared["definition"], "title": "My quant"}).json()
        assert mine["origin"] == "personal" and mine["definition"]["title"] == "My quant"
        assert client.delete("/feeds/quant").status_code == 204
        back = client.get("/feeds/quant/definition").json()
        assert back["origin"] == "config" and back["definition"].get("title") == shared["definition"].get("title")

    def test_deleting_a_feed_made_in_the_page(self, api):
        client, pipeline = api
        client.put("/feeds/reading", json=DRAFT)
        pipeline.process_feeds()
        assert client.delete("/feeds/reading").status_code == 204
        assert client.get("/feeds/reading/definition").status_code == 404
        assert client.delete("/feeds/reading").status_code == 404
        pipeline.process_feeds()
        assert pipeline.store.get_feed("reading") is None

    def test_editing_can_be_turned_off(self, api):
        client, pipeline = api
        pipeline.config.edit_interests = False
        assert client.put("/feeds/reading", json=DRAFT).status_code == 403
        assert client.post("/feeds/preview", json={"feed": DRAFT}).status_code == 200     # looking is still allowed
        assert {f["editable"] for f in client.get("/feeds").json()["feeds"]} == {False}


class TestProfiles:
    PROFILE = {"title": "An exchange student", "eligibility": {"citizenship": "EU", "study_country": "NL"}}

    def test_create_list_use_and_delete(self, api):
        client, _ = api
        assert client.put("/profiles/exchange", json=self.PROFILE).status_code == 200
        client.put("/feeds/abroad", json={"profile": "exchange", "interests": {"topics": ["cs"]}})
        listed = {p["name"]: p for p in client.get("/profiles").json()["profiles"]}
        assert listed["exchange"]["origin"] == "personal" and listed["exchange"]["used_by"] == ["abroad"]
        assert listed["georgian"]["origin"] == "config"
        assert client.delete("/profiles/exchange").status_code == 409                  # in use
        client.delete("/feeds/abroad")
        assert client.delete("/profiles/exchange").status_code == 204

    def test_an_invalid_profile_is_refused(self, api):
        client, _ = api
        assert "nonsense" in client.put("/profiles/p", json={"nonsense": 1}).json()["detail"]
        r = client.put("/profiles/p", json={"eligibility": {"no_such_param": 1}})
        assert r.status_code == 422 and "no_such_param" in r.json()["detail"]

    def test_a_change_that_would_break_a_feed_using_it_is_refused(self, api):
        client, pipeline = api
        client.put("/profiles/exchange", json=self.PROFILE)
        client.put("/feeds/abroad", json={"profile": "exchange"})
        r = client.put("/profiles/exchange", json={"eligibility": {"no_such_param": 1}})
        assert r.status_code == 422 and "would break" in r.json()["detail"] or "no_such_param" in r.json()["detail"]
        assert yaml.safe_load(saved_file(pipeline, "profile", "exchange").read_text()) == self.PROFILE

    def test_a_shared_profile_is_replaced_by_your_copy_and_comes_back_when_it_is_deleted(self, api):
        client, _ = api
        assert client.delete("/profiles/georgian").status_code == 404           # nothing of your own to delete
        assert client.put("/profiles/georgian", json=self.PROFILE).status_code == 200
        assert client.delete("/profiles/georgian").status_code == 204           # in use, but the shared one takes over


class TestPreview:
    def test_it_matches_what_a_real_run_keeps(self, api):
        client, pipeline = api
        draft = {"profile": "european", "interests": {"topics": ["cs.ml"]}}
        shown = client.post("/feeds/preview", json={"name": "reading", "feed": draft}).json()
        client.put("/feeds/reading", json=draft)
        pipeline.process_feeds(only="reading")
        real = {i.title for i in pipeline.store.feed_view("reading", FeedQuery(limit=50, today=TODAY))}
        assert {r["title"] for r in shown["kept_sample"]} <= real and shown["kept"] == len(real) == 3
        assert shown["scanned"] == shown["corpus"] == 4 and shown["dropped"] == 1
        assert shown["gates"] == {"topic": 3} and shown["verdicts"] == {"eligible": 1, "check_eligibility": 2}

    def test_it_says_why_things_were_rejected(self, api):
        shown = api[0].post("/feeds/preview", json={"name": "d", "feed": {"interests": {"topics": ["finance.quant"]}, "kinds": ["job"]}}).json()
        assert shown["kept"] == 0 and shown["dropped_by"] == {"match: kind not accepted": 4}
        assert "kind internship is not one the feed accepts" in shown["dropped_sample"][0]["why"]

    def test_interest_failures_are_listed_before_the_others(self, api):
        shown = api[0].post("/feeds/preview", json={"name": "d", "feed": {"interests": {"topics": ["health"]}}}).json()
        assert shown["dropped_by"] == {"match: no interest matched": 4}
        assert all("no interest matched" in r["why"] for r in shown["dropped_sample"])

    def test_nothing_is_written(self, api):
        client, pipeline = api
        before = (sorted(pipeline.config.personal_dir.rglob("*")), pipeline.store._query("SELECT count(*) FROM feed_items")[0][0])
        client.post("/feeds/preview", json={"name": "d", "feed": DRAFT})
        assert before == (sorted(pipeline.config.personal_dir.rglob("*")), pipeline.store._query("SELECT count(*) FROM feed_items")[0][0])

    def test_a_draft_may_bring_its_own_profile(self, api):
        shown = api[0].post("/feeds/preview", json={"name": "d", "feed": {"interests": {"topics": ["cs.ml"]}},
                                                    "profile": {"eligibility": {"citizenship": "GE"}}}).json()
        assert shown["kept"] == 2 and shown["dropped"] == 2 and "none" not in shown["verdicts"]      # judged against the draft
        assert "EU Only Analyst" not in {r["title"] for r in shown["kept_sample"]}                                   # a Georgian passport rules it out

    def test_a_draft_that_is_invalid_is_a_422_with_the_reason(self, api):
        r = api[0].post("/feeds/preview", json={"name": "d", "feed": {"interests": {"topics": ["no.such"]}}})
        assert r.status_code == 422 and "unknown topics" in r.json()["detail"]
        assert api[0].post("/feeds/preview", json={"name": "d"}).status_code == 422

    def test_it_looks_only_at_the_newest_items_when_asked_to(self, pipeline):  # noqa: F811
        pipeline.store.save_items([corpus_item(f"Filler {n}", ["cs.ml"]) for n in range(30)])
        shown = preview(pipeline.config, pipeline.store, "d", {"interests": {"topics": ["cs.ml"]}}, scan=10)
        assert shown["scanned"] == 10 and shown["corpus"] == 34 and shown["kept"] == 10


class TestWhoMayEdit:
    def test_with_tokens_only_the_operator_edits_and_previews(self, pipeline):  # noqa: F811
        pipeline.process_feeds()
        tokens = Tokens(pipeline.store)
        admin, feed = tokens.issue_admin(), tokens.issue_feed("quant")
        client = TestClient(create_app(pipeline.config, pipeline.store))
        h = lambda t: {"Authorization": f"Bearer {t}"}
        assert client.put("/feeds/reading", json=DRAFT).status_code == 401
        assert client.put("/feeds/reading", json=DRAFT, headers=h(feed)).status_code == 403
        assert client.post("/feeds/preview", json={"feed": DRAFT}, headers=h(feed)).status_code == 403
        assert client.put("/feeds/reading", json=DRAFT, headers=h(admin)).status_code == 200
        assert client.get("/profiles", headers=h(feed)).status_code == 403
        assert client.get("/feeds/quant/definition", headers=h(feed)).status_code == 200
        assert client.get("/feeds/ml/definition", headers=h(feed)).status_code == 403


def test_validate_reports_the_name_of_what_is_wrong(pipeline):  # noqa: F811
    with pytest.raises(DraftError, match="feed x: .*unknown topics"):
        validate(pipeline.config, pipeline.store, "feed", "x", {"interests": {"topics": ["no.such"]}})
