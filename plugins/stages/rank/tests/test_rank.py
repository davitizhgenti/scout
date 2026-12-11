import random
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from scout.core.plugin import FeedContext, GoalSpec
from scout.core.store import FeedItemRow
from scout.testing import TODAY, make_item
from scout_plugins.stages.rank.logit import Logit
from scout_plugins.stages.rank.plugin import FEATURES, Rank, Taxonomy, precision_at, targets, urgency

TAXONOMY = Taxonomy(tiers={"A": ["market making", "options", "quantitative trader"], "B": ["c++", "probability"],
                           "C": ["python"], "negative": ["sales"]}, orgs=["Jane Street", "DRW", "SIG"])
PROFILE = "Quantitative trading internship. Market making in options. Probability and C++."
T0 = datetime(2026, 6, 1, tzinfo=timezone.utc)


@pytest.fixture
def rank(monkeypatch):
    monkeypatch.setattr(Rank, "today", staticmethod(lambda: TODAY))
    stage = Rank(Rank.Params())
    stage._taxonomy = TAXONOMY
    return stage


@pytest.fixture
def pctx(make_ctx):
    return make_ctx(profile=PROFILE)


def by_title(items):
    return {i.title: i for i in items}


def run(rank, ctx, store, items):
    """Rank items that are in the corpus (BM25 reads the full-text index)."""
    store.save_items(items)
    return by_title(rank.run(items, ctx))


@pytest.mark.parametrize("days, value", [(0, 1.0), (7, 1.0), (8, 0.7), (14, 0.7), (30, 0.4), (90, 0.2),
                                         (91, 0.1), (None, 0.1)])
def test_urgency(days, value):
    assert urgency(days) == value


def test_taxonomy_matching():
    tax = Taxonomy(tiers={"A": ["options"], "B": ["c++"]}, orgs=["DRW", "SIG", "Jane Street"])
    assert tax.hits("Options and C++ work") == {"A": ["options"], "B": ["c++"]}
    assert tax.hits("optionsx and c") == {"A": [], "B": []}
    assert tax.org("drweng") == "DRW" and tax.org("janestreet") == "Jane Street"
    assert tax.org("Design Co") is None and tax.org(None) is None


def test_targets_read_a_label_history():
    assert targets(["saved", "applied", "rejected"]) == {"apply": True, "save": True, "dismiss": False}
    assert targets(["up"]) == {"apply": False, "save": True, "dismiss": False}
    assert targets(["saved", "dismissed"]) == {"apply": False, "save": True, "dismiss": True}


def test_the_value_is_explained_part_by_part(rank, pctx, store):
    item = run(rank, pctx, store, [make_item("Quantitative Trader Intern", org="Jane Street", kind="internship", days=5,
                                             description="Market making in options with C++.")])["Quantitative Trader Intern"]
    value, rules = item.why["value"], item.why["rules"]
    fit = rules["fit"]
    assert value["apply"] == pytest.approx(1.0 * fit, abs=1e-3) and value["save"] == pytest.approx(0.4 * fit, abs=1e-3)
    assert value["dismiss"] == pytest.approx(-0.8 * (1 - fit), abs=1e-3)
    assert value["urgency"] == pytest.approx(0.15)
    expected = (sum(value.values()) + 0.8) / (1.0 + 0.4 + 0.15 + 0.1 + 0.8)
    assert item.score == pytest.approx(expected, abs=1e-3)
    assert item.why["scorer"] == "rules" and item.why["org_prior"] == "Jane Street"
    assert set(item.why["terms"]) == {"market making", "options", "quantitative trader", "c++"}
    assert set(item.why["features"]) == set(FEATURES) and "goal" not in rules and "topic" not in rules


def test_relevant_items_rank_higher(rank, pctx, store):
    items = run(rank, pctx, store, [
        make_item("Options market making intern", description="probability, C++", kind="internship"),
        make_item("Sales account executive", description="quota and sales calls", kind="job"),
    ])
    assert items["Options market making intern"].score > items["Sales account executive"].score + 0.2


def test_eligibility_and_goals_raise_the_value(rank, make_ctx, store):
    ctx = make_ctx(profile=PROFILE, feed=FeedContext("me", goals=(GoalSpec("quant"),)))
    a, b = make_item("Options role A"), make_item("Options role B")
    a.serves, a.eligibility = ["quant"], {"verdict": "eligible"}
    out = run(rank, ctx, store, [a, b])
    assert out["Options role A"].why["rules"]["goal"] > 0 and out["Options role B"].why["rules"]["goal"] == 0
    assert out["Options role A"].why["value"]["eligibility"] == 0.1
    assert out["Options role A"].score > out["Options role B"].score


def test_trust_from_sightings(rank, pctx, store):
    official = make_item("A thing", source="greenhouse:x")
    aggregated = make_item("B thing", source="remotive")
    both = make_item("C thing", source="remotive")
    both.sightings = [{"source": "remotive"}, {"source": "greenhouse:y"}]
    items = by_title(rank.run([official, aggregated, both], pctx))
    assert items["A thing"].why["features"]["trust"] == 1.0
    assert items["B thing"].why["features"]["trust"] == 0.4
    assert items["C thing"].why["features"]["trust"] == 1.0 and items["C thing"].why["features"]["sightings"] == 2
    assert by_title(rank.run([make_item("From a newsletter", source="mailbox:opps")], pctx))[
        "From a newsletter"].why["features"]["trust"] == 0.7


def test_feedback_nudges_terms_and_orgs(rank, pctx, store):
    liked = make_item("Liked python role", org="Acme", description="python")
    store.save_items([liked])
    probe = make_item("Another python role", org="Acme", description="python")
    before = by_title(rank.run([probe], pctx))["Another python role"].why["rules"]["taxonomy"]
    for _ in range(3):
        store.add_label(liked.id, "up")
    after = by_title(rank.run([make_item("Another python role", org="Acme", description="python")], pctx))
    # python: 1 + 0.3 nudge, org Acme: +0.3 -> raw 1.6 of a 6.0 cap, weighted 0.20
    assert after["Another python role"].why["rules"]["taxonomy"] == pytest.approx(0.20 * 1.6 / 6, abs=1e-3)
    assert after["Another python role"].why["rules"]["taxonomy"] > before


def test_rescores_active_items_in_the_store(rank, pctx, store):
    old = make_item("Old options role", days=3)
    store.save_items([old])
    out = rank.run([], pctx)
    assert [i.id for i in out] == [old.id] and out[0].score is not None and not out[0].explore


def test_vectors_drive_relevance_when_present(rank, pctx, store):
    a, b = make_item("Alpha"), make_item("Beta")
    store.set_meta("embed.model", "m")
    store.set_meta("embed.profile", {"hash": "x", "n": 1})
    store.put_vectors("m", {"__profile__:0": np.array([1, 0], dtype=np.float32),
                            a.id: np.array([1, 0], dtype=np.float32),
                            b.id: np.array([0, 1], dtype=np.float32)})
    out = by_title(rank.run([a, b], pctx))
    assert out["Alpha"].why["features"]["relevance"] == 1.0
    assert out["Beta"].why["features"]["relevance"] == 0.0


def test_precision_at():
    assert precision_at(2, [0.9, 0.1, 0.8], [True, True, False]) == 0.5
    assert precision_at(5, [], []) == 0.0


def test_logit_learns_a_separable_rule():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(200, 3))
    y = (X[:, 0] > 0).astype(int)
    model = Logit.fit(X, y)
    assert ((model.predict(X) > 0.5) == y).mean() > 0.95 and abs(model.coef[0]) > abs(model.coef[1])


class TestLearning:
    @pytest.fixture
    def fctx(self, make_ctx):
        return make_ctx(profile=PROFILE, feed=FeedContext("me"))

    def labelled(self, store, n, good_rules: bool, seed=0):
        """n labelled items of feed `me` over 10 weeks; saved ones have tier_A hits. `good_rules` makes the stored
        rules fit track the label; otherwise it is noise."""
        rng = random.Random(seed)
        for k in range(n):
            positive = k % 2 == 0
            features = {name: 0.0 for name in FEATURES}
            features.update(tier_A=float(positive) + rng.random() * 0.3, relevance=rng.random(), trust=rng.random())
            fit = (0.8 if positive else 0.2) if good_rules else rng.random()
            item = make_item(f"Item {k}")
            store.save_items([item])
            store.save_feed_items("me", [FeedItemRow(item.id, "eligible", score=fit,
                                                     why={"features": features, "rules": {"fit": fit}})])
            label = rng.choice(["up", "saved", "applied", "interview"]) if positive else rng.choice(["down", "dismissed"])
            store.add_label(item.id, label, at=T0 + timedelta(hours=12 * k), feed="me")

    def test_waits_for_enough_labels(self, rank, fctx, store):
        self.labelled(store, 30, good_rules=False)
        report = rank.fit(fctx)
        assert report["live"] == "rules" and report["labels"] == 30
        assert report["decision"].startswith("waiting for labels")
        assert store.get_meta("rank.report:me") == report

    def test_promotes_learned_heads_that_beat_the_rules(self, rank, fctx, store):
        self.labelled(store, 140, good_rules=False)
        report = rank.fit(fctx)
        assert report["live"] == "learned", report
        assert report["precision_learned"] >= report["precision_rules"] + 0.05
        assert "tier_A" in report["heads"]["save"] and set(report["heads"]) >= {"save", "dismiss"}
        out = rank.run([make_item("New options role", description="options")], fctx)
        assert all(i.why["scorer"] == "learned" and "save" in i.why["learned"] for i in out)

    def test_keeps_the_rules_when_they_are_as_good(self, rank, fctx, store):
        self.labelled(store, 140, good_rules=True)
        report = rank.fit(fctx)
        assert report["live"] == "rules" and report["decision"].startswith("rules stay")
        out = rank.run([make_item("New role")], fctx)
        assert out[0].why["scorer"] == "rules" and "learned" in out[0].why      # the heads still run, in shadow

    def test_model_rules_ignores_trained_heads(self, rank, fctx, store):
        self.labelled(store, 140, good_rules=False)
        rank.fit(fctx)
        out = Rank(Rank.Params(model="rules")).run([make_item("New role")], fctx)
        assert out[0].why["scorer"] == "rules" and "learned" not in out[0].why

    def test_digest_items_passed_over_count_as_a_quiet_no(self, rank, fctx, store):
        item = make_item("Shown, never touched")
        store.save_items([item])
        store.save_feed_items("me", [FeedItemRow(item.id, "eligible", why={"features": {"relevance": 0.5}})])
        digest = store.create_digest("me", "2026-W01", at=T0)
        store.log_impressions(digest, [("me", item.id, 1, "core", None, 0.5)], at=T0)
        rows = rank.training_rows(fctx)
        assert [(r[0].id, r[1]["save"], r[2]) for r in rows] == [(item.id, False, 0.5)]
