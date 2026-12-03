import pytest

from scout.core.domains import DomainTree, covers
from scout.core import registry
from scout.testing import REPO, make_item

DOMAINS = REPO / "config" / "domains.yaml"


@pytest.fixture
def stage():
    cls = registry.get("stage", "topics")
    return cls(cls.Params())


@pytest.fixture
def repo_ctx(make_ctx):
    return make_ctx(base=REPO)


def topics_of(stage, ctx, title, description="", org=None, tags=()):
    return stage.run([make_item(title, description=description, org=org, tags=list(tags))], ctx)[0].topics


def test_the_shipped_vocabulary_is_valid_and_unambiguous():
    tree = DomainTree.load(DOMAINS)
    assert len(tree.topics) > 30
    seen = {}
    for t in tree.topics.values():
        for k in t.keywords:
            assert k not in seen, f"keyword {k!r} is in both {seen[k]} and {t.id}"
            seen[k] = t.id
    assert all(t.title and t.description for t in tree.topics.values() if t.parent)


@pytest.mark.parametrize("title, description, expected", [
    ("Quantitative Trader Intern", "Market making in options and derivatives.", "finance.quant"),
    ("Machine Learning Research Intern", "Deep learning and computer vision.", "cs.ml"),
    ("European Solidarity Corps volunteering", "A voluntary service for young people.", "impact.volunteering"),
    ("Master thesis in glaciology", "Climate and hydrology of alpine glaciers.", "environment"),
    ("Sales Account Executive", "Quota and sales calls.", None),
])
def test_assigns_the_matching_topic(stage, repo_ctx, title, description, expected):
    topics = topics_of(stage, repo_ctx, title, description)
    assert (expected in topics) if expected else topics == []


def test_a_single_description_mention_is_not_enough(stage, repo_ctx):
    assert topics_of(stage, repo_ctx, "Office manager", "You will meet our quant team once.") == []
    assert "finance.quant" in topics_of(stage, repo_ctx, "Office manager", "Our quant team does market making and derivatives.")


def test_organisation_and_source_tags_count_like_the_title(stage, repo_ctx):
    assert "science.physics" in topics_of(stage, repo_ctx, "Summer Student Programme", org="CERN", tags=["particle physics"])


def test_best_topics_first_and_capped(stage, repo_ctx):
    text = "machine learning deep learning neural network quantitative trader market making robotics physics statistics biology"
    topics = topics_of(stage, repo_ctx, "Everything", text)
    assert len(topics) <= 4 and topics == list(dict.fromkeys(topics))


def test_topics_a_source_set_are_kept(stage, repo_ctx):
    item = make_item("Quantitative Trader Intern", description="Market making and derivatives.")
    item.topics = ["custom.topic"]
    assert stage.run([item], repo_ctx)[0].topics[0] == "custom.topic"
    assert "finance.quant" in item.topics


def test_missing_vocabulary_degrades_to_no_topics(ctx):
    cls = registry.get("stage", "topics")
    out = cls(cls.Params(domains="nope.yaml")).run([make_item("Quantitative Trader Intern")], ctx)
    assert out[0].topics == []


def test_choosing_a_domain_covers_its_children():
    assert covers("finance", "finance.quant") and covers("finance.quant", "finance.quant")
    assert not covers("finance.quant", "finance") and not covers("fin", "finance.quant")
    tree = DomainTree.load(DOMAINS)
    assert {"finance", "finance.quant", "finance.markets"} <= tree.expand(["finance"])
    assert tree.expand(["finance.quant"]) == {"finance.quant"}
