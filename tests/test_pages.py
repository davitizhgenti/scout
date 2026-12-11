"""The page: Digest and Profile, server-rendered with htmx. It shows text scraped from the web, so it must escape it,
load nothing from elsewhere, and accept changes only from itself."""

import hashlib
import re
from datetime import datetime, timezone

import pytest
import yaml
from fastapi.testclient import TestClient

from scout.core.api import create_app
from scout.core.feeds import Tokens
from scout.core.pipeline import Config
from scout.core.store import FeedItemRow
from scout.testing import make_item, write_project
from scout.web import pages

HX = {"HX-Request": "true"}
HTMX_SHA256 = "d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717"     # htmx.org 2.0.11, as published on npm


@pytest.fixture
def setup(tmp_path, store):
    config = Config.load(write_project(tmp_path), data_dir=tmp_path / "data")
    config.auth = "none"
    client = TestClient(create_app(config, store))
    items = [make_item(f"Role {n}", org=f"Org {n}", kind="internship", days=10 + n) for n in range(3)]
    evil = make_item('<script>alert(1)</script> Evil')
    evil.url = "javascript:alert(1)"
    items.append(evil)
    for i in items:
        i.first_seen = datetime(2026, 1, 1, tzinfo=timezone.utc)
    store.save_items(items)
    client.get("/feeds")                                                  # syncs the feeds into the store
    from scout.core.pipeline import Pipeline
    Pipeline(config, store, device="cpu").sync_feeds()
    store.save_feed_items("me", [FeedItemRow(i.id, "eligible", score=0.5, position=n + 1, slot="core")
                                 for n, i in enumerate(items)])
    return client, config, store, items


def test_the_list_shows_one_row_per_suggestion_and_escapes_scraped_text(setup):
    client, *_ = setup
    r = client.get("/suggestions")
    assert r.status_code == 200 and r.text.count('<tr class="row') == 4
    assert "<script>alert(1)</script>" not in r.text and "&lt;script&gt;" in r.text
    assert 'href="javascript' not in r.text


def test_every_page_loads_only_its_own_files(setup):
    client, *_ = setup
    for path in ("/suggestions", "/profile", "/paths"):
        r = client.get(path)
        assert r.headers["content-security-policy"].startswith("default-src 'self'")
        assert not re.search(r'<(script|link|img|iframe)[^>]+(src|href)="https?://', r.text)
        assert not re.search(r"\son[a-z]+=", r.text) and "<style" not in r.text and " style=" not in r.text


def test_a_row_opens_its_detail_and_a_label_updates_row_and_pane(setup):
    client, _, store, items = setup
    pane = client.get(f"/suggestions/me/{items[0].id}")
    assert pane.status_code == 200 and "Role 0" in pane.text and "Not for me" in pane.text and "Seen in" in pane.text
    r = client.post(f"/ui/label/me/{items[0].id}/saved", headers=HX)
    assert r.status_code == 200 and "answered" in r.text and 'hx-swap-oob="innerHTML"' in r.text and "Undo (saved)" in r.text
    assert store.get_feed_item("me", items[0].id).status == "saved"
    undone = client.post(f"/ui/label/me/{items[0].id}/new", headers=HX)
    assert "Undo (" not in undone.text and store.get_feed_item("me", items[0].id).status == "new"


def test_a_change_without_the_page_header_is_refused(setup):
    client, _, store, items = setup
    assert client.post(f"/ui/label/me/{items[0].id}/saved").status_code == 403
    assert store.labels(feed="me") == []


def test_filters_narrow_the_rows_and_pages_continue(setup):
    client, _, store, items = setup
    by_kind = client.get("/suggestions/rows", params={"kind": "internship"}).text
    assert by_kind.count('<tr class="row') == 3 and "Evil" not in by_kind and "caught up" in by_kind
    assert client.get("/suggestions/rows", params={"q": "Role 1"}).text.count('<tr class="row') == 1
    assert "Role 0" not in client.get("/suggestions/rows", params={"status": "saved"}).text
    for n in range(60):
        item = make_item(f"Extra {n}", org=f"x{n}", kind="job")
        store.save_items([item])
        store.save_feed_items("me", [FeedItemRow(item.id, "eligible", score=0.5, position=10 + n)])
    first = client.get("/suggestions/rows").text
    assert first.count('<tr class="row') == 50 and "Show 50 more" in first
    more = client.get("/suggestions/rows", params={"offset": 50}).text
    assert more.count('<tr class="row') == 14 and "caught up" in more


def test_the_list_ends_above_a_score_floor_and_can_show_everything(setup):
    client, _, store, items = setup
    low = make_item("Weak match", org="Nobody")
    store.save_items([low])
    store.save_feed_items("me", [FeedItemRow(low.id, "eligible", score=0.1, position=99)])
    page = client.get("/suggestions/rows").text
    assert "Weak match" not in page and "Show everything" in page
    assert "Weak match" in client.get("/suggestions/rows", params={"everything": "1"}).text


def test_new_suggestions_are_announced_without_moving_the_list(setup):
    client, _, store, _ = setup
    first = client.get("/suggestions/new", params={"since": "2999-01-01T00:00:00Z"}).text
    assert "new since" not in first and "every 30s" in first
    assert "4 new since you opened this" in client.get("/suggestions/new", params={"since": "2000-01-01T00:00:00Z"}).text


def test_what_the_page_shows_is_logged_once_a_day_and_the_ranker_can_learn_from_it(setup):
    client, _, store, items = setup
    client.get("/suggestions")
    client.get("/suggestions")                                          # a reload is not seeing it afresh
    assert store._query("SELECT count(*) FROM impressions WHERE feed = 'me'")[0][0] == 4


def test_goals_are_edited_into_the_personal_profile(setup):
    client, config, *_ = setup
    r = client.post("/ui/profile/me/goals", headers=HX, data={"id": "quant", "title": "A quant internship",
                                                              "kinds": ["internship"], "keywords": "market making, options",
                                                              "weight": "2"})
    assert r.status_code == 200 and r.headers["HX-Redirect"] == "/profile?profile=me"
    saved = yaml.safe_load((config.personal_dir / "profiles" / "me.yaml").read_text())
    assert saved["goals"] == [{"id": "quant", "title": "A quant internship", "kinds": ["internship"],
                               "keywords": ["market making", "options"], "weight": 2.0}]
    assert "A quant internship" in client.get("/profile").text
    client.post("/ui/profile/me/goals/quant/delete", headers=HX)
    assert yaml.safe_load((config.personal_dir / "profiles" / "me.yaml").read_text()).get("goals") is None


def test_an_invalid_goal_is_refused_with_the_reason(setup):
    client, config, *_ = setup
    r = client.post("/ui/profile/me/goals", headers=HX, data={"id": "Bad Id", "kinds": ["internship"]})
    assert r.status_code == 422 and "lowercase" in r.json()["detail"]
    assert not (config.personal_dir / "profiles" / "me.yaml").exists()


def test_delivery_preferences_are_saved(setup):
    client, config, *_ = setup
    client.post("/ui/profile/me/digest", headers=HX, data={"size": "8", "cadence": "daily", "stretch": "2", "explore": "1"})
    saved = yaml.safe_load((config.personal_dir / "profiles" / "me.yaml").read_text())
    assert saved["digest"] == {"size": 8, "cadence": "daily", "stretch": 2, "explore": 1}


def test_the_monthly_question_is_asked_once_a_month(setup):
    client, _, store, _ = setup
    assert "Did Scout help you" in client.get("/suggestions").text
    client.post("/ui/checkin", headers=HX, data={"profile": "me", "answer": "yes"})
    assert "Did Scout help you" not in client.get("/suggestions").text and store.checkins("profile:me")[0]["answer"] == "yes"


def test_with_tokens_the_page_needs_the_operator_cookie(tmp_path, store):
    config = Config.load(write_project(tmp_path), data_dir=tmp_path / "data")
    client = TestClient(create_app(config, store))
    client.get("/feeds")
    from scout.core.pipeline import Pipeline
    Pipeline(config, store, device="cpu").sync_feeds()
    assert "Sign in" in client.get("/suggestions").text
    assert client.post("/ui/checkin", headers=HX, data={"profile": "me", "answer": "yes"}).status_code == 401
    admin = Tokens(store).issue_admin()
    assert client.get(f"/login?token={Tokens(store).issue_feed('me')}", follow_redirects=False).status_code == 401
    r = client.get(f"/login?token={admin}", follow_redirects=False)
    assert r.status_code == 303 and "httponly" in r.headers["set-cookie"].lower() and "samesite=strict" in r.headers["set-cookie"].lower()
    assert "Sign in" not in client.get("/suggestions").text


def test_it_installs_as_an_app(setup):
    client, *_ = setup
    manifest = client.get("/manifest.webmanifest").json()
    assert manifest["start_url"] == "/suggestions" and manifest["display"] == "standalone"
    for icon in manifest["icons"]:
        assert client.get(icon["src"]).status_code == 200
    assert "serviceWorker" in client.get("/static/app.js").text and client.get("/sw.js").status_code == 200


def test_the_vendored_htmx_is_the_published_one():
    assert hashlib.sha256((pages.STATIC / pages.HTMX).read_bytes()).hexdigest() == HTMX_SHA256


def test_pages_are_not_part_of_the_data_api(setup):
    client, *_ = setup
    paths = client.get("/openapi.json").json()["paths"]
    assert not any(p in paths for p in ("/", "/suggestions", "/profile", "/login")) and not any(p.startswith("/ui/") for p in paths)
    assert client.get("/", follow_redirects=False).headers["location"] == "/suggestions"


def test_the_paths_screen_shows_each_goals_paths_and_follows_one(setup):
    from datetime import date, timedelta
    client, config, store, items = setup
    (config.playbooks_dir).mkdir(parents=True, exist_ok=True)
    (config.playbooks_dir / "intern.yaml").write_text(
        "title: Internship\nsteps:\n  - {id: apply, title: The internship, kinds: [internship], window: [-6, 0]}\n")
    target = (date.today() + timedelta(days=60)).isoformat()
    client.post("/ui/profile/me/goals", headers=HX, data={"id": "intern", "title": "An internship", "kinds": ["internship"],
                                                          "target_date": target, "playbook": "intern"})
    page = client.get("/paths").text
    assert "An internship" in page and "Follow this path" in page and "Role 0" in page
    steps = re.search(r'name="steps" value="([^"]+)"', page).group(1).replace("&#34;", '"')
    r = client.post("/ui/paths/me/intern/follow", headers=HX, data={"steps": steps})
    assert r.headers["HX-Redirect"] == "/paths?profile=me"
    assert "Stop following this path" in client.get("/paths").text


def test_the_three_lists_are_tabs_and_saved_shows_what_you_track(setup):
    client, _, store, items = setup
    page = client.get("/suggestions").text
    assert all(f'view={v}' in page for v in ("suggested", "all", "saved")) and 'aria-current="page">Suggested' in page
    assert "Role 0" not in client.get("/suggestions/rows", params={"view": "saved"}).text
    client.post(f"/ui/label/me/{items[0].id}/saved?view=suggested", headers=HX)
    saved = client.get("/suggestions/rows", params={"view": "saved"}).text
    assert "Role 0" in saved and "saved" in saved and "in 10 d" in saved
    assert "Role 0" in client.get("/suggestions/rows", params={"view": "all"}).text
    assert 'aria-current="page">Saved' in client.get("/suggestions", params={"view": "saved"}).text


def test_train_asks_about_one_suggestion_at_a_time_and_an_answer_goes_to_saved_or_hides(setup):
    client, _, store, items = setup
    page = client.get("/train")
    assert page.status_code == 200 and "Interested" in page.text and "Not interested" in page.text
    assert page.text.count('class="tcard"') >= 1 and "<script>alert(1)</script>" not in page.text
    shown = store._query("SELECT count(*) FROM impressions WHERE slot = 'train'")[0][0]
    assert shown == page.text.count('class="tcard"')                       # what it served is logged
    client.post(f"/ui/label/me/{items[1].id}/saved", headers=HX)           # swipe right
    client.post(f"/ui/label/me/{items[2].id}/dismissed", headers=HX)       # swipe left
    assert "Role 1" in client.get("/suggestions/rows", params={"view": "saved"}).text
    assert "Role 2" not in client.get("/suggestions/rows", params={"view": "all"}).text


def test_train_serves_more_until_nothing_is_left(setup):
    client, *_ = setup
    first = client.get("/train/cards").text
    assert 'class="tcard"' in first
    for _ in range(5):
        client.get("/train/cards")
    last = client.get("/train/cards").text
    assert 'class="tcard"' not in last and "data-end" in last

