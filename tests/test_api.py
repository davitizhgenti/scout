from datetime import datetime, timedelta, timezone

import feedparser
import pytest
from fastapi.testclient import TestClient

from scout.testing import PIPELINE_YAML, make_http, make_item, write_project

FEED = "/feeds/me/items"           # the test project's one feed
from scout.core import registry
from scout.core.api import create_app
from scout.core.pipeline import Config, Pipeline
from scout.core.store import FeedItemRow


@pytest.fixture
def setup(tmp_path, fake_sources, store):
    config = Config.load(write_project(tmp_path, "auth: none\n" + PIPELINE_YAML), data_dir=tmp_path / "data")
    pipeline = Pipeline(config, store, http=make_http(fake_sources), device="cpu")
    return TestClient(create_app(config, store)), pipeline, store


@pytest.fixture
def client(setup):
    client, pipeline, _ = setup
    for name in pipeline.sources:
        pipeline.collect(name)
    pipeline.process()
    return client


def test_feed_json_shape(client):
    body = client.get(FEED).json()
    assert body["count"] == len(body["items"]) > 0
    item = body["items"][0]
    assert set(item) >= {"id", "title", "org", "kind", "url", "deadline", "location", "remote", "tags",
                         "score", "why", "explore", "serves", "position", "slot", "sources", "status", "first_seen"}
    assert "features" not in item["why"]
    assert item["eligibility"]["verdict"] in ("eligible", "needs_visa", "check_eligibility")
    assert item["eligibility"]["reasons"]
    positions = [i["position"] for i in body["items"]]
    assert positions == sorted(positions) and positions[0] == 1          # the feed's composed order
    scores = [i["score"] for i in client.get(FEED, params={"sort": "score"}).json()["items"]]
    assert scores == sorted(scores, reverse=True)
    assert body["total"] >= body["count"] and body["offset"] == 0


def test_feed_filters(client):
    kinds = {i["kind"] for i in client.get(FEED, params={"kind": ["scholarship", "research"]}).json()["items"]}
    assert kinds and kinds <= {"scholarship", "research"}
    assert client.get(FEED, params={"limit": 1}).json()["count"] == 1
    assert client.get(FEED, params={"q": "trader"}).json()["items"][0]["title"] == "Quantitative Trader Intern 2027"
    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    assert client.get(FEED, params={"since": future}).json()["count"] == 0
    by_deadline = client.get(FEED, params={"sort": "deadline"}).json()["items"]
    deadlines = [i["deadline"] for i in by_deadline if i["deadline"]]
    assert deadlines == sorted(deadlines)


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 501}, {"sort": "random"}, {"status": "lost"},
                                    {"due_within": -1}])
def test_feed_rejects_bad_params(client, params):
    assert client.get(FEED, params=params).status_code == 422


def test_tag_filter(client):
    items = client.get(FEED, params={"tag": "eligible"}).json()["items"]
    assert items and all("eligible" in i["tags"] for i in items)
    rest = client.get(FEED, params={"not_tag": "eligible"}).json()["items"]
    assert not {i["id"] for i in items} & {i["id"] for i in rest}


def test_ics_and_atom(client):
    ics = client.get(FEED, params={"format": "ics"})
    assert ics.headers["content-type"].startswith("text/calendar")
    assert "BEGIN:VEVENT" in ics.text
    atom = client.get(FEED, params={"format": "atom"})
    assert atom.headers["content-type"].startswith("application/atom+xml")
    assert len(feedparser.parse(atom.text).entries) == client.get(FEED).json()["count"]


def test_unknown_format(client):
    response = client.get(FEED, params={"format": "pdf"})
    assert response.status_code == 400 and "atom" in response.json()["detail"]


def test_item_detail_and_labels(client):
    item_id = client.get(FEED, params={"q": "trader"}).json()["items"][0]["id"]
    detail = client.get(f"{FEED}/{item_id}").json()
    assert detail["sightings"][0]["source"] == "greenhouse:janestreet"
    assert "features" in detail["why"] and detail["description"]
    response = client.post(f"{FEED}/{item_id}/label", json={"label": "applied"})
    assert response.json() == {"id": item_id, "label": "applied", "status": "applied"}
    assert client.get(f"{FEED}/{item_id}").json()["labels"][0]["label"] == "applied"
    assert client.get(FEED, params={"status": "applied"}).json()["count"] == 1


def test_dismissed_items_leave_the_default_feed(client):
    item_id = client.get(FEED).json()["items"][0]["id"]
    client.post(f"{FEED}/{item_id}/label", json={"label": "dismissed"})
    assert item_id not in {i["id"] for i in client.get(FEED).json()["items"]}


def test_label_errors(client):
    assert client.post(f"{FEED}/nope/label", json={"label": "up"}).status_code == 404
    item_id = client.get(FEED).json()["items"][0]["id"]
    assert client.post(f"{FEED}/{item_id}/label", json={"label": "love"}).status_code == 422
    assert client.get(f"{FEED}/nope").status_code == 404


def test_ingest_then_process(setup):
    client, pipeline, store = setup
    response = client.post("/ingest", json=[
        {"url": "https://www.imc.com/prosperity", "title": "IMC Prosperity 4", "deadline": "2099-02-01",
         "description": "Algorithmic trading competition", "source": "watch:imc"},
        {"url": "https://citadel.example/students", "title": "Citadel Datathon"},
    ])
    assert response.status_code == 202 and response.json() == {"accepted": 2, "new": 2}
    assert client.post("/ingest", json={"url": "https://citadel.example/students",
                                        "title": "Citadel Datathon"}).json()["new"] == 0
    assert client.post("/ingest", json={"title": "no url"}).status_code == 422
    pipeline.process()
    items = {i["title"]: i for i in client.get(FEED).json()["items"]}
    assert items["IMC Prosperity 4"]["kind"] == "competition"
    assert items["IMC Prosperity 4"]["deadline"] == "2099-02-01"
    assert items["IMC Prosperity 4"]["sources"] == ["watch:imc"]


def test_the_feed_lists_in_its_composed_order(setup):
    client, pipeline, store = setup
    items = [make_item(f"Role {n}") for n in range(5)]
    store.save_items(items)
    pipeline.sync_feeds()
    places = {0: (1, "core"), 1: (2, "core"), 4: (3, "explore"), 2: (4, None), 3: (5, None)}
    store.save_feed_items("me", [FeedItemRow(i.id, "eligible", score=1 - n / 100, explore=places[n][1] == "explore",
                                             position=places[n][0], slot=places[n][1]) for n, i in enumerate(items)])
    body = client.get(FEED, params={"limit": 3}).json()
    assert [i["title"] for i in body["items"]] == ["Role 0", "Role 1", "Role 4"]
    assert body["items"][-1]["explore"] is True and body["items"][-1]["slot"] == "explore"


def test_a_digest_is_fixed_for_its_period_and_ends_when_answered(setup):
    client, pipeline, store = setup
    items = [make_item(f"Role {n}") for n in range(3)]
    store.save_items(items)
    pipeline.sync_feeds()
    store.save_feed_items("me", [FeedItemRow(i.id, "eligible", score=0.5, position=n + 1, slot="core")
                                 for n, i in enumerate(items)])
    first = client.get("/feeds/me/digest").json()
    assert [i["title"] for i in first["items"]] == ["Role 0", "Role 1", "Role 2"] and not first["done"]
    store.save_feed_items("me", [FeedItemRow(items[2].id, "eligible", score=0.9, position=1, slot="core")])
    assert client.get("/feeds/me/digest").json()["id"] == first["id"]                   # the same issue all period
    for item in first["items"]:
        client.post(f"{FEED}/{item['id']}/label", json={"label": "dismissed"})
    after = client.get("/feeds/me/digest").json()
    assert after["done"] and after["remaining"] == 0 and {i["label"] for i in after["items"]} == {"dismissed"}
    assert len(store.impressions(first["id"])) == 3


def test_health(setup):
    client, pipeline, store = setup
    response = client.get("/health")
    assert response.status_code == 503 and response.json()["status"] == "stale"
    pipeline.collect("greenhouse")
    pipeline.process()
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["items"] > 0
    assert body["sources"]["greenhouse"]["items"] == 2 and body["sources"]["greenhouse"]["last_count"] == 2
    assert body["sources"]["remotive"]["last_success"] is None
    assert body["jobs"]["process"]["ok"] is True
    assert body["feeds"]["me"]["scorer"]["live"] == "rules"


def test_health_flags_sources_that_return_nothing(setup, fake_sources):
    client, pipeline, store = setup
    fake_sources.routes["remotive.com/api/remote-jobs"] = {"jobs": []}
    for _ in range(3):
        pipeline.collect("remotive")
    assert client.get("/health").json()["sources"]["remotive"]["flagged"] is True


def test_openapi_docs(client):
    assert client.get("/docs").status_code == 200
    assert "/feeds/{feed}/items" in client.get("/openapi.json").json()["paths"]


# -- the details API ---------------------------------------------------------------------

def trader_id(client):
    return client.get(FEED, params={"q": "trader"}).json()["items"][0]["id"]


def test_item_detail_has_everything(client):
    d = client.get(f"{FEED}/{trader_id(client)}").json()
    assert d["title"] == "Quantitative Trader Intern 2027" and d["description"] and d["eligibility"]["verdict"]
    assert "features" in d["why"] and d["why"]["rules"]["fit"] >= 0 and d["has_embedding"] is False
    assert d["sources"] == ["greenhouse:janestreet"] and d["simhash"] and len(d["simhash"]) == 16
    sighting = d["sightings"][0]
    assert sighting["instance"] == "greenhouse" and sighting["source_info"]["title"] == "Greenhouse job boards"
    assert sighting["source_info"]["plugin"] == "greenhouse" and sighting["schema_version"] == 1
    rec = sighting["record"]                       # the native record, not the mapped item
    assert rec["board"] == "janestreet" and rec["id"] and rec["absolute_url"]


def test_items_are_paged_and_filtered_by_source(client):
    page1 = client.get(FEED, params={"limit": 2}).json()
    page2 = client.get(FEED, params={"limit": 2, "offset": 2}).json()
    assert page1["count"] == 2 and page1["total"] >= 4 and page1["offset"] == 0
    assert not {i["id"] for i in page1["items"]} & {i["id"] for i in page2["items"]}
    greenhouse = client.get(FEED, params={"source": "greenhouse"}).json()
    assert greenhouse["items"] and all(i["source"].startswith("greenhouse:") for i in greenhouse["items"])
    one = client.get(FEED, params={"source": "greenhouse:janestreet"}).json()
    assert one["total"] == greenhouse["total"]
    assert client.get(FEED, params={"source": "lever"}).json()["total"] == 0


def test_items_everything_includes_hidden_ones(client):
    first = client.get(FEED, params={"limit": 1}).json()["items"][0]["id"]
    client.post(f"{FEED}/{first}/label", json={"label": "dismissed"})
    visible = client.get(FEED, params={"limit": 500}).json()
    everything = client.get(FEED, params={"limit": 500, "everything": True}).json()
    assert first not in {i["id"] for i in visible["items"]} and first in {i["id"] for i in everything["items"]}
    assert everything["total"] == visible["total"] + 1


def test_items_newest_sort(client):
    ids = [i["id"] for i in client.get(FEED, params={"sort": "newest", "limit": 500}).json()["items"]]
    assert len(ids) == len(set(ids)) > 3


def test_sources_lists_every_source(client):
    body = client.get("/sources").json()
    names = {s["name"] for s in body["sources"]}
    assert {"greenhouse", "lever", "ashby", "himalayas", "sirop_search", "simplify_internships"} <= names
    assert {s["name"] for s in body["connectors"]} == {"json_api", "rss", "html_list", "mailbox", "curated_file", "push"}
    assert not names & {s["name"] for s in body["connectors"]}            # real sites and connectors are apart
    by_name = {s["name"]: s for s in body["sources"] + body["connectors"]}
    assert by_name["greenhouse"]["connector"] == "json_api" and by_name["greenhouse"]["category"] == "source"
    assert by_name["mailbox"]["aliases"] == ["imap"] and by_name["mailbox"]["category"] == "connector"
    assert by_name["greenhouse"]["configured"] == ["greenhouse"] and by_name["greenhouse"]["records"] >= 2
    assert by_name["lever"]["configured"] == [] and by_name["lever"]["records"] == 0
    assert by_name["sirop_search"]["requires_solver"] is True and by_name["mailbox"]["auth_ok"] is False
    assert body["items"] >= 4


def test_source_detail(client):
    d = client.get("/sources/greenhouse").json()
    assert d["manifest"]["homepage"].startswith("https://docs.greenhouse.io")
    assert "title" in d["record_schema"]["properties"] and d["params_schema"]["properties"]["boards"]
    table = {f["field"]: f for f in d["fields_table"]}
    assert table["title"]["fill_rate"] == 1.0 and table["title"]["description"] and table["title"]["required"]
    assert table["application_deadline"]["fill_rate"] == 0.0
    assert d["sample_size"] >= 2 and d["example_record"]["board"] == "janestreet"
    inst = d["instances"][0]
    assert inst["name"] == "greenhouse" and inst["records"] >= 2 and inst["last_count"] >= 2 and inst["flagged"] is False


def test_unconfigured_source_still_documents_its_data(client):
    d = client.get("/sources/lever").json()
    assert d["instances"] == [] and d["example_record"] is None and d["fields"] > 10
    assert all(f["fill_rate"] == 0.0 for f in d["fields_table"])


def test_generic_source_instances_use_their_own_names(client):
    d = client.get("/sources/json_api").json()
    assert [i["name"] for i in d["instances"]] == ["remotive"] and d["instances"][0]["records"] == 1
    assert client.get("/sources/json_api/records", params={"instance": "remotive"}).json()["total"] == 1


def test_source_records(client):
    body = client.get("/sources/greenhouse/records").json()
    assert body["total"] >= 2 and body["count"] == len(body["records"])
    r = body["records"][0]
    assert r["instance"] == "greenhouse" and r["item_source"].startswith("greenhouse:") and r["record"]["board"] == "janestreet"
    assert client.get("/sources/greenhouse/records", params={"q": "Trader"}).json()["total"] >= 1
    assert client.get("/sources/greenhouse/records", params={"limit": 1, "offset": 1}).json()["count"] == 1


def test_source_errors(client):
    assert client.get("/sources/nope").status_code == 404
    assert client.get("/sources/nope/records").status_code == 404
    assert client.get("/sources/greenhouse/records", params={"instance": "other"}).status_code == 404


def test_schema_publishes_the_whole_data_model(client):
    d = client.get("/schema").json()
    assert {"id", "title", "eligibility", "why", "sightings"} <= set(d["item"]["properties"])
    v = d["vocabularies"]
    assert "internship" in v["kinds"] and "needs_visa" in v["verdicts"] and "visa_support" in v["eligibility_keys"]
    assert "for_you" in v["derived_tags"] and "applied" in v["labels"]
    assert d["sources"]["greenhouse"]["record_schema"]["properties"]["application_deadline"]
    assert len(d["sources"]) >= 15


def test_every_stored_record_validates_against_its_sources_schema(client):
    """The contract between the raw log and the published schema: nothing stored may violate it."""
    checked = 0
    body = client.get("/sources").json()
    for source in body["sources"] + body["connectors"]:
        if not source["records"]:
            continue
        cls = registry.get("source", source["name"])
        for r in client.get(f"/sources/{source['name']}/records", params={"limit": 500}).json()["records"]:
            cls.Record.model_validate(r["record"])
            checked += 1
    assert checked >= 3


def test_ingest_records_appear_under_the_ingest_source(setup):
    client, pipeline, store = setup
    client.post("/ingest", json={"url": "https://www.imc.com/prosperity", "title": "IMC Prosperity 4", "source": "watch:imc"})
    pipeline.process()
    item = client.get(FEED, params={"source": "watch:imc"}).json()["items"][0]
    d = client.get(f"{FEED}/{item['id']}").json()
    assert d["sightings"][0]["instance"] == "ingest" and d["sightings"][0]["record"]["title"] == "IMC Prosperity 4"
    assert client.get("/sources/push").json()["instances"][0]["records"] == 1
    assert client.get("/sources/ingest").json()["name"] == "push"          # the old name still resolves


def test_items_without_a_url_find_their_own_native_record(client):
    """recurring.yaml has entries with no URL; each must show its own record, not another's."""
    entries = client.get(FEED, params={"source": "recurring", "limit": 50}).json()["items"]
    urlless = [e for e in entries if not e["url"]]
    assert len(urlless) >= 2
    for e in urlless:
        d = client.get(f"{FEED}/{e['id']}").json()
        assert d["sightings"][0]["record"]["title"] == e["title"]
    assert client.get("/sources/curated_file").json()["instances"][0]["records"] == len(entries)
    assert client.get("/sources/recurring").json()["name"] == "curated_file"


def test_plugins_lists_the_reusable_parts(client):
    body = client.get("/plugins").json()
    assert set(body) == {"connectors", "stages", "formats"}
    connectors = {c["name"]: c for c in body["connectors"]}
    assert "greenhouse" in connectors["json_api"]["used_by"] and connectors["json_api"]["provides"] == ["JsonReader"]
    assert connectors["curated_file"]["configured"] == ["recurring"]          # `use: recurring` via the alias
    stages = {s["name"]: s for s in body["stages"]}
    assert stages["extract"]["writes"] == ["deadline", "starts", "level", "eligibility"] and stages["extract"]["enabled"]
    assert stages["embed"]["enabled"] is False and stages["rank"]["learns"] is True
    assert {f["name"]: f["enabled"] for f in body["formats"]} == {"atom": True, "ics": True}
    assert list(client.get("/plugins", params={"kind": "stages"}).json()) == ["stages"]


def test_other_web_pages_cannot_read_the_api(client):
    response = client.get("/sources", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers


def test_the_openapi_spec_documents_everything(client):
    """/docs and docs/api.md are generated from this spec: nothing may be undescribed."""
    spec = client.get("/openapi.json").json()
    problems = []
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            problems += [f"{method} {path}: parameter {p['name']}" for p in op.get("parameters", []) if not p.get("description")]
            if not op.get("summary") and not op.get("description"):
                problems.append(f"{method} {path}: no description")
            if not op.get("tags"):
                problems.append(f"{method} {path}: no tag")
    for name, schema in spec["components"]["schemas"].items():
        if name in ("HTTPValidationError", "ValidationError"):
            continue
        problems += [f"{name}.{prop}" for prop, p in schema.get("properties", {}).items()
                     if not p.get("description") and "$ref" not in p and "allOf" not in p]
    assert not problems, "\n".join(problems)
