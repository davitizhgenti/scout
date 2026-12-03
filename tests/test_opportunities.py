"""All feeds on one list: each item once, with the feeds that keep it."""

import pytest
from fastapi.testclient import TestClient

from scout.core.api import create_app
from scout.core.feeds import Tokens
from scout.core.item import utcnow
from scout.core.store import FeedQuery
from scout.testing import TODAY
from tests.test_feed_pipeline import pipeline  # noqa: F401  (three feeds over four items)


@pytest.fixture
def client(pipeline):  # noqa: F811
    pipeline.process_feeds()
    pipeline.config.auth = "none"
    return TestClient(create_app(pipeline.config, pipeline.store))


def listing(client, **params):
    r = client.get("/opportunities", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def by_title(body):
    return {i["title"]: i for i in body["items"]}


class TestTheCombinedList:
    def test_each_item_appears_once_with_every_feed_that_keeps_it(self, client):
        body = listing(client)
        assert body["total"] == body["count"] == 4
        items = by_title(body)
        assert {m["feed"] for m in items["Quant ML Hybrid"]["feeds"]} == {"quant", "ml", "everything-eu"}
        assert {m["feed"] for m in items["Quant Trader"]["feeds"]} == {"quant", "everything-eu"}
        assert {m["feed"] for m in items["ML Researcher"]["feeds"]} == {"ml", "everything-eu"}

    def test_an_item_a_feed_dropped_is_not_credited_to_it(self, client):
        assert "quant" not in {m["feed"] for m in by_title(listing(client))["EU Only Analyst"]["feeds"]}   # a Georgian passport rules it out

    def test_the_score_is_the_best_of_the_feeds_and_the_list_is_ordered_by_it(self, client):
        body = listing(client)
        for i in body["items"]:
            assert i["score"] == max(m["score"] for m in i["feeds"])
        scores = [i["score"] for i in body["items"]]
        assert scores == sorted(scores, reverse=True)

    def test_the_most_favourable_verdict_wins_with_its_reasons(self, client):
        item = by_title(listing(client))["EU Only Analyst"]
        verdicts = {m["feed"]: m["verdict"] for m in item["feeds"]}
        assert item["eligibility"]["verdict"] == "eligible" and "eligible" in verdicts.values()
        best = next(m for m in item["feeds"] if m["verdict"] == "eligible")
        assert item["eligibility"]["reasons"] == best["reasons"]

    def test_each_membership_says_which_interest_let_it_in(self, client):
        quant = next(m for m in by_title(listing(client))["Quant Trader"]["feeds"] if m["feed"] == "quant")
        assert quant["match"] == "topic finance.quant"


class TestFilters:
    def test_by_feed(self, client):
        body = listing(client, feed="quant")
        assert set(by_title(body)) == {"Quant Trader", "Quant ML Hybrid"} and body["total"] == 2
        assert {m["feed"] for i in body["items"] for m in i["feeds"]} == {"quant"}       # only that feed's standing is shown

    def test_by_several_feeds(self, client):
        assert set(by_title(listing(client, feed=["quant", "ml"]))) == {"Quant Trader", "Quant ML Hybrid", "ML Researcher", "EU Only Analyst"}

    def test_an_unknown_feed_is_a_404(self, client):
        assert client.get("/opportunities", params={"feed": "ghost"}).status_code == 404

    def test_by_topic_kind_text_verdict_and_deadline(self, client):
        assert set(by_title(listing(client, topic="cs.ml"))) == {"ML Researcher", "Quant ML Hybrid", "EU Only Analyst"}
        assert listing(client, kind="job")["total"] == 0
        assert set(by_title(listing(client, q="Researcher"))) == {"ML Researcher"}
        assert set(by_title(listing(client, verdict="eligible"))) == {"EU Only Analyst"}      # the only one with a stated place
        assert set(by_title(listing(client, verdict=["eligible", "check_eligibility"]))) == set(by_title(listing(client)))
        assert listing(client, due_within=5)["total"] == 0 and listing(client, due_within=60)["total"] == 4

    def test_paging_and_total(self, client):
        page = listing(client, limit=3, offset=3)
        assert page["total"] == 4 and page["count"] == 1 and page["offset"] == 3
        first = {i["id"] for i in listing(client, limit=3)["items"]}
        assert not first & {i["id"] for i in page["items"]}

    @pytest.mark.parametrize("params", [{"limit": 0}, {"sort": "random"}, {"status": "lost"}])
    def test_bad_parameters(self, client, params):
        assert client.get("/opportunities", params=params).status_code == 422


class TestLabellingFromThePage:
    def test_a_label_goes_to_every_feed_that_keeps_the_item(self, client, pipeline):  # noqa: F811
        item = by_title(listing(client))["Quant ML Hybrid"]
        r = client.post(f"/opportunities/{item['id']}/label", json={"label": "saved"})
        assert r.status_code == 200 and sorted(r.json()["feeds"]) == ["everything-eu", "ml", "quant"] and r.json()["status"] == "saved"
        assert {m["status"] for m in by_title(listing(client))["Quant ML Hybrid"]["feeds"]} == {"saved"}
        assert {pipeline.store.get_feed_item(f, item["id"]).status for f in ("quant", "ml", "everything-eu")} == {"saved"}

    def test_dismissing_hides_the_item_everywhere_until_asked_for(self, client):
        item = by_title(listing(client))["ML Researcher"]
        client.post(f"/opportunities/{item['id']}/label", json={"label": "dismissed"})
        assert "ML Researcher" not in by_title(listing(client)) and listing(client)["total"] == 3
        assert "ML Researcher" in by_title(listing(client, everything=True))
        assert "ML Researcher" in by_title(listing(client, status="dismissed"))

    def test_applied_beats_saved_in_the_one_status_shown(self, client, pipeline):  # noqa: F811
        item = by_title(listing(client))["Quant Trader"]
        pipeline.store.add_label(item["id"], "saved", utcnow(), feed="quant")
        pipeline.store.add_label(item["id"], "applied", utcnow(), feed="everything-eu")
        assert by_title(listing(client))["Quant Trader"]["status"] == "applied"

    def test_an_up_vote_changes_nothing_but_is_recorded_per_feed(self, client, pipeline):  # noqa: F811
        item = by_title(listing(client))["Quant Trader"]
        assert client.post(f"/opportunities/{item['id']}/label", json={"label": "up"}).json()["status"] == "new"
        assert {l.feed for l in pipeline.store.labels(item["id"], feed="quant")} == {"quant"}
        assert pipeline.store.labels(item["id"], feed="ml") == []                    # ml does not keep it

    def test_an_item_no_feed_keeps_is_a_404(self, client):
        assert client.post("/opportunities/nope/label", json={"label": "saved"}).status_code == 404

    def test_a_label_must_be_known(self, client):
        item = next(iter(listing(client)["items"]))
        assert client.post(f"/opportunities/{item['id']}/label", json={"label": "love"}).status_code == 422


class TestWhoMayUseIt:
    def test_with_tokens_only_the_operator_sees_across_feeds(self, pipeline):  # noqa: F811
        pipeline.process_feeds()
        tokens = Tokens(pipeline.store)
        admin, feed = tokens.issue_admin(), tokens.issue_feed("quant")
        client = TestClient(create_app(pipeline.config, pipeline.store))
        get = lambda t: client.get("/opportunities", headers={"Authorization": f"Bearer {t}"} if t else {})
        assert get(None).status_code == 401 and get(feed).status_code == 403 and get(admin).status_code == 200
        post = lambda t: client.post("/opportunities/x/label", json={"label": "saved"}, headers={"Authorization": f"Bearer {t}"})
        assert post(feed).status_code == 403

    def test_healthz_needs_nothing_and_says_nothing_about_freshness(self, pipeline):  # noqa: F811
        client = TestClient(create_app(pipeline.config, pipeline.store))
        assert client.get("/healthz").json() == {"status": "ok"}
        assert client.get("/health").status_code == 503                      # never processed: stale, but alive


def test_the_store_view_agrees_with_the_api(pipeline):  # noqa: F811
    pipeline.process_feeds()
    found = pipeline.store.combined_view(FeedQuery(limit=50, today=TODAY))
    assert len(found) == pipeline.store.count_combined(FeedQuery(today=TODAY)) == 4
    assert all(c.feeds and c.score == max(m.score for m in c.feeds) for c in found)
