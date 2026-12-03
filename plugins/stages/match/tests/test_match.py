import dataclasses

import numpy as np
import pytest

from scout.core import registry
from scout.core.plugin import FeedContext
from scout.testing import make_item


def run(ctx, feed: FeedContext, *items, **params):
    cls = registry.get("stage", "match")
    ctx = dataclasses.replace(ctx, feed=feed)
    kept = cls(cls.Params(**params)).run(list(items), ctx)
    return [i.title for i in kept], ctx


def item(title="Role", topics=(), kind="internship", **kw):
    i = make_item(title, kind=kind, **kw)
    i.topics = list(topics)
    return i


def test_a_feed_without_interests_accepts_everything(ctx):
    kept, _ = run(ctx, FeedContext("f"), item("A"), item("B", kind=None))
    assert kept == ["A", "B"]


def test_without_a_feed_the_stage_does_nothing(ctx):
    cls = registry.get("stage", "match")
    assert [i.title for i in cls(cls.Params()).run([item("A")], ctx)] == ["A"]


class TestTopics:
    feed = FeedContext("f", topics=("finance",))

    def test_a_topic_below_the_chosen_one_matches(self, ctx):
        kept, c = run(ctx, self.feed, item("Quant", topics=["finance.quant"]), item("Poet", topics=["humanities.culture"]))
        assert kept == ["Quant"]
        assert c.notes[next(iter(c.notes))]["match"] == "topic finance.quant (feed chose finance)"
        assert "no interest matched" in next(iter(c.drops.values())) and "humanities.culture" in next(iter(c.drops.values()))

    def test_a_broader_topic_does_not_satisfy_a_narrower_choice(self, ctx):
        assert run(ctx, FeedContext("f", topics=("finance.quant",)), item("Banker", topics=["finance"]))[0] == []

    def test_an_item_with_no_topics_does_not_match_a_topic_feed(self, ctx):
        assert run(ctx, self.feed, item("Untagged"))[0] == []


class TestKeywordsAndOrganisations:
    def test_a_keyword_in_the_title_or_description(self, ctx):
        feed = FeedContext("f", keywords={"A": ("market making",), "B": ("probability",)})
        kept, c = run(ctx, feed, item("Trader", description="We do market making."), item("Mathematician", description="Probability theory."),
                      item("Cook", description="Soup."))
        assert kept == ["Trader", "Mathematician"]
        assert sorted(n["match"] for n in c.notes.values()) == ["keyword 'market making' (tier A)", "keyword 'probability' (tier B)"]

    def test_negative_keywords_never_match(self, ctx):
        assert run(ctx, FeedContext("f", keywords={"negative": ("sales",)}), item("Sales rep", description="sales"))[0] == []

    def test_words_are_matched_whole(self, ctx):
        assert run(ctx, FeedContext("f", keywords={"A": ("quant",)}), item("Quantity surveyor"))[0] == []

    def test_a_favoured_organisation(self, ctx):
        assert run(ctx, FeedContext("f", orgs=("IMC",)), item("Anything", org="IMC Trading"), item("Other", org="Acme"))[0] == ["Anything"]

    def test_require_topic_ignores_the_other_gates(self, ctx):
        feed = FeedContext("f", topics=("finance",), keywords={"A": ("trader",)})
        assert run(ctx, feed, item("Trader"), require_topic=True)[0] == []
        assert run(ctx, feed, item("Trader"))[0] == ["Trader"]


class TestDescriptionOnlyFeeds:
    feed = FeedContext("f", description="Volunteering programmes helping refugees with housing and language courses abroad.")

    def test_shared_distinctive_words_match_without_embeddings(self, ctx):
        kept, c = run(ctx, self.feed, item("Refugee housing volunteers", description="Help refugees find housing."),
                      item("Quant intern", description="Market making."))
        assert kept == ["Refugee housing volunteers"] and "shares words" in next(iter(c.notes.values()))["match"]

    def test_the_threshold_is_adjustable(self, ctx):
        assert run(ctx, self.feed, item("Housing help"), min_word_overlap=1)[0] == ["Housing help"]
        assert run(ctx, self.feed, item("Housing help"), min_word_overlap=2)[0] == []


class TestMeaning:
    def vectors(self, store, feed, items, sims):
        store.set_meta("embed.model", "m")
        store.set_meta(f"embed.profile:{feed.name}", {"hash": "x", "n": 1})
        vecs = {f"__profile__:{feed.name}:0": np.array([1.0, 0.0], dtype=np.float32)}
        for i, s in zip(items, sims):
            vecs[i.id] = np.array([s, (1 - s * s) ** 0.5], dtype=np.float32)
        store.put_vectors("m", vecs)

    def test_similarity_to_the_description_matches(self, ctx, store):
        feed = FeedContext("f", description="Volunteering abroad.")
        close, far = item("Close"), item("Far")
        self.vectors(store, feed, [close, far], [0.8, 0.1])
        kept, c = run(ctx, feed, close, far)
        assert kept == ["Close"] and c.notes[close.id]["match"].startswith("similar to the feed's description (0.80")
        assert "similarity 0.10 < 0.35" in c.drops[far.id]

    def test_the_threshold_is_adjustable_here_too(self, ctx, store):
        feed = FeedContext("f", description="Volunteering abroad.")
        mid = item("Mid")
        self.vectors(store, feed, [mid], [0.5])
        assert run(ctx, feed, mid, similarity=0.6)[0] == [] and run(ctx, feed, mid, similarity=0.4)[0] == ["Mid"]


class TestKindsAndSources:
    def test_kinds(self, ctx):
        feed = FeedContext("f", kinds=("internship", "competition"))
        kept, c = run(ctx, feed, item("Intern"), item("Job", kind="job"), item("Mystery", kind=None))
        assert kept == ["Intern"] and "kind job is not one the feed accepts" in next(iter(c.drops.values()))
        assert any("kind unknown" in r for r in c.drops.values())

    def test_sources_by_what_reported_the_item(self, ctx, store):
        feed = FeedContext("f", source_names=frozenset({"greenhouse"}))
        gh, other = item("GH", source="greenhouse:imc"), item("Other", source="eurodesk")
        store.save_items([gh, other])
        kept, c = run(ctx, feed, gh, other)
        assert kept == ["GH"] and "source eurodesk is not one the feed reads" in c.drops[other.id]

    def test_an_item_merged_from_several_sources_counts_if_any_is_allowed(self, ctx, store):
        merged = item("Merged", source="eurodesk")
        merged.sightings = [{"source": "eurodesk", "url": merged.url}, {"source": "greenhouse:imc", "url": merged.url}]
        store.save_items([merged])
        assert run(ctx, FeedContext("f", source_names=frozenset({"greenhouse"})), merged)[0] == ["Merged"]

    def test_kind_and_source_apply_even_to_a_feed_with_no_interests(self, ctx):
        assert run(ctx, FeedContext("f", kinds=("job",)), item("Intern"))[0] == []
