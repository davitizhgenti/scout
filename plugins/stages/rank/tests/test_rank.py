import random
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from scout.testing import TODAY, make_item
from scout_plugins.stages.rank.plugin import FEATURES, Rank, Taxonomy, precision_at, urgency

TAXONOMY = Taxonomy(tiers={"A": ["market making", "options", "quantitative trader"], "B": ["c++", "probability"],
                           "C": ["python"], "negative": ["sales"]}, orgs=["Jane Street", "DRW", "SIG"])
PROFILE = "Quantitative trading internship. Market making in options. Probability and C++."
T0 = datetime(2026, 6, 1, tzinfo=timezone.utc)


@pytest.fixture
def rank(monkeypatch):
    monkeypatch.setattr(Rank, "today", staticmethod(lambda: TODAY))
    stage = Rank(Rank.Params(explore=3, protect_top=2))
    stage._taxonomy = TAXONOMY          # a feed's keywords; these tests run in the shared scope, over the whole corpus
    return stage


@pytest.fixture
def pctx(make_ctx):
    return make_ctx(profile=PROFILE)


def by_title(items):
    return {i.title: i for i in items}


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


def test_score_is_sum_of_explained_components(rank, pctx):
    items = rank.run([make_item("Quantitative Trader Intern", org="Jane Street", kind="internship", days=5,
                                description="Market making in options with C++.")], pctx)
    item = items[0]
    components = {k: item.why[k] for k in ("relevance", "taxonomy", "urgency", "kind", "trust")}
    assert item.score == pytest.approx(sum(components.values()), abs=1e-3)
    assert components["urgency"] == pytest.approx(0.2) and components["kind"] == pytest.approx(0.08)
    assert item.why["scorer"] == "rules" and item.why["org_prior"] == "Jane Street"
    assert set(item.why["terms"]) == {"market making", "options", "quantitative trader", "c++"}
    assert set(item.why["features"]) == set(FEATURES)


def test_relevant_items_rank_higher(rank, pctx):
    items = by_title(rank.run([
        make_item("Options market making intern", description="probability, C++", kind="internship"),
        make_item("Sales account executive", description="quota and sales calls", kind="job"),
    ], pctx))
    assert items["Options market making intern"].score > items["Sales account executive"].score + 0.3


def test_trust_from_sightings(rank, pctx):
    official = make_item("A thing", source="greenhouse:x")
    aggregated = make_item("B thing", source="remotive")
    both = make_item("C thing", source="remotive")
    both.sightings = [{"source": "remotive"}, {"source": "greenhouse:y"}]
    items = by_title(rank.run([official, aggregated, both], pctx))
    assert items["A thing"].why["features"]["trust"] == 1.0
    assert items["B thing"].why["features"]["trust"] == 0.4
    assert items["C thing"].why["features"]["trust"] == 1.0
    assert items["C thing"].why["features"]["sightings"] == 2


def test_feedback_nudges_terms_and_orgs(rank, pctx, store):
    liked = make_item("Liked python role", org="Acme", description="python")
    store.save_items([liked])
    probe = make_item("Another python role", org="Acme", description="python")
    before = rank.run([probe], pctx)
    score_before = by_title(before)["Another python role"].why["taxonomy"]
    for _ in range(3):
        store.add_label(liked.id, "up")
    after = by_title(rank.run([make_item("Another python role", org="Acme", description="python")], pctx))
    # python: 1 + 0.3 nudge, org Acme: +0.3 -> raw 1.6 of a 6.0 cap
    assert after["Another python role"].why["taxonomy"] == pytest.approx(0.25 * 1.6 / 6, abs=1e-3)
    assert after["Another python role"].why["taxonomy"] > score_before


def test_rescores_active_items_in_the_store(rank, pctx, store):
    old = make_item("Old options role", days=3)
    store.save_items([old])
    out = rank.run([], pctx)
    assert [i.id for i in out] == [old.id] and out[0].score is not None


def test_explore_flags_uncertain_items_outside_the_top(rank, pctx):
    items = [make_item(f"Role {n}", description="options " * (n % 5) + "python " * (n % 3)) for n in range(12)]
    out = rank.run(items, pctx)
    flagged = [i for i in out if i.explore]
    assert len(flagged) == 3
    top = sorted(out, key=lambda i: -i.score)[:2]
    assert not any(i.explore for i in top)
    assert all("uncertainty" in i.why for i in flagged)


def test_no_explore_when_pool_is_small(rank, pctx):
    assert not any(i.explore for i in rank.run([make_item("A"), make_item("B")], pctx))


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


class TestLearning:
    def labelled(self, store, n, good_rules: bool, seed=0):
        """n labelled items over 10 weeks; positives have tier_A hits.
        `good_rules` makes the stored rules score track the label; otherwise it is noise."""
        rng = random.Random(seed)
        for k in range(n):
            positive = k % 2 == 0
            features = {name: 0.0 for name in FEATURES}
            features.update(tier_A=float(positive) + rng.random() * 0.3, relevance=rng.random(),
                            trust=rng.random())
            rules = (0.8 if positive else 0.2) if good_rules else rng.random()
            item = make_item(f"Item {k}", why={"features": features, "rules_score": rules}, score=rules)
            store.save_items([item])
            label = rng.choice(["up", "saved", "applied"]) if positive else rng.choice(["down", "dismissed"])
            store.add_label(item.id, label, at=T0 + timedelta(hours=12 * k))

    def test_waits_for_enough_labels(self, rank, pctx, store):
        self.labelled(store, 30, good_rules=False)
        report = rank.fit(pctx)
        assert report["live"] == "rules" and report["labels"] == 30
        assert report["decision"].startswith("waiting for labels")
        assert store.get_meta("rank.report") == report

    def test_promotes_learned_model_that_beats_rules(self, rank, pctx, store):
        pytest.importorskip("sklearn")
        self.labelled(store, 140, good_rules=False)
        report = rank.fit(pctx)
        assert report["live"] == "learned", report
        assert report["precision_learned"] >= report["precision_rules"] + 0.05
        assert "tier_A" in report["coefficients"]
        out = rank.run([make_item("New options role", description="options")], pctx)
        assert all(i.why["scorer"] == "learned" and "learned" in i.why for i in out)

    def test_keeps_rules_when_they_are_as_good(self, rank, pctx, store):
        pytest.importorskip("sklearn")
        self.labelled(store, 140, good_rules=True)
        report = rank.fit(pctx)
        assert report["live"] == "rules" and report["decision"].startswith("rules stay")
        out = rank.run([make_item("New role")], pctx)
        assert out[0].why["scorer"] == "rules" and "learned" in out[0].why   # shadow score recorded

    def test_model_rules_ignores_a_trained_model(self, rank, pctx, store, tmp_path, monkeypatch):
        pytest.importorskip("sklearn")
        self.labelled(store, 140, good_rules=False)
        rank.fit(pctx)
        forced = Rank(Rank.Params(model="rules"))
        out = forced.run([make_item("New role")], pctx)
        assert out[0].why["scorer"] == "rules" and "learned" not in out[0].why


def test_mailbox_items_keep_their_trust_after_the_rename(rank, pctx):
    """The mailbox connector used to be called imap; its items must still score as trusted (0.7), not as aggregators."""
    item = make_item("From a newsletter", source="mailbox:opps")
    out = rank.run([item], pctx)
    assert out[0].why["features"]["trust"] == 0.7
