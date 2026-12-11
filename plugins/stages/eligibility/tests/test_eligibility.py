import pytest

from scout.testing import TODAY, make_item
from scout_plugins.stages.eligibility.plugin import Eligibility, work_countries


@pytest.fixture
def stage():
    return Eligibility(Eligibility.Params(
        citizenship="BG", levels=["bachelor", "any"], countries=["NL", "CH", "DE", "GB"],
        allow_remote=True, year_of_study=2, graduation_year=2028))


@pytest.mark.parametrize("kw, reason", [
    ({"days": -1}, "expired"),
    ({"title": "Senior Quant Researcher"}, "seniority"),
    ({"title": "Postdoctoral Fellow"}, "seniority"),
    ({"level": ["phd"]}, "level"),
    ({"eligibility": {"citizenship": "US"}}, "citizenship"),
    ({"eligibility": {"clearance": True}}, "clearance"),
    ({"eligibility": {"work_authorization": "US"}}, "work_authorization"),
    ({"eligibility": {"work_authorization": "GB"}}, "work_authorization"),   # no free movement since Brexit
    ({"eligibility": {"no_sponsorship": True}, "country": "US"}, "sponsorship"),
    ({"country": "US"}, "location"),
    ({"eligibility": {"countries": ["US", "SG"]}, "country": "US"}, "location"),
    ({"eligibility": {"year_min": 3}}, "year_of_study"),
    ({"eligibility": {"graduation": [2026, 2027]}}, "graduation_year"),
])
def test_drop_reasons(stage, kw, reason):
    assert stage.reason_to_drop(make_item(**kw), TODAY) == reason


@pytest.mark.parametrize("kw", [
    {},
    {"days": 0},
    {"level": ["bachelor", "master"]},
    {"level": ["phd", "any"]},
    {"eligibility": {"citizenship": "EU"}},
    {"eligibility": {"no_sponsorship": True}, "country": "NL"},
    {"eligibility": {"work_authorization": "CH"}},
    {"country": "US", "remote": True},
    {"eligibility": {"countries": ["US", "GB"]}, "country": "US"},
    {"eligibility": {"year_min": 2, "graduation": [2027, 2029]}},
])
def test_kept(stage, kw):
    assert stage.reason_to_drop(make_item(**kw), TODAY) is None


def test_recurring_items_only_drop_when_expired(stage):
    assert stage.reason_to_drop(make_item("PhD school", source="recurring", level=["phd"], country="US"), TODAY) is None
    assert stage.reason_to_drop(make_item(source="recurring", days=-3), TODAY) == "expired"


def test_run_filters(stage, ctx):
    kept = stage.run([make_item("A"), make_item("Senior B"), make_item("C", country="US")], ctx)
    assert [i.title for i in kept] == ["A"]


def test_remote_not_allowed():
    stage = Eligibility(Eligibility.Params(countries=["NL"], allow_remote=False))
    assert stage.reason_to_drop(make_item(country="US", remote=True), TODAY) == "location"


SCHENGEN = ["AT", "BE", "BG", "CH", "DE", "FR", "NL", "RO"]


@pytest.fixture
def student():
    """A third-year with a GE passport at a university in BG, open to anywhere, flagged."""
    return Eligibility(Eligibility.Params(
        citizenship="GE", study_country="BG", year_of_study=3, graduation_year=2028,
        work_countries=["GE"], visa_free=SCHENGEN + ["RS"], region=SCHENGEN + ["GB", "GE", "RS"],
        drop_no_sponsorship=False, exchanges=["erasmus", "isep", "bilateral"]))


def verdict(stage, item):
    assert stage.reason_to_drop(item, TODAY) is None
    a = stage.assess(item)
    return a.verdict, " | ".join(a.reasons)


@pytest.mark.parametrize("kw, reason", [
    ({"eligibility": {"citizenship": "EU"}}, "citizenship"),
    ({"eligibility": {"citizenship": "BG"}}, "citizenship"),
    ({"eligibility": {"enrolment": "DE"}}, "enrolment"),
    ({"eligibility": {"final_year": True}}, "year_of_study"),
    ({"eligibility": {"year_min": 4}}, "year_of_study"),
    ({"level": ["master"]}, "level"),
    ({"level": ["school"]}, "level"),
    ({"eligibility": {"graduate_role_year": 2027}}, "graduation_year"),
])
def test_student_drops(student, kw, reason):
    assert student.reason_to_drop(make_item(**kw), TODAY) == reason


def test_enrolment_at_an_eu_university_counts(student):
    v, why = verdict(student, make_item(kind="competition", country="DE", eligibility={"enrolment": "EU"}))
    assert v == "eligible" and "you study in BG" in why


def test_internship_abroad_needs_a_permit(student):
    v, why = verdict(student, make_item(kind="internship", country="NL"))
    assert v == "needs_visa" and "work permit" in why


def test_internship_at_home_or_remote_is_fine(student):
    assert verdict(student, make_item(kind="internship", country="GE"))[0] == "eligible"
    assert verdict(student, make_item(kind="job", country="US", remote=True))[0] == "eligible"


def test_short_stays(student):
    assert verdict(student, make_item(kind="summer_school", country="FR"))[0] == "eligible"     # Schengen
    v, why = verdict(student, make_item(kind="summer_school", country="GB"))
    assert v == "needs_visa" and "visitor visa" in why


def test_ambiguous_wording_asks_you_to_check(student):
    v, why = verdict(student, make_item(kind="scholarship", eligibility={"ambiguous_eu": True}))
    assert v == "check_eligibility" and "citizenship" in why
    assert verdict(student, make_item(eligibility={"ambiguous_eu": True, "open_to_all": True}))[0] == "eligible"


def test_programs_aimed_at_you_are_tagged(student, ctx):
    items = student.run([make_item("Scholarship", eligibility={"targets": ["EAP"]}),
                      make_item("Other", kind="internship", country="US")], ctx)
    assert "for_you" in items[0].tags and "eligible" in items[0].tags
    assert items[0].eligibility["verdict"] == "eligible"
    assert {"needs_visa", "outside_region"} <= set(items[1].tags)


def test_verdict_tags_are_replaced_not_stacked(student, ctx):
    item = make_item(kind="internship", country="GE", tags=["needs_visa", "quant"])
    assert student.run([item], ctx)[0].tags == ["quant", "eligible"]


def test_recurring_conflicts_become_checks(student):
    item = make_item(source="recurring", eligibility={"citizenship": "EU"})
    v, why = verdict(student, item)
    assert v == "check_eligibility" and "EU citizens only" in why


def test_graduate_role_for_your_class_is_kept(student):
    assert student.reason_to_drop(make_item(eligibility={"graduate_role_year": 2028}), TODAY) is None


def test_job_without_location_asks_to_check(student):
    v, why = verdict(student, make_item(kind="internship"))
    assert v == "check_eligibility" and "location not stated" in why
    assert verdict(student, make_item(kind="competition"))[0] == "eligible"


def test_work_restrictions_are_flagged_not_dropped(student, ctx):
    refuses = make_item("A", kind="internship", country="NL", eligibility={"no_sponsorship": True})
    needs_auth = make_item("B", kind="job", country="NL", eligibility={"work_authorization": "EU"})
    out = student.run([refuses, needs_auth], ctx)
    assert [i.eligibility["verdict"] for i in out] == ["needs_visa", "needs_visa"]
    assert all("no_sponsorship" in i.tags for i in out)
    assert "will not sponsor" in out[0].eligibility["reasons"][0]
    assert "right to work in EU" in out[1].eligibility["reasons"][0]


def test_visa_support_is_noted_on_visa_items(student):
    v, why = verdict(student, make_item(kind="internship", country="CH", eligibility={"visa_support": True}))
    assert v == "needs_visa" and "visa or travel costs are covered" in why
    assert "covered" not in verdict(student, make_item(kind="internship", country="CH"))[1]


def test_exchange_routes(student, ctx):
    mine = make_item("ISEP exchange", kind="exchange", eligibility={"exchange": ["isep"]})
    other = Eligibility(Eligibility.Params(citizenship="GE", exchanges=["erasmus"]))
    assert verdict(student, mine) == ("eligible", "you can apply through your university (isep)")
    assert "for_you" in student.run([mine], ctx)[0].tags
    assert verdict(other, make_item(eligibility={"exchange": ["isep"]}))[0] == "check_eligibility"


def test_unknown_study_country_never_excludes():
    stage = Eligibility(Eligibility.Params(citizenship="GE"))
    assert stage.reason_to_drop(make_item(eligibility={"enrolment": "EU"}), TODAY) is None


def test_work_countries():
    assert "CH" in work_countries("EU") and "NO" in work_countries("bg")
    assert work_countries("US") == {"US"}
