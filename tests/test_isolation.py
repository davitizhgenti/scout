"""Tokens, scopes and isolation: a feed reads and changes only its own view; the operator sees all."""

import pytest
from fastapi.testclient import TestClient

from opp.core.api import create_app
from opp.core.feeds import Tokens
from tests.test_feed_pipeline import pipeline  # noqa: F401  (the three-feed fixture)


@pytest.fixture
def api(pipeline):  # noqa: F811
    pipeline.process_feeds()
    tokens = Tokens(pipeline.store)
    issued = {"admin": tokens.issue_admin(), **{n: tokens.issue_feed(n) for n in ("quant", "ml")}}
    return TestClient(create_app(pipeline.config, pipeline.store)), issued


def get(client, path, token=None, **kw):
    return client.get(path, headers={"Authorization": f"Bearer {token}"} if token else {}, **kw)


class TestWhoMaySee:
    def test_no_token_is_refused(self, api):
        client, _ = api
        r = get(client, "/feeds/quant/items")
        assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"

    def test_an_unknown_token_is_refused(self, api):
        assert get(api[0], "/feeds", "opp_nonsense").status_code == 401

    def test_a_feed_token_reads_its_own_feed(self, api):
        client, t = api
        body = get(client, "/feeds/quant/items", t["quant"]).json()
        assert {i["title"] for i in body["items"]} == {"Quant Trader", "Quant ML Hybrid"} and body["total"] == 2

    def test_a_feed_token_cannot_read_another_feed(self, api):
        client, t = api
        for path in ("/feeds/ml", "/feeds/ml/items", "/feeds/ml/explain/anything"):
            assert get(client, path, t["quant"]).status_code == 403

    def test_it_cannot_even_tell_whether_another_feed_exists(self, api):
        client, t = api
        assert get(client, "/feeds/no-such-feed/items", t["quant"]).status_code == 403
        assert get(client, "/feeds/no-such-feed/items", t["admin"]).status_code == 404

    def test_the_list_of_feeds_depends_on_the_token(self, api):
        client, t = api
        assert [f["name"] for f in get(client, "/feeds", t["quant"]).json()["feeds"]] == ["quant"]
        assert {f["name"] for f in get(client, "/feeds", t["admin"]).json()["feeds"]} == {"quant", "ml", "everything-eu"}

    def test_the_operator_reads_every_feed(self, api):
        client, t = api
        assert get(client, "/feeds/ml/items", t["admin"]).json()["total"] == 3

    def test_only_the_operator_may_ingest(self, api):
        client, t = api
        body = {"url": "https://example.org/x", "title": "X"}
        assert client.post("/ingest", json=body, headers={"Authorization": f"Bearer {t['quant']}"}).status_code == 403
        assert client.post("/ingest", json=body, headers={"Authorization": f"Bearer {t['admin']}"}).status_code == 202

    def test_health_needs_no_token(self, api):
        assert api[0].get("/health").status_code in (200, 503)

    def test_shared_endpoints_need_some_valid_token(self, api):
        client, t = api
        for path in ("/sources", "/plugins", "/schema", "/domains", "/corpus/items"):
            assert get(client, path).status_code == 401, path
            assert get(client, path, t["ml"]).status_code == 200, path


class TestTokenInTheUrl:
    def test_a_get_accepts_it_for_calendars_and_readers(self, api):
        client, t = api
        r = client.get("/feeds/quant/items", params={"token": t["quant"], "format": "ics"})
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/calendar")

    def test_it_is_still_scoped(self, api):
        client, t = api
        assert client.get("/feeds/ml/items", params={"token": t["quant"]}).status_code == 403

    def test_a_write_never_takes_it_from_the_url(self, api):
        client, t = api
        item = get(client, "/feeds/quant/items", t["quant"]).json()["items"][0]["id"]
        r = client.post(f"/feeds/quant/items/{item}/label", params={"token": t["quant"]}, json={"label": "saved"})
        assert r.status_code == 401


class TestFeedsStayApart:
    def test_labelling_in_one_feed_leaves_the_other(self, api):
        client, t = api
        shared = next(i for i in get(client, "/feeds/quant/items", t["quant"]).json()["items"] if i["title"] == "Quant ML Hybrid")["id"]
        r = client.post(f"/feeds/quant/items/{shared}/label", json={"label": "dismissed"}, headers={"Authorization": f"Bearer {t['quant']}"})
        assert r.status_code == 200 and r.json()["status"] == "dismissed"
        assert "Quant ML Hybrid" not in {i["title"] for i in get(client, "/feeds/quant/items", t["quant"]).json()["items"]}
        ml = {i["title"]: i["status"] for i in get(client, "/feeds/ml/items", t["ml"]).json()["items"]}
        assert ml["Quant ML Hybrid"] == "new"

    def test_an_item_a_feed_dropped_is_a_404_with_a_pointer_to_explain(self, api):
        client, t = api
        ml_only = next(i for i in get(client, "/feeds/ml/items", t["ml"]).json()["items"] if i["title"] == "ML Researcher")["id"]
        r = get(client, f"/feeds/quant/items/{ml_only}", t["quant"])
        assert r.status_code == 404 and f"/feeds/quant/explain/{ml_only}" in r.json()["detail"]

    def test_explain_says_why_it_was_dropped_and_why_it_is_kept(self, api):
        client, t = api
        items = {i["title"]: i["id"] for i in get(client, "/feeds/ml/items", t["ml"]).json()["items"]}
        out = get(client, f"/feeds/quant/explain/{items['ML Researcher']}", t["quant"]).json()
        assert out["decision"] == "dropped" and "no interest matched" in out["reasons"][0]
        kept = get(client, f"/feeds/quant/explain/{get(client, '/feeds/quant/items', t['quant']).json()['items'][0]['id']}", t["quant"]).json()
        assert kept["decision"] == "kept" and kept["why"]["match"]

    def test_the_corpus_has_no_personal_state(self, api):
        client, t = api
        listing = get(client, "/corpus/items", t["quant"]).json()
        assert listing["total"] == 4
        assert not {"score", "status", "why", "explore", "eligibility"} & set(listing["items"][0])
        detail = get(client, f"/corpus/items/{listing['items'][0]['id']}", t["quant"]).json()
        assert not {"score", "status", "why", "explore", "labels", "feed"} & set(detail)
        assert "verdict" not in detail["eligibility"]

    def test_the_corpus_filters_by_topic_including_narrower_ones(self, api):
        client, t = api
        found = get(client, "/corpus/items", t["ml"], params={"topic": "finance"}).json()
        assert {i["title"] for i in found["items"]} == {"Quant Trader", "Quant ML Hybrid", "EU Only Analyst"}

    def test_a_feed_item_carries_the_feeds_own_view(self, api):
        client, t = api
        mine = get(client, "/feeds/ml/items", t["ml"]).json()["items"]
        one = next(i for i in mine if i["title"] == "EU Only Analyst")
        assert one["eligibility"]["verdict"] == "eligible" and one["score"] is not None
        detail = get(client, f"/feeds/ml/items/{one['id']}", t["ml"]).json()
        assert detail["feed"] == "ml" and detail["eligibility"]["verdict"] == "eligible"


class TestOpenModes:
    def test_auth_none_opens_everything_and_aliases_the_default_feed(self, pipeline):
        pipeline.process_feeds()
        pipeline.config.auth, pipeline.config.default_feed = "none", "ml"
        client = TestClient(create_app(pipeline.config, pipeline.store))
        assert client.get("/feeds/quant/items").status_code == 200
        assert {i["title"] for i in client.get("/items").json()["items"]} == {"EU Only Analyst", "ML Researcher", "Quant ML Hybrid"}
        assert client.get("/feed").json()["count"] == 3

    def test_with_tokens_the_old_addresses_point_at_the_new_ones(self, api):
        client, t = api
        r = get(client, "/items", t["admin"])
        assert r.status_code == 404 and "/feeds/{feed}/items" in r.json()["detail"]

    def test_without_feeds_the_single_person_mode_is_open(self, tmp_path, fake_sources, store):
        from opp.core.pipeline import Config
        from opp.testing import write_project
        config = Config.load(write_project(tmp_path), data_dir=tmp_path / "data")
        client = TestClient(create_app(config, store))
        assert client.get("/feed").status_code == 200 and client.get("/sources").status_code == 200


def test_health_reports_each_feeds_last_run(api):
    client, _ = api
    feeds = client.get("/health").json()["feeds"]
    assert set(feeds) == {"quant", "ml", "everything-eu"}
