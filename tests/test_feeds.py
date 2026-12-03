"""Feed and profile definitions: loading, validation, parameter merging, syncing, tokens."""

from pathlib import Path

import pytest
import yaml

from opp.core.domains import DomainTree
from opp.core.feeds import FeedError, FeedSet, Principal, Tokens, hash_token, new_token, sync
from opp.testing import REPO

SOURCES = {"greenhouse": ["finance", "cs"], "eurodesk": ["impact.youth", "education"], "recurring": []}
ALIASES = {"greenhouse": "greenhouse", "eurodesk": "eurodesk", "recurring": "curated_file"}


@pytest.fixture
def tree():
    return DomainTree.load(REPO / "config" / "domains.yaml")


@pytest.fixture
def dirs(tmp_path):
    (tmp_path / "feeds").mkdir()
    (tmp_path / "profiles").mkdir()
    return tmp_path / "feeds", tmp_path / "profiles"


def write(directory: Path, name: str, data: dict | str):
    (directory / f"{name}.yaml").write_text(data if isinstance(data, str) else yaml.safe_dump(data))


def load(dirs, tree, base=REPO):
    return FeedSet.load(dirs[0], dirs[1], base=base, source_domains=SOURCES, source_aliases=ALIASES, tree=tree)


def test_a_feed_and_its_profile_load(dirs, tree):
    write(dirs[1], "ana", {"title": "Ana", "eligibility": {"citizenship": "GE", "year_of_study": 3}})
    write(dirs[0], "quant", {"title": "Quant", "profile": "ana", "kinds": ["internship"],
                             "interests": {"description": "Trading internships.", "topics": ["finance.quant"],
                                           "keywords": {"A": ["market making"], "negative": ["sales"]}, "orgs": ["IMC"]}})
    feeds = load(dirs, tree)
    feed = feeds.get("quant")
    assert len(feeds) == 1 and feed.profile_name == "ana" and feed.profile.title == "Ana" and feed.title == "Quant"
    ctx = feed.context()
    assert (ctx.name, ctx.topics, ctx.kinds, ctx.orgs, ctx.has_profile) == ("quant", ("finance.quant",), ("internship",), ("IMC",), True)
    assert ctx.keywords == {"A": ("market making",), "negative": ("sales",)} and ctx.has_interests


def test_a_feed_without_a_profile_has_none(dirs, tree):
    write(dirs[0], "open", {"title": "Open", "interests": {"topics": ["impact"]}})
    feed = load(dirs, tree).get("open")
    assert feed.profile is None and feed.context().has_profile is False and feed.stage_overrides("eligibility") == {}


def test_an_empty_feed_is_valid_and_has_no_interests(dirs, tree):
    write(dirs[0], "everything", "")
    ctx = load(dirs, tree).get("everything").context()
    assert not ctx.has_interests and ctx.source_names is None and ctx.kinds == ()


def test_description_can_come_from_a_file(dirs, tree, tmp_path):
    (tmp_path / "me.md").write_text("I like options.")
    write(dirs[0], "f", {"interests": {"description": "Intro.", "description_file": "me.md"}})
    assert load(dirs, tree, base=tmp_path).get("f").description == "Intro.\nI like options."
    write(dirs[0], "g", {"interests": {"description_file": "missing.md"}})
    with pytest.raises(FeedError, match="description_file"):
        load(dirs, tree, base=tmp_path)


@pytest.mark.parametrize("data, message", [
    ({"profile": "nobody"}, "profile 'nobody' does not exist"),
    ({"kinds": ["gig"]}, "unknown kinds"),
    ({"interests": {"topics": ["finanse"]}}, "unknown topics"),
    ({"sources": {"domains": ["nope"]}}, "unknown topics"),
    ({"sources": {"names": ["lever"]}}, "unknown sources"),
    ({"colour": "red"}, "colour"),
    ({"interests": {"keywords": {"Z": ["x"]}}}, "keywords"),
])
def test_mistakes_are_named(dirs, tree, data, message):
    write(dirs[0], "bad", data)
    with pytest.raises(FeedError, match=message) as exc:
        load(dirs, tree)
    assert "bad.yaml" in str(exc.value)


def test_every_problem_in_every_file_is_reported_at_once(dirs, tree):
    write(dirs[0], "one", {"kinds": ["gig"]})
    write(dirs[0], "two", {"profile": "nobody"})
    write(dirs[1], "broken", "eligibility: [not, a, mapping]")
    with pytest.raises(FeedError) as exc:
        load(dirs, tree)
    text = str(exc.value)
    assert "one.yaml" in text and "two.yaml" in text and "broken.yaml" in text


def test_bad_file_names_and_yaml(dirs, tree):
    write(dirs[0], "Bad Name", {})
    write(dirs[0], "ok", "key: [unclosed")
    with pytest.raises(FeedError) as exc:
        load(dirs, tree)
    assert "file name" in str(exc.value) and "invalid YAML" in str(exc.value)


def test_missing_directories_mean_no_feeds(tmp_path, tree):
    assert len(FeedSet.load(tmp_path / "a", tmp_path / "b", base=tmp_path, source_domains=SOURCES)) == 0


class TestStageParameters:
    def test_the_feed_beats_the_profile(self, dirs, tree):
        write(dirs[1], "ana", {"eligibility": {"citizenship": "GE", "year_of_study": 3, "drop_no_sponsorship": False},
                               "stages": {"eligibility": {"levels": ["bachelor"]}}})
        write(dirs[0], "f", {"profile": "ana", "eligibility": {"year_of_study": 4}, "ranking": {"explore": 5},
                             "matching": {"threshold": 0.4}, "stages": {"rank": {"top_k": 7}}})
        f = load(dirs, tree).get("f")
        assert f.stage_overrides("eligibility") == {"citizenship": "GE", "year_of_study": 4, "drop_no_sponsorship": False,
                                                     "levels": ["bachelor"]}
        assert f.stage_overrides("rank") == {"top_k": 7, "explore": 5} and f.stage_overrides("match") == {"threshold": 0.4}
        assert f.stage_overrides("anything_else") == {}

    def test_two_feeds_share_a_profile_without_sharing_overrides(self, dirs, tree):
        write(dirs[1], "ana", {"eligibility": {"citizenship": "GE"}})
        write(dirs[0], "a", {"profile": "ana", "eligibility": {"year_of_study": 2}})
        write(dirs[0], "b", {"profile": "ana"})
        feeds = load(dirs, tree)
        assert feeds.get("a").stage_overrides("eligibility")["year_of_study"] == 2
        assert "year_of_study" not in feeds.get("b").stage_overrides("eligibility")


class TestSourceSelection:
    def select(self, dirs, tree, **filt):
        write(dirs[0], "f", {"sources": filt})
        return load(dirs, tree).get("f").allowed_sources

    def test_everything_by_default(self, dirs, tree):
        assert self.select(dirs, tree) is None

    def test_by_name_or_by_the_plugin_behind_it(self, dirs, tree):
        assert self.select(dirs, tree, names=["greenhouse"]) == {"greenhouse"}
        assert self.select(dirs, tree, names=["curated_file"]) == {"recurring"}            # recurring runs curated_file

    def test_by_domain_in_either_direction(self, dirs, tree):
        assert self.select(dirs, tree, domains=["finance.quant"]) == {"greenhouse"}        # greenhouse says finance (broader)
        assert self.select(dirs, tree, domains=["impact"]) == {"eurodesk"}                 # eurodesk says impact.youth (narrower)
        assert self.select(dirs, tree, domains=["humanities"]) == frozenset()                # nothing covers it: no sources, not all

    def test_exclusions(self, dirs, tree):
        assert self.select(dirs, tree, exclude=["eurodesk"]) == {"greenhouse", "recurring"}
        assert self.select(dirs, tree, names=["greenhouse", "eurodesk"], exclude=["eurodesk"]) == {"greenhouse"}


class TestFingerprint:
    def feed(self, dirs, tree, feed=None, profile=None):
        write(dirs[1], "p", profile or {"eligibility": {"citizenship": "GE"}})
        write(dirs[0], "f", {"profile": "p", **(feed or {})})
        return load(dirs, tree).get("f")

    def test_changes_when_anything_that_decides_the_feed_changes(self, dirs, tree):
        base = self.feed(dirs, tree).fingerprint({"rank": {}})
        assert base == self.feed(dirs, tree).fingerprint({"rank": {}})                                  # stable
        assert base != self.feed(dirs, tree, {"kinds": ["job"]}).fingerprint({"rank": {}})              # the feed
        assert base != self.feed(dirs, tree, profile={"eligibility": {"citizenship": "BG"}}).fingerprint({"rank": {}})   # the profile
        assert base != self.feed(dirs, tree).fingerprint({"rank": {"explore": 9}})                      # a stage default in pipeline.yaml


class TestSync:
    def feeds(self, dirs, tree, *names):
        for n in names:
            write(dirs[0], n, {"title": n.upper()})
        return load(dirs, tree)

    def test_added_updated_and_removed(self, dirs, tree, store):
        feeds = self.feeds(dirs, tree, "a", "b")
        fp = {"a": "1", "b": "1"}
        assert sync(store, feeds, fp) == {"added": ["a", "b"], "updated": [], "removed": [], "adopted_labels": []}
        assert sync(store, feeds, {"a": "1", "b": "2"})["updated"] == ["b"]
        (dirs[0] / "b.yaml").unlink()
        result = sync(store, load(dirs, tree), {"a": "1"})
        assert result["removed"] == ["b"] and [f.name for f in store.list_feeds()] == ["a"]
        assert store.get_feed("a").title == "A" and store.get_feed("a").definition["title"] == "A"

    def test_labels_from_before_feeds_go_to_the_default_feed(self, dirs, tree, store):
        store.add_label("x", "up")
        feeds = self.feeds(dirs, tree, "a", "b")
        assert sync(store, feeds, {"a": "1", "b": "1"}, default_feed="b")["adopted_labels"] == ["b"]
        assert [lab.item_id for lab in store.labels(feed="b")] == ["x"] and store.labels(feed="a") == []
        assert sync(store, feeds, {"a": "1", "b": "1"}, default_feed="b")["adopted_labels"] == []     # only once

    def test_without_a_default_the_first_feed_adopts(self, dirs, tree, store):
        store.add_label("x", "up")
        assert sync(store, self.feeds(dirs, tree, "zed", "amy"), {"zed": "1", "amy": "1"})["adopted_labels"] == ["amy"]


class TestTokens:
    def test_tokens_identify_a_feed_and_are_stored_hashed(self, dirs, tree, store):
        feeds = TestSync().feeds(dirs, tree, "a", "b")
        sync(store, feeds, {"a": "1", "b": "1"})
        tokens = Tokens(store)
        ta, tb, admin = tokens.issue_feed("a"), tokens.issue_feed("b"), tokens.issue_admin()
        assert len({ta, tb, admin}) == 3 and all(t.startswith("opp_") and len(t) > 30 for t in (ta, tb, admin))
        assert tokens.resolve(ta) == Principal("feed", "a") and tokens.resolve(tb) == Principal("feed", "b")
        assert tokens.resolve(admin) == Principal("admin")
        assert store.get_feed("a").token_hash == hash_token(ta) != ta                            # only the hash is kept
        assert str(store.get_meta("admin_token_hash")) == hash_token(admin)

    def test_unknown_missing_and_replaced_tokens_do_not_resolve(self, dirs, tree, store):
        sync(store, TestSync().feeds(dirs, tree, "a"), {"a": "1"})
        tokens = Tokens(store)
        old = tokens.issue_feed("a")
        new = tokens.issue_feed("a")                       # issuing again replaces the old token
        assert tokens.resolve(old) is None and tokens.resolve(new) == Principal("feed", "a")
        assert tokens.resolve("opp_made_up") is None and tokens.resolve("") is None and tokens.resolve(None) is None

    def test_a_token_reads_only_its_own_feed(self):
        assert Principal("feed", "a").can_read("a") and not Principal("feed", "a").can_read("b")
        assert Principal("admin").can_read("anything")

    def test_tokens_are_random(self):
        assert len({new_token() for _ in range(50)}) == 50


class TestTheShippedSetup:
    """config/ in the repository is itself a feed setup: it must load, and mean what it says."""

    @pytest.fixture
    def shipped(self, tmp_path):
        from opp.core import registry
        from opp.core.pipeline import Config, Pipeline, load_feeds
        from opp.core.store import Store
        from opp.testing import REPO
        config = Config.load(REPO / "config" / "pipeline.yaml", data_dir=tmp_path)
        return config, Pipeline(config, Store(":memory:"), device="cpu"), load_feeds(config)

    def test_the_feeds_load_and_every_one_builds_its_stages(self, shipped):
        config, pipeline, feeds = shipped
        assert {f.name for f in feeds} >= {"quant-internships", "study-abroad"}
        assert config.default_feed in {f.name for f in feeds}
        for feed in feeds:
            stages, fingerprint = pipeline.feed_plan(feed)
            assert [s.use for s, _ in stages] == ["match", "eligibility", "rank"], feed.name

    def test_the_profile_carries_the_personal_facts_not_the_pipeline(self, shipped):
        config, pipeline, feeds = shipped
        eligibility = next(s for s in config.stages if s.use == "eligibility")
        assert "citizenship" not in eligibility.params and "work_countries" not in eligibility.params
        assert feeds.profiles["davit"].eligibility["citizenship"] == "GE"

    def test_the_two_feeds_choose_different_things(self, shipped):
        _, _, feeds = shipped
        quant, study = feeds.get("quant-internships"), feeds.get("study-abroad")
        assert set(quant.definition.kinds) & set(study.definition.kinds) == {"research", "event"}
        assert "finance.quant" in quant.definition.interests.topics and "finance.quant" not in study.definition.interests.topics

    def test_every_source_domain_is_in_the_vocabulary(self):
        from opp.core import registry
        from opp.core.domains import DomainTree
        from opp.testing import REPO
        registry.discover()
        tree = DomainTree.load(REPO / "config" / "domains.yaml")
        for name in registry.names("source"):
            m = getattr(registry.get("source", name), "manifest", None)
            unknown = [d for d in (m.domains if m else []) if not tree.known(d) and not any(t.startswith(d + ".") for t in tree.topics)]
            assert not unknown, f"source {name} declares unknown domains {unknown}"

    def test_a_feed_can_pick_sources_by_domain(self, shipped):
        config, pipeline, _ = shipped
        from opp.core.feeds import _allowed_sources, SourceFilter
        domains = {s.name: list(getattr(getattr(registry_get(s.use), "manifest", None), "domains", []) or []) for s in config.sources}
        chosen = _allowed_sources(SourceFilter(domains=["cs.algorithms"]), domains, {})
        # codeforces is about cs.algorithms; the SimplifyJobs list (configured as github_json) and SIROP are about cs, which covers it
        assert chosen == frozenset({"codeforces", "github_json", "sirop_feed", "sirop_search"})


def registry_get(use):
    from opp.core import registry
    registry.discover()
    return registry.get("source", use)


class TestFeedsMadeInThePage:
    """Stored definitions join the files; a file of the same name wins; a broken stored one is reported, not fatal."""

    def load_with(self, dirs, tree, feeds=None, profiles=None):
        return FeedSet.load(dirs[0], dirs[1], base=REPO, source_domains=SOURCES, source_aliases=ALIASES, tree=tree,
                            stored_feeds=feeds, stored_profiles=profiles)

    def test_they_load_next_to_files_and_say_where_they_came_from(self, dirs, tree):
        write(dirs[0], "from-file", {"title": "File"})
        got = self.load_with(dirs, tree, feeds={"from-page": {"title": "Page", "interests": {"topics": ["finance"]}}})
        assert {f.name: f.origin for f in got} == {"from-file": "file", "from-page": "ui"}
        assert got.stored_errors == {}

    def test_a_file_wins_a_name_clash(self, dirs, tree):
        write(dirs[0], "same", {"title": "From the file"})
        got = self.load_with(dirs, tree, feeds={"same": {"title": "From the page"}})
        assert got.get("same").title == "From the file" and got.get("same").origin == "file"

    def test_a_stored_feed_can_use_a_file_profile_and_a_stored_one(self, dirs, tree):
        write(dirs[1], "filep", {"eligibility": {"citizenship": "GE"}})
        got = self.load_with(dirs, tree, profiles={"pagep": {"eligibility": {"citizenship": "EU"}}},
                             feeds={"a": {"profile": "filep"}, "b": {"profile": "pagep"}})
        assert got.get("a").profile.eligibility["citizenship"] == "GE" and got.get("b").profile.eligibility["citizenship"] == "EU"
        assert got.profile_origins == {"filep": "file", "pagep": "ui"}

    def test_a_broken_stored_feed_is_skipped_and_explained(self, dirs, tree):
        write(dirs[0], "fine", {"title": "Fine"})
        got = self.load_with(dirs, tree, feeds={"bad": {"interests": {"topics": ["no.such"]}}, "worse": {"colour": "red"},
                                                "Bad Name": {}, "orphan": {"profile": "ghost"}})
        assert [f.name for f in got] == ["fine"]
        assert set(got.stored_errors) == {"bad", "worse", "Bad Name", "orphan"}
        assert "unknown topics" in got.stored_errors["bad"] and "ghost" in got.stored_errors["orphan"]

    def test_a_broken_stored_profile_is_reported_and_its_feeds_fail_alone(self, dirs, tree):
        got = self.load_with(dirs, tree, profiles={"p": {"nonsense": 1}}, feeds={"a": {"profile": "p"}, "b": {}})
        assert "profile p" in got.stored_errors and "a" in got.stored_errors and [f.name for f in got] == ["b"]

    def test_a_broken_file_still_stops_everything(self, dirs, tree):
        write(dirs[0], "broken", {"colour": "red"})
        with pytest.raises(FeedError, match="broken.yaml"):
            self.load_with(dirs, tree, feeds={"fine": {}})


class TestTheRegistry:
    def test_it_reloads_only_when_the_signature_changes(self):
        from opp.core.feeds import FeedRegistry
        calls, sig = [], ["a"]
        reg = FeedRegistry(lambda: calls.append(1) or FeedSet(), lambda: tuple(sig))
        first = reg.current()
        assert reg.current() is first and len(calls) == 1
        sig[0] = "b"
        assert reg.current() is not first and len(calls) == 2
        reg.reset()
        reg.current()
        assert len(calls) == 3

    def test_a_pipeline_sees_an_edit_made_in_the_page(self, tmp_path, fake_sources, store):
        from opp.core.pipeline import Config, Pipeline
        from opp.testing import make_http, write_project
        pipeline = Pipeline(Config.load(write_project(tmp_path), data_dir=tmp_path / "data"), store,
                            http=make_http(fake_sources), device="cpu")
        assert len(pipeline.feedset()) == 0
        store.save_feed_def("feed", "mine", {"title": "Mine"})
        assert [f.name for f in pipeline.feedset()] == ["mine"]
        (pipeline.config.feeds_dir).mkdir(parents=True, exist_ok=True)
        (pipeline.config.feeds_dir / "file.yaml").write_text("title: File\n")
        assert sorted(f.name for f in pipeline.feedset()) == ["file", "mine"]
        store.delete_feed_def("feed", "mine")
        assert [f.name for f in pipeline.feedset()] == ["file"]
