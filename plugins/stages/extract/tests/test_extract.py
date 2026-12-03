from datetime import date

import pytest

from scout.testing import make_item
from scout_plugins.stages.extract.plugin import Extract, detect_eligibility, detect_levels, pick

TODAY = date(2026, 10, 24)


@pytest.fixture
def extract(monkeypatch):
    monkeypatch.setattr(Extract, "today", staticmethod(lambda: TODAY))
    return Extract(Extract.Params())


@pytest.mark.parametrize("text, expected", [
    ("Applications close 30 November 2026.", date(2026, 11, 30)),
    ("Deadline: 2027-01-15", date(2027, 1, 15)),
    ("Apply by January 5th, 2027 to be considered", date(2027, 1, 5)),
    ("Application deadline 15.12.2026", date(2026, 12, 15)),
    ("Submit before 1st of March", date(2027, 3, 1)),          # year-less: next occurrence
    ("Applications are open until 20 Dec", date(2026, 12, 20)),
    ("No dates mentioned at all.", None),
])
def test_deadline(extract, text, expected):
    item = extract.extract(make_item(description=text), TODAY)
    assert item.deadline == expected


def test_prefers_earliest_future_date(extract):
    text = "Deadline 1 March 2026 (last year). New deadline: 10 January 2027. Final deadline 1 Feb 2027."
    assert extract.extract(make_item(description=text), TODAY).deadline == date(2027, 1, 10)


def test_source_deadline_is_never_overwritten(extract):
    item = make_item(description="Deadline: 2027-01-15", deadline=date(2026, 12, 1))
    assert extract.extract(item, TODAY).deadline == date(2026, 12, 1)


def test_start_date(extract):
    item = extract.extract(make_item(description="The programme starts on 1 July 2027."), TODAY)
    assert item.starts == date(2027, 7, 1)


def test_pick():
    assert pick([], TODAY) is None
    assert pick([date(2026, 1, 1), date(2025, 1, 1)], TODAY) == date(2026, 1, 1)


@pytest.mark.parametrize("text, levels", [
    ("Open to Bachelor's and Master's students", ["bachelor", "master"]),
    ("PhD candidates in statistics", ["phd"]),
    ("Postdoctoral researcher", ["postdoc"]),
    ("Immersive experience in the European Parliament for high-school students.", ["school"]),
    ("Online study fair for secondary students eager to study abroad", ["school"]),
    ("Open to high school pupils and first-year bachelor students", ["bachelor", "school"]),
    ("Pursuing a BS in CS", ["bachelor"]),
    ("We'll ba happy", []),                       # 'ba' in lowercase is not a degree
])
def test_levels(text, levels):
    assert detect_levels(text) == levels


@pytest.mark.parametrize("text, expected", [
    ("Must be a U.S. citizen.", {"citizenship": "US"}),
    ("US citizenship required; active security clearance.", {"citizenship": "US", "clearance": True}),
    ("You must be authorized to work in the United States.", {"work_authorization": "US"}),
    ("We are unable to sponsor visas.", {"no_sponsorship": True}),
    ("Travel and visa expenses will be covered as well.", {"visa_support": True}),
    ("Open to all students worldwide.", {"open_to_all": True}),
    ("Open to second-year students or above.", {"year_min": 2}),
    ("For penultimate year students graduating in 2028", {"year_min": 2, "graduation": [2028, 2028]}),
    ("Graduating between 2027 and 2028", {"graduation": [2027, 2028]}),
    ("EU citizens only", {"citizenship": "EU"}),
    ("Must be a Bulgarian citizen", {"citizenship": "BG"}),
    ("EU citizens pay lower fees; international students are welcome", {"open_to_all": True, "ambiguous_eu": True}),
    ("Open to students enrolled at a European university", {"enrolment": "EU"}),
    ("For students at Bulgarian universities", {"enrolment": "BG"}),
    ("Scholarships for Georgian students", {"targets": ["GE"]}),
    ("Applicants from Eastern Partnership countries", {"targets": ["EAP"]}),
    ("For European students", {"ambiguous_eu": True}),
    ("Erasmus+ exchange with partner universities", {"exchange": ["erasmus", "bilateral"]}),
    ("Spend a semester abroad through ISEP", {"exchange": ["isep"]}),
    ("Individual exchange under a bilateral agreement", {"exchange": ["bilateral"]}),
    ("You must have the right to work in the EU", {"work_authorization": "EU"}),
    ("Open to final-year students", {"final_year": True}),
    ("Graduating between December 2027 and June 2028", {"graduation": [2027, 2028]}),
    ("Class of 2028", {"graduation": [2028, 2028]}),
    ("Planning to graduate in 2027 or 2028, all majors welcome", {"graduation": [2027, 2028]}),
    ("Students graduating in 2028 or later.", {"graduation": [2028, 2100]}),
    ("Career Kickstarter\nJoin as a Graduate Software Engineer. When: 10-14 May, 2027", {}),
    ("Graduate Quantitative Researcher 2027", {"graduate_role_year": 2027}),
    ("New Grad Software Engineer (2028 start)", {"graduate_role_year": 2028}),
    ("A friendly team in Amsterdam", {}),
])
def test_eligibility(text, expected):
    assert detect_eligibility(text) == expected


def test_run_fills_items_and_skips_gliner_without_model(extract, ctx):
    items = extract.run([make_item(description="Apply by 30 November 2026. Bachelor students.")], ctx)
    assert items[0].deadline == date(2026, 11, 30) and items[0].level == ["bachelor"]


def test_gliner_missing_degrades_to_rules(monkeypatch, ctx):
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *args, **kw):
        if name == "gliner":
            raise ImportError("no gliner")
        return real_import(name, *args, **kw)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    stage = Extract(Extract.Params(model="urchade/gliner_multi-v2.1"))
    items = stage.run([make_item(description="no dates")], ctx)
    assert items[0].deadline is None and stage._gliner_unavailable
