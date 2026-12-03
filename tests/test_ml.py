"""ML stages against real (small) models. Opt-in: SCOUT_ML_TESTS=1, needs the ml extra,
and downloads models on first run."""

import os
from datetime import date
from pathlib import Path

import pytest

from scout.testing import make_item

if not os.environ.get("SCOUT_ML_TESTS"):
    pytest.skip("set SCOUT_ML_TESTS=1 to run the ML tests", allow_module_level=True)
pytest.importorskip("sentence_transformers")

from scout_plugins.stages.classify.plugin import Classify  # noqa: E402
from scout_plugins.stages.dedup.plugin import Dedup  # noqa: E402
from scout_plugins.stages.embed.plugin import Embed  # noqa: E402
from scout_plugins.stages.extract.plugin import Extract  # noqa: E402
from scout_plugins.stages.rank.plugin import Rank  # noqa: E402

SMALL = "sentence-transformers/all-MiniLM-L6-v2"
CONFIG = Path(__file__).resolve().parents[1] / "config"
PROFILE = """# Profile

- Quantitative trading internship in Europe, market making in options and derivatives.

- Summer research fellowship in machine learning or probability at a university lab.
"""


@pytest.fixture(scope="module")
def embed():
    return Embed(Embed.Params(model=SMALL))


def test_embed_caches_items_and_profile(embed, make_ctx, store):
    ctx = make_ctx(profile=PROFILE)
    items = [make_item("Quant Trader Intern"), make_item("Pastry chef")]
    embed.run(items, ctx)
    assert store.vector_ids(SMALL) >= {items[0].id, items[1].id, "__profile__:0", "__profile__:1"}
    assert store.get_meta("embed.profile")["n"] == 2
    vec = store.get_vectors([items[0].id], SMALL)[items[0].id]
    assert vec.shape == (384,) and abs(float(vec @ vec) - 1) < 1e-3


def test_vectors_power_relevance_and_cosine_dedup(embed, make_ctx, store, tmp_path, monkeypatch):
    ctx = make_ctx(profile=PROFILE)
    a = make_item("Options market making internship", url="https://a.com/1", org="Optiver", source="greenhouse:o")
    b = make_item("Internship: market making on options", url="https://b.com/2", org="Optiver", source="remotive")
    c = make_item("Croissant baker wanted", url="https://c.com/3", org="Bakery", source="remotive")
    embed.run([a, b, c], ctx)
    merged = Dedup(Dedup.Params(cosine=0.8)).run([a, b, c], ctx)
    assert {i.id for i in merged} == {a.id, c.id}
    monkeypatch.setattr(Rank, "today", staticmethod(date.today))
    ranked = {i.title: i for i in Rank(Rank.Params(taxonomy=str(CONFIG / "taxonomy.yaml"))).run(merged, ctx)}
    assert ranked["Options market making internship"].why["features"]["relevance"] > \
        ranked["Croissant baker wanted"].why["features"]["relevance"] + 0.3


def test_setfit_trains_and_classifies(make_ctx):
    pytest.importorskip("setfit")
    ctx = make_ctx(base=CONFIG.parent)
    stage = Classify(Classify.Params(model=SMALL, examples=str(CONFIG / "kind_examples.yaml")))
    report = stage.fit(ctx)
    assert report["examples"] >= 80 and (ctx.models_dir / "classify-setfit").exists()
    items = stage.run([make_item("Jane Street Estimathon"), make_item("Women in Trading Insight Programme"),
                       make_item("Quantitative Researcher")], ctx)
    assert items[0].kind == "competition"
    assert all(i.kind is not None for i in items)


def test_gliner_fills_missing_fields(make_ctx):
    pytest.importorskip("gliner")
    stage = Extract(Extract.Params(model="urchade/gliner_small-v2.1", threshold=0.3))
    text = "Submissions accepted through 15 March 2099. Open to PhD students in mathematics."
    items = stage.run([make_item("Research call", description=text)], make_ctx())
    assert items[0].deadline in (date(2099, 3, 15), None)   # the model may miss; it must not break
    assert "phd" in items[0].level                          # rules catch this regardless
