import random

import pytest

from scout.core.plugin import DigestSpec, FeedContext, GoalSpec
from scout.testing import TODAY, make_item
from scout_plugins.stages.rerank.compose import OTHER, Candidate, arm_posteriors, decay, kl, select, thompson
from scout_plugins.stages.rerank.plugin import Rerank


def cand(id, score, org="", bucket=OTHER, arm=OTHER, source="s"):
    return Candidate(id, score, org, source, bucket, arm)


def test_decay_lowers_repeats_of_an_organisation():
    out = decay([cand("a", 1.0, "jane"), cand("b", 0.95, "jane"), cand("c", 0.8, "imc")], org=0.7, source=1.0)
    assert [c.id for c in out] == ["a", "c", "b"]
    assert out[2].adjusted == pytest.approx(0.95 * 0.7)


def test_kl_is_zero_when_the_mix_matches():
    assert kl({"a": 0.5, "b": 0.5}, {"a": 2, "b": 2}) == pytest.approx(0.0, abs=1e-9)
    assert kl({"a": 0.5, "b": 0.5}, {"a": 4}) > 1


def test_select_follows_the_goal_weights():
    cands = [cand(f"a{n}", 0.9 - n * 0.01, bucket="a") for n in range(10)] + \
            [cand(f"b{n}", 0.5 - n * 0.01, bucket="b") for n in range(10)]
    for c in cands:
        c.adjusted = c.score
    picked = select(cands, 8, {"a": 0.5, "b": 0.5}, calibration=0.5, diversity=0.0, similarity=lambda a, b: 0.0)
    assert sum(c.bucket == "b" for c in picked) in (3, 4, 5)
    plain = select(cands, 8, None, calibration=0.5, diversity=0.0, similarity=lambda a, b: 0.0)
    assert all(c.bucket == "a" for c in plain)


def test_select_skips_near_duplicates():
    cands = [cand("a", 1.0), cand("a-copy", 0.99), cand("b", 0.8)]
    for c in cands:
        c.adjusted = c.score
    same = lambda x, y: 1.0 if {x, y} == {"a", "a-copy"} else 0.0
    assert [c.id for c in select(cands, 2, None, 0.0, diversity=0.5, similarity=same)] == ["a", "b"]


def test_thompson_is_reproducible_and_reports_its_odds():
    cands = [cand("x1", 0.9, arm="x"), cand("x2", 0.8, arm="x"), cand("y1", 0.5, arm="y"), cand("z1", 0.4, arm="z")]
    for c in cands:
        c.adjusted = c.score
    post = arm_posteriors([("y", True)] * 8 + [("x", False)] * 8)
    first = thompson(cands, 2, post, random.Random("seed"))
    again = thompson(cands, 2, post, random.Random("seed"))
    assert [c.id for c in first] == [c.id for c in again]
    assert first[0].id == "y1" and 0 < first[0].notes["propensity"] <= 1
    assert len({c.arm for c in first}) == 2                              # one pick per arm


@pytest.fixture
def run(make_ctx, monkeypatch):
    monkeypatch.setattr(Rerank, "today", staticmethod(lambda: TODAY))

    def go(items, goals=(), digest=DigestSpec(size=6, stretch=1, explore=1)):
        ctx = make_ctx(feed=FeedContext("me", goals=tuple(goals), digest=digest))
        return Rerank(Rerank.Params()).run(items, ctx)
    return go


def test_the_digest_has_core_stretch_and_explore_places(run):
    goals = (GoalSpec("quant", weight=1),)
    items = [make_item(f"Quant {n}", org=f"org{n}", kind="internship", topics=["finance.quant"]) for n in range(8)]
    items += [make_item(f"Other {n}", org=f"x{n}", kind="event", topics=["arts"]) for n in range(4)]
    for n, i in enumerate(items):
        i.score = 1 - n * 0.05
        i.serves = ["quant"] if i.title.startswith("Quant") else []
    out = sorted(run(items, goals), key=lambda i: i.position)
    slots = [i.slot for i in out[:6]]
    assert slots.count("stretch") == 1 and slots.count("explore") == 1 and slots[:4] == ["core"] * 4
    stretch = next(i for i in out if i.slot == "stretch")
    assert stretch.serves == [] and stretch.why["list"]["slot"] == "stretch"
    assert all(i.slot is None for i in out[6:]) and [i.position for i in out] == list(range(1, 13))
    assert next(i for i in out if i.slot == "explore").explore


def test_items_already_acted_on_get_no_place(run):
    a, b = make_item("A"), make_item("B")
    a.score, b.score, b.status = 0.9, 0.8, "saved"
    run([a, b])
    assert a.position == 1 and b.position is None and b.slot is None


def test_without_goals_there_are_no_stretch_places(run):
    items = [make_item(f"I{n}", org=f"o{n}") for n in range(8)]
    for n, i in enumerate(items):
        i.score = 1 - n * 0.1
    out = run(items)
    assert not [i for i in out if i.slot == "stretch"] and sum(i.slot == "explore" for i in out) == 1
