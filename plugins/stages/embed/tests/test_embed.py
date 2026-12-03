"""Embed without the ML stack: its text helpers, and that it degrades to a no-op.
Real embeddings are covered by the opt-in tests/test_ml.py."""

import builtins

from scout_plugins.stages.embed.plugin import Embed, item_text, profile_paragraphs
from scout.testing import make_item

PROFILE = """# Profile

## About me

- Third-year computer science and economics student.
- Short.

Quantitative trading internship in Europe, market making in options.
"""


def test_profile_paragraphs_keep_content_and_drop_headings():
    paragraphs = profile_paragraphs(PROFILE)
    assert paragraphs == ["Third-year computer science and economics student.",
                          "Quantitative trading internship in Europe, market making in options."]


def test_item_text_starts_with_title_and_org_and_cuts_the_description():
    item = make_item("Quant Intern", org="IMC", description="x" * 1000)
    text = item_text(item, chars=50)
    assert text.startswith("Quant Intern. IMC. ") and len(text) == len("Quant Intern. IMC. ") + 50


def test_without_sentence_transformers_items_pass_through(ctx, monkeypatch, store):
    real_import = builtins.__import__

    def no_ml(name, *args, **kw):
        if name == "sentence_transformers":
            raise ImportError("not installed")
        return real_import(name, *args, **kw)

    monkeypatch.setattr(builtins, "__import__", no_ml)
    items = [make_item("A"), make_item("B")]
    stage = Embed(Embed.Params())
    assert stage.run(items, ctx) == items and stage._unavailable
    assert store.get_meta("embed.model") is None          # nothing written
