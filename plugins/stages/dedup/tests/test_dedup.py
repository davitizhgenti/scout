from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

from scout.testing import make_item
from scout_plugins.stages.dedup.plugin import Dedup, dedup_key, simhash

T0 = datetime(2026, 10, 1, tzinfo=timezone.utc)
TODAY_PLUS = date.today() + timedelta(days=30)


@pytest.fixture
def dedup():
    return Dedup(Dedup.Params())


def seen(item, at=T0):
    item.first_seen = item.last_seen = at
    item.sightings = [{"source": item.source, "url": item.url, "seen_at": at}]
    return item


def test_simhash_is_close_for_near_duplicates():
    a = simhash("Quantitative Trader Intern 2027 Optiver")
    b = simhash("Quantitative Trader Intern - 2027 optiver")
    c = simhash("Senior Backend Engineer Acme")
    assert bin(a ^ b).count("1") == 0
    assert bin(a ^ c).count("1") > 10


def test_dedup_key_separates_glued_years():
    assert simhash(dedup_key(make_item("Trader Intern2027"))) == simhash(dedup_key(make_item("Trader Intern 2027")))


def test_same_url_in_one_batch_merges_sightings(dedup, ctx):
    a = seen(make_item("Quant Intern", url="https://x.com/1", source="greenhouse:x"))
    b = seen(make_item("Quant Intern", url="https://x.com/1", source="remotive"), T0 + timedelta(days=1))
    out = dedup.run([a, b], ctx)
    assert len(out) == 1
    assert [s["source"] for s in out[0].sightings] == ["greenhouse:x", "remotive"]
    assert out[0].first_seen == T0


def test_simhash_match_across_urls_prefers_official_fields(dedup, ctx):
    aggregator = seen(make_item("Quantitative Trader Intern 2027", url="https://agg.com/a", source="remotive",
                                org="Optiver", days=5, location="Amsterdam"))
    official = seen(make_item("Quantitative Trader Intern 2027", url="https://optiver.com/a",
                              source="greenhouse:optiverus", org="Optiver", description="Official text"),
                    T0 + timedelta(days=2))
    out = dedup.run([aggregator, official], ctx)
    assert len(out) == 1
    merged = out[0]
    assert merged.id == aggregator.id                       # existing ID kept
    assert merged.url == "https://optiver.com/a"            # official fields preferred
    assert merged.description == "Official text"
    assert merged.location == "Amsterdam" and merged.deadline == aggregator.deadline   # gaps filled
    assert merged.first_seen == T0


def test_matches_items_already_in_the_store(dedup, ctx, store):
    existing = seen(make_item("Jane Street Estimathon", url="https://js.com/e", org="Jane Street"))
    existing.status = "saved"
    store.save_items([existing])
    store.add_label(existing.id, "saved")
    incoming = seen(make_item("Jane Street Estimathon", url="https://agg.com/e", source="rss:x", org="Jane Street"))
    out = dedup.run([incoming], ctx)
    assert [i.id for i in out] == [existing.id]
    assert out[0].status == "saved"


def test_distinct_items_are_kept(dedup, ctx):
    out = dedup.run([seen(make_item("Quant Trader Intern", org="IMC")),
                     seen(make_item("Software Engineer New Grad", org="IMC"))], ctx)
    assert len(out) == 2 and all(i.simhash is not None for i in out)


def test_cosine_match_needs_same_org_or_close_deadline(dedup, ctx, store):
    store.set_meta("embed.model", "m")
    a = seen(make_item("Summer research programme in AI", url="https://a.org/1", org="EPFL", source="recurring"))
    b = seen(make_item("EPFL summer fellowship for students", url="https://b.org/2", org="EPFL", source="rss:x"))
    c = seen(make_item("Totally different words here", url="https://c.org/3", org="Other", source="rss:x"))
    v = np.array([1.0, 0.0], dtype=np.float32)
    store.put_vectors("m", {a.id: v, b.id: np.array([0.99, 0.141], dtype=np.float32), c.id: v})
    out = dedup.run([a, b, c], ctx)
    assert {i.id for i in out} == {a.id, c.id}   # b merged into a (same org); c differs in org


def test_without_vectors_cosine_is_skipped(dedup, ctx):
    a = seen(make_item("Alpha programme", url="https://a.org/1", org="EPFL"))
    b = seen(make_item("Beta fellowship", url="https://b.org/2", org="EPFL"))
    assert len(dedup.run([a, b], ctx)) == 2


def test_same_title_in_two_offices_of_one_board_stays_separate(dedup, ctx):
    london = seen(make_item("ASIC Engineer", url="https://gh.io/js/1", source="greenhouse:janestreet",
                            org="Jane Street", country="GB"))
    new_york = seen(make_item("ASIC Engineer", url="https://gh.io/js/2", source="greenhouse:janestreet",
                              org="Jane Street", country="US"))
    assert len(dedup.run([new_york, london], ctx)) == 2


def test_cross_source_match_with_conflicting_countries_stays_separate(dedup, ctx):
    a = seen(make_item("Quant Trader Intern", url="https://a.com/1", source="greenhouse:x", org="X", country="NL"))
    b = seen(make_item("Quant Trader Intern", url="https://b.com/1", source="remotive", org="X", country="US"))
    c = seen(make_item("Quant Trader Intern", url="https://c.com/1", source="rss:y", org="X"))
    out = dedup.run([a, b, c], ctx)
    assert [i.id for i in out] == [a.id, b.id]          # c (no country) merges into the nearest match, a


def test_an_updated_posting_replaces_its_old_text(dedup, ctx, store):
    old = seen(make_item("Summer Fellowship", url="https://s.org/1", source="sirop_search", description="old text"))
    store.save_items([old])
    new = seen(make_item("Summer Fellowship", url="https://s.org/1", source="sirop_search",
                         description="new text, deadline 16 December", deadline=TODAY_PLUS), T0 + timedelta(days=1))
    out = dedup.run([new], ctx)
    assert len(out) == 1 and out[0].description.startswith("new text") and out[0].deadline == TODAY_PLUS
    assert out[0].first_seen == T0


def test_an_older_report_does_not_overwrite_a_newer_one(dedup, ctx):
    newer = seen(make_item("Summer Fellowship", url="https://s.org/1", source="x", description="new"), T0 + timedelta(days=2))
    older = seen(make_item("Summer Fellowship", url="https://s.org/1", source="x", description="old"))
    assert dedup.run([newer, older], ctx)[0].description == "new"
