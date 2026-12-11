import pytest

from scout.core.plugin import FeedContext, GoalSpec
from scout.testing import make_item
from scout_plugins.stages.goals.plugin import Goals

QUANT = GoalSpec("quant", "Quant internship", kinds=("internship", "competition"), topics=("finance.quant",),
                 keywords=("market making",), weight=2)
MASTERS = GoalSpec("masters", "Funded master's", kinds=("scholarship",))


@pytest.fixture
def run(make_ctx):
    def go(items, goals=(QUANT, MASTERS)):
        ctx = make_ctx(feed=FeedContext("me", goals=tuple(goals)))
        return Goals(Goals.Params()).run(items, ctx), ctx
    return go


def test_an_item_serves_a_goal_by_kind_and_topic_or_word(run):
    by_topic = make_item("Trader intern", kind="internship", topics=["finance.quant.trading"])
    by_word = make_item("Summer analyst", kind="internship", description="Market making desk.")
    wrong_kind = make_item("Quant job", kind="job", topics=["finance.quant"])
    unrelated = make_item("Design intern", kind="internship")
    (a, b, c, d), ctx = run([by_topic, by_word, wrong_kind, unrelated])
    assert a.serves == ["quant"] and ctx.notes[a.id]["serves"] == {"quant": "topic finance.quant.trading"}
    assert b.serves == ["quant"] and ctx.notes[b.id]["serves"] == {"quant": "'market making'"}
    assert c.serves == [] and d.serves == []


def test_a_goal_without_topics_or_words_takes_every_item_of_its_kinds(run):
    (item,), _ = run([make_item("Any scholarship", kind="scholarship")])
    assert item.serves == ["masters"]


def test_no_goals_means_nothing_is_tagged(run):
    (item,), ctx = run([make_item("Anything", kind="internship")], goals=())
    assert item.serves == [] and item.id not in ctx.notes


def test_with_embeddings_an_item_can_serve_a_goal_by_meaning(make_ctx, store):
    import numpy as np
    goal = GoalSpec("masters", "A funded master's abroad", kinds=("scholarship",))
    ctx = make_ctx(feed=FeedContext("me", goals=(goal,)))
    near, far = make_item("Graduate fellowship", kind="scholarship"), make_item("Cooking grant", kind="scholarship")
    store.set_meta("embed.model", "m")
    store.put_vectors("m", {ctx.goal_vector_key("masters"): np.array([1, 0], dtype=np.float32),
                            near.id: np.array([0.9, 0.436], dtype=np.float32), far.id: np.array([0, 1], dtype=np.float32)})
    out = Goals(Goals.Params()).run([near, far], ctx)
    assert out[0].serves == ["masters"] and out[1].serves == ["masters"]          # no topics or words: the kind is enough
    narrow = GoalSpec("masters", "A funded master's abroad", kinds=("scholarship",), keywords=("master",))
    ctx = make_ctx(feed=FeedContext("me", goals=(narrow,)))
    a, b = Goals(Goals.Params()).run([make_item("Graduate fellowship", kind="scholarship"),
                                      make_item("Cooking grant", kind="scholarship")], ctx)
    assert a.serves == ["masters"] and ctx.notes[a.id]["serves"] == {"masters": "similar to the goal"} and b.serves == []
