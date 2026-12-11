import time
from datetime import date, timedelta

from scout.core.plugin import Candidate, GoalSpec, PlanRequest, PlaybookSpec, StepSpec
from scout_plugins.planners.beam.plugin import Beam, add_months

TODAY = date(2026, 12, 1)
GOAL = GoalSpec("masters", "Funded master's", target_date=date(2028, 9, 1))
PLAYBOOK = PlaybookSpec("funded-masters", "Funded master's abroad", (
    StepSpec("build", kinds=("summer_school", "research"), window=(-21, -12)),
    StepSpec("signal", kinds=("competition",), window=(-15, -6), optional=True),
    StepSpec("fund", kinds=("scholarship",), window=(-12, -2)),
))


def cand(id, kind, deadline, score=0.5, **kw):
    return Candidate(id, id, kind=kind, deadline=deadline, score=score, **kw)


def plan(candidates, fixed=(), **params):
    return Beam(Beam.Params(**params)).plan(PlanRequest(GOAL, PLAYBOOK, tuple(candidates), TODAY, tuple(fixed)))


def test_add_months_keeps_the_day_where_it_can():
    assert add_months(date(2028, 9, 1), -21) == date(2026, 12, 1)
    assert add_months(date(2028, 3, 31), -1) == date(2028, 2, 29)


def test_each_step_takes_an_item_in_its_window_in_deadline_order():
    best = plan([cand("school", "summer_school", date(2027, 3, 1), 0.8),
                 cand("contest", "competition", date(2027, 9, 1), 0.6),
                 cand("eth", "scholarship", date(2027, 12, 15), 0.9),
                 cand("too-early", "scholarship", date(2027, 1, 1), 1.0)])[0]
    assert best.steps == (("build", "school"), ("signal", "contest"), ("fund", "eth")) and best.gaps == ()


def test_a_later_step_never_closes_before_an_earlier_one():
    best = plan([cand("school", "summer_school", date(2027, 8, 1)),
                 cand("early-fund", "scholarship", date(2027, 9, 10), 0.9),
                 cand("late-fund", "scholarship", date(2028, 2, 1), 0.3)])[0]
    assert dict(best.steps)["fund"] in ("late-fund", "early-fund")
    for p in plan([cand("school", "summer_school", date(2027, 8, 1)), cand("fund", "scholarship", date(2027, 9, 10))]):
        deadlines = {"school": date(2027, 8, 1), "fund": date(2027, 9, 10)}
        chosen = [deadlines[i] for i in p.items]
        assert chosen == sorted(chosen)


def test_an_optional_step_may_be_left_out_and_a_missing_one_is_a_gap():
    best = plan([cand("eth", "scholarship", date(2027, 12, 15))])[0]
    assert best.steps == (("build", None), ("signal", None), ("fund", "eth"))
    assert best.gaps == ("build", "signal") and "nothing fits build yet" in best.why


def test_steps_already_done_stay():
    best = plan([cand("old-school", "summer_school", date(2026, 6, 1), status="applied"),
                 cand("school", "summer_school", date(2027, 3, 1), 0.9),
                 cand("eth", "scholarship", date(2027, 12, 15))], fixed=[("build", "old-school")])[0]
    assert dict(best.steps)["build"] == "old-school"


def test_closed_items_are_never_planned_and_the_goal_counts():
    best = plan([cand("a", "scholarship", date(2027, 12, 1), 0.6, status="dismissed"),
                 cand("b", "scholarship", date(2027, 12, 2), 0.5, serves=("masters",)),
                 cand("c", "scholarship", date(2027, 12, 3), 0.6)])[0]
    assert dict(best.steps)["fund"] == "b"                       # 0.5 + the goal bonus beats 0.6


def test_the_paths_differ_and_are_reproducible():
    candidates = [cand(f"s{n}", "summer_school", date(2027, 1 + n, 1), 0.5 + n / 100) for n in range(5)] + \
                 [cand(f"f{n}", "scholarship", date(2027, 11, 1 + n), 0.5 + n / 100) for n in range(5)]
    paths = plan(candidates)
    assert len(paths) == 3 and paths == plan(candidates)
    assert all(len(set(a.items) & set(b.items)) / len(set(a.items) | set(b.items)) <= 0.5
               for i, a in enumerate(paths) for b in paths[i + 1:])


def test_five_hundred_candidates_take_well_under_a_second():
    kinds = ("summer_school", "competition", "scholarship", "research")
    candidates = [cand(f"c{n}", kinds[n % 4], TODAY + timedelta(days=30 + n), (n % 17) / 17) for n in range(500)]
    start = time.perf_counter()
    plan(candidates)
    assert time.perf_counter() - start < 0.5
