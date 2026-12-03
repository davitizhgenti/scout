from pathlib import Path

import pytest

from scout.testing import make_item
from scout_plugins.stages.classify.plugin import Classify, keyword_kind, load_examples

from scout.testing import REPO_CONFIG as CONFIG


@pytest.mark.parametrize("title, kind", [
    ("Quantitative Trader Intern 2027", "internship"),
    ("Spring Week 2027", "internship"),
    ("Optiver Trading Academy", "internship"),
    ("IMC Prosperity", "competition"),
    ("Codeforces Round 1000 (Div. 2)", "competition"),
    ("Holland Scholarship", "scholarship"),
    ("Machine Learning Summer School", "summer_school"),
    ("Erasmus exchange semester", "exchange"),
    ("ISEP Direct: semester in Spain", "exchange"),
    ("Summer Research Fellowship", "research"),
    ("Quant careers webinar", "event"),
    ("Flow Quant Trading Days 2026", "event"),
    ("Blue Book Traineeships", "internship"),
    ("Career Kickstarter - Trading 2027", "internship"),
    ("Quantitative Developer", "job"),
    ("Something unclear", None),
])
def test_keyword_rules(title, kind):
    assert keyword_kind(title) == kind


@pytest.fixture
def classify():
    return Classify(Classify.Params(model=None))   # rules only


def test_trusted_source_hint_is_kept(classify, ctx):
    item = make_item("Educational Round", source="codeforces", kind="competition")
    assert classify.run([item], ctx)[0].kind == "competition"


def test_untrusted_source_kind_is_reclassified(classify, ctx):
    item = make_item("Quantitative Trader Intern", source="greenhouse:x", kind="job")
    assert classify.run([item], ctx)[0].kind == "internship"


def test_falls_back_to_source_kind_then_description(classify, ctx):
    hinted = make_item("Something unclear", kind="job")
    described = make_item("Something unclear", description="A two-week summer school in finance.")
    out = classify.run([hinted, described], ctx)
    assert [i.kind for i in out] == ["job", "summer_school"]


def test_shipped_examples_load_and_cover_every_kind():
    texts, labels = load_examples(CONFIG / "kind_examples.yaml")
    assert len(texts) == len(labels) >= 80
    assert set(labels) == {"job", "internship", "competition", "scholarship", "exchange",
                           "summer_school", "research", "event"}


def test_rules_agree_with_most_shipped_examples():
    texts, labels = load_examples(CONFIG / "kind_examples.yaml")
    agree = sum(keyword_kind(t) == k for t, k in zip(texts, labels))
    assert agree / len(texts) >= 0.6   # SetFit exists for the rest


def test_unknown_kind_in_examples_rejected(tmp_path):
    path = tmp_path / "k.yaml"
    path.write_text("gig: [a]\n")
    with pytest.raises(ValueError, match="gig"):
        load_examples(path)


def test_fit_without_setfit_is_skipped(ctx):
    try:
        import setfit  # noqa: F401
    except ImportError:
        pass
    else:
        pytest.skip("setfit is installed")
    assert Classify(Classify.Params()).fit(ctx) == {"skipped": "setfit is not installed"}
