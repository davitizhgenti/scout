"""The feed layer of the store: feeds, per-feed items, per-feed labels, revisions."""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from opp.core.store import DROPPED, MIGRATIONS, FeedItemRow, FeedQuery, Store
from opp.testing import make_item

T0 = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)


def save(store, *items):
    for i in items:
        i.first_seen = i.last_seen = T0
        i.sightings = [{"source": i.source, "url": i.url, "seen_at": T0}]
    store.save_items(items)
    return items


@pytest.fixture
def two_feeds(store):
    store.upsert_feed("a", "Feed A", {"x": 1}, "h1")
    store.upsert_feed("b", "Feed B", {"x": 2}, "h2")
    return store


def test_migration_4_keeps_labels_as_legacy_and_numbers_items(tmp_path):
    path = tmp_path / "v3.db"
    db = sqlite3.connect(path)
    for script in MIGRATIONS[:3]:
        db.executescript(script)
    db.execute("PRAGMA user_version = 3")
    db.executescript("""
        INSERT INTO items (id, url, title, source) VALUES ('a', 'https://x/a', 'A', 's'), ('b', 'https://x/b', 'B', 's');
        INSERT INTO labels (item_id, label, at) VALUES ('a', 'up', '2026-01-01T00:00:00Z');
    """)
    db.commit(); db.close()
    s = Store(path)
    assert s._query("PRAGMA user_version")[0][0] == len(MIGRATIONS)
    assert [(lab.item_id, lab.label, lab.feed) for lab in s.labels()] == [("a", "up", "")]      # feed '' = before feeds
    assert [i.id for i in s.items_since(0)] == ["a", "b"] and s.max_rev() == 2
    s.upsert_feed("me", "Me", {}, "h")
    assert s.adopt_legacy_labels("me") == 1
    assert [lab.item_id for lab in s.labels(feed="me")] == ["a"] and s.labels() == []


def test_feeds_keep_their_token_and_cursor_when_the_definition_changes(store):
    f = store.upsert_feed("a", "A", {"v": 1}, "h1", now=T0)
    store.set_feed_token_hash("a", "tokenhash")
    store.set_feed_cursor("a", 41, "h1")
    g = store.upsert_feed("a", "A renamed", {"v": 2}, "h2", now=T0 + timedelta(days=1))
    assert (g.title, g.definition, g.definition_hash) == ("A renamed", {"v": 2}, "h2")
    assert (g.token_hash, g.cursor, g.processed_hash, g.created) == ("tokenhash", 41, "h1", f.created)
    assert store.feed_for_token_hash("tokenhash") == "a" and store.feed_for_token_hash("nope") is None
    with pytest.raises(KeyError):
        store.set_feed_token_hash("ghost", "x")


def test_tokens_are_unique_to_a_feed(two_feeds):
    two_feeds.set_feed_token_hash("a", "same")
    with pytest.raises(sqlite3.IntegrityError):
        two_feeds.set_feed_token_hash("b", "same")


def test_revisions_let_a_feed_ask_what_changed(store):
    a, b = save(store, make_item("A"), make_item("B"))
    mark = store.max_rev()
    save(store, make_item("C"))
    save(store, make_item("A", description="updated"))                  # a changed item gets a new revision
    assert [i.title for i in store.items_since(mark)] == ["C", "A"] and store.max_rev() == mark + 2
    assert store.items_since(store.max_rev()) == []


def test_topics_are_stored_on_the_shared_item(store):
    item = make_item("Quant intern")
    item.topics = ["finance.quant", "math.statistics"]
    save(store, item)
    assert store.get_item(item.id).topics == ["finance.quant", "math.statistics"]


def test_a_feed_view_overlays_the_feeds_decisions(two_feeds):
    item, = save(two_feeds, make_item("Trader", tags=["quant"], eligibility={"citizenship": "EU"}))
    two_feeds.save_feed_items("a", [FeedItemRow(item.id, "needs_visa", ["onsite in NL"], ["needs_visa", "for_you"], 0.7,
                                                {"relevance": 0.3}, True)])
    v = two_feeds.get_feed_item("a", item.id)
    assert (v.score, v.why, v.explore, v.status) == (0.7, {"relevance": 0.3}, True, "new")
    assert v.tags == ["quant", "needs_visa", "for_you"]                    # the source's tags, then the feed's
    assert v.eligibility == {"citizenship": "EU", "verdict": "needs_visa", "reasons": ["onsite in NL"]}
    assert two_feeds.get_feed_item("b", item.id) is None                   # feed b never saw it
    assert two_feeds.get_item(item.id).tags == ["quant"] and two_feeds.get_item(item.id).eligibility == {"citizenship": "EU"}


def test_two_feeds_judge_the_same_item_differently(two_feeds):
    item, = save(two_feeds, make_item("Intern in Berlin"))
    two_feeds.save_feed_items("a", [FeedItemRow(item.id, "eligible", [], ["eligible"], 0.9)])
    two_feeds.save_feed_items("b", [FeedItemRow(item.id, "needs_visa", ["needs a permit"], ["needs_visa"], 0.2)])
    a, b = two_feeds.get_feed_item("a", item.id), two_feeds.get_feed_item("b", item.id)
    assert (a.eligibility["verdict"], a.score) == ("eligible", 0.9) and (b.eligibility["verdict"], b.score) == ("needs_visa", 0.2)


def test_labels_belong_to_one_feed(two_feeds):
    item, = save(two_feeds, make_item("Role"))
    for f in ("a", "b"):
        two_feeds.save_feed_items(f, [FeedItemRow(item.id, "eligible", [], [], 0.5)])
    two_feeds.add_label(item.id, "dismissed", feed="a")
    two_feeds.add_label(item.id, "up", feed="b")
    assert two_feeds.get_feed_item("a", item.id).status == "dismissed" and two_feeds.get_feed_item("b", item.id).status == "new"
    assert [lab.label for lab in two_feeds.labels(feed="a")] == ["dismissed"]
    assert [lab.label for lab in two_feeds.labels(feed="b")] == ["up"] and two_feeds.labels() == []
    assert set(two_feeds.latest_labels("a")) == {item.id}
    assert [i.id for i in two_feeds.feed_view("a", FeedQuery())] == []      # dismissed: hidden in a ...
    assert [i.id for i in two_feeds.feed_view("b", FeedQuery())] == [item.id]   # ... shown in b


def test_status_survives_rescoring_and_rebuilds(two_feeds):
    item, = save(two_feeds, make_item("Role"))
    two_feeds.save_feed_items("a", [FeedItemRow(item.id, "eligible", [], [], 0.5)])
    two_feeds.add_label(item.id, "applied", feed="a")
    two_feeds.save_feed_items("a", [FeedItemRow(item.id, "eligible", [], [], 0.9)])          # rescored
    assert (two_feeds.get_feed_item("a", item.id).status, two_feeds.get_feed_item("a", item.id).score) == ("applied", 0.9)
    two_feeds.clear_feed_items("a")                                                         # rebuilt from nothing
    two_feeds.save_feed_items("a", [FeedItemRow(item.id, "eligible", [], [], 0.5)])
    assert two_feeds.get_feed_item("a", item.id).status == "applied"                         # restored from the label


def test_dropped_items_are_hidden_but_explainable(two_feeds):
    kept, dropped = save(two_feeds, make_item("Kept"), make_item("Dropped"))
    two_feeds.save_feed_items("a", [FeedItemRow(kept.id, "eligible", [], [], 0.5),
                                    FeedItemRow(dropped.id, DROPPED, ["level: PhD only"], [], None)])
    assert [i.title for i in two_feeds.feed_view("a", FeedQuery(everything=True))] == ["Kept"]
    assert two_feeds.get_feed_item("a", dropped.id) is None
    shown = two_feeds.get_feed_item("a", dropped.id, include_dropped=True)
    assert shown.title == "Dropped" and "verdict" not in shown.eligibility        # fetchable on request, without a verdict
    row = two_feeds.feed_item_row("a", dropped.id)
    assert row.dropped and row.reasons == ["level: PhD only"]
    assert two_feeds.feed_item_counts("a") == {"eligible": 1, DROPPED: 1}


class TestFeedQueries:
    @pytest.fixture
    def populated(self, two_feeds):
        items = save(two_feeds,
                     make_item("Quant Intern", kind="internship", days=5, tags=["greenhouse"], source="greenhouse:imc"),
                     make_item("ML Summer School", kind="summer_school", days=40, source="eurodesk"),
                     make_item("Volunteering abroad", kind="exchange", source="eurodesk"),
                     make_item("Old call", kind="scholarship", days=-3))
        items[0].topics, items[1].topics, items[2].topics = ["finance.quant"], ["cs.ml"], ["impact.volunteering"]
        two_feeds.save_items(items)
        two_feeds.save_feed_items("a", [FeedItemRow(items[0].id, "needs_visa", [], ["needs_visa"], 0.9),
                                        FeedItemRow(items[1].id, "eligible", [], ["eligible", "for_you"], 0.6),
                                        FeedItemRow(items[2].id, "eligible", [], ["eligible"], 0.3),
                                        FeedItemRow(items[3].id, "eligible", [], ["eligible"], 0.95)])
        return two_feeds

    def titles(self, store, **kw):
        return [i.title for i in store.feed_view("a", FeedQuery(**kw))]

    def test_default_hides_expired_and_orders_by_score(self, populated):
        assert self.titles(populated) == ["Quant Intern", "ML Summer School", "Volunteering abroad"]
        assert "Old call" in self.titles(populated, everything=True)

    def test_filters(self, populated):
        assert self.titles(populated, kinds=["exchange"]) == ["Volunteering abroad"]
        assert self.titles(populated, min_score=0.5) == ["Quant Intern", "ML Summer School"]
        assert self.titles(populated, due_within=10) == ["Quant Intern"]
        assert self.titles(populated, q="volunteering") == ["Volunteering abroad"]
        assert self.titles(populated, source="eurodesk") == ["ML Summer School", "Volunteering abroad"]
        assert self.titles(populated, source="greenhouse") == ["Quant Intern"]
        assert self.titles(populated, limit=1, offset=1) == ["ML Summer School"]

    def test_tags_match_the_sources_and_the_feeds_tags(self, populated):
        assert self.titles(populated, tags=["greenhouse"]) == ["Quant Intern"]        # a source tag
        assert self.titles(populated, tags=["for_you"]) == ["ML Summer School"]       # a feed tag
        assert self.titles(populated, not_tags=["eligible"]) == ["Quant Intern"]
        assert self.titles(populated, not_tags=["greenhouse", "for_you"]) == ["Volunteering abroad"]

    def test_topics_cover_everything_below_them(self, populated):
        assert self.titles(populated, topics=["finance"]) == ["Quant Intern"]
        assert self.titles(populated, topics=["finance.quant", "cs"]) == ["Quant Intern", "ML Summer School"]
        assert self.titles(populated, topics=["fin"]) == []                            # not a prefix match on letters

    def test_counts_match_and_ignore_paging(self, populated):
        assert populated.count_feed_view("a", FeedQuery(limit=1)) == 3
        assert populated.count_feed_view("b", FeedQuery()) == 0

    def test_the_pool_for_rescoring_excludes_dismissed_and_expired(self, populated):
        populated.add_label(populated.feed_view("a", FeedQuery(kinds=["exchange"]))[0].id, "dismissed", feed="a")
        assert sorted(i.title for i in populated.active_feed_items("a")) == ["ML Summer School", "Quant Intern"]


def test_pruning_removes_feeds_and_their_items_but_keeps_labels(two_feeds):
    item, = save(two_feeds, make_item("Role"))
    two_feeds.save_feed_items("b", [FeedItemRow(item.id, "eligible", [], [], 0.5)])
    two_feeds.add_label(item.id, "up", feed="b")
    assert two_feeds.prune_feeds(["a"]) == ["b"]
    assert [f.name for f in two_feeds.list_feeds()] == ["a"] and two_feeds.get_feed_item("b", item.id) is None
    assert [lab.label for lab in two_feeds.labels(feed="b")] == ["up"]


def test_rebuilding_the_corpus_resets_every_feed(two_feeds):
    item, = save(two_feeds, make_item("Role"))
    two_feeds.save_feed_items("a", [FeedItemRow(item.id, "eligible", [], [], 0.5)])
    two_feeds.set_feed_cursor("a", 7, "h1")
    two_feeds.reset_items()
    assert two_feeds.get_feed("a").cursor == 0 and two_feeds.get_feed("a").processed_hash == ""
    assert two_feeds.feed_item_counts("a") == {}


class TestStoredFeedDefinitions:
    """Feeds and profiles made in the web page live in the database."""

    def test_save_list_and_delete(self, store):
        assert store.list_feed_defs("feed") == {} and store.feeds_version() == 0
        store.save_feed_def("feed", "mine", {"title": "Mine"})
        store.save_feed_def("profile", "me", {"title": "Me"})
        assert store.list_feed_defs("feed") == {"mine": {"title": "Mine"}} and store.list_feed_defs("profile") == {"me": {"title": "Me"}}
        store.save_feed_def("feed", "mine", {"title": "Renamed"})
        assert store.list_feed_defs("feed")["mine"] == {"title": "Renamed"}
        assert store.delete_feed_def("feed", "mine") and not store.delete_feed_def("feed", "mine")
        assert store.list_feed_defs("feed") == {}

    def test_every_change_bumps_the_version_but_a_missing_delete_does_not(self, store):
        store.save_feed_def("feed", "a", {})
        store.save_feed_def("feed", "a", {"title": "x"})
        assert store.feeds_version() == 2
        store.delete_feed_def("feed", "ghost")
        assert store.feeds_version() == 2
        store.delete_feed_def("feed", "a")
        assert store.feeds_version() == 3

    def test_a_feed_and_a_profile_may_share_a_name(self, store):
        store.save_feed_def("feed", "x", {"title": "feed"})
        store.save_feed_def("profile", "x", {"title": "profile"})
        assert store.list_feed_defs("feed")["x"]["title"] == "feed" and store.list_feed_defs("profile")["x"]["title"] == "profile"

    def test_only_feed_and_profile_are_kinds(self, store):
        with pytest.raises(Exception):
            store.save_feed_def("other", "x", {})
