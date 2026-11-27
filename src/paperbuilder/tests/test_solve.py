"""Solve: every answer recomputed from the solved facts equals the given answer; impossible inputs are rejected with
a reason."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from paperbuilder import facts as F
from paperbuilder import ops, solve
from paperbuilder.schema import read_yaml

EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "caching-demo.yaml"
GOOD = read_yaml(EXAMPLE.read_text(encoding="utf-8"))


def with_questions(*qs, **top):
    d = copy.deepcopy(GOOD)
    d["questions"] = list(qs)
    d.update(top)
    return d


def ok(d):
    sol, out = solve.solve(d)
    bad = [f"{o.question}: {o.message}" for o in out if not o.ok]
    assert not bad, bad
    return sol, out


def failed(d, qid):
    _, out = solve.solve(d)
    [o] = [o for o in out if o.question == qid]
    assert not o.ok
    return o.message


def compare(qid, studies, pooled, measure="p99 latency", **extra):
    return {"id": qid, "text": "t", "about": {"approach": "AdaptiveCache", "measure": measure},
            "answer": {"op": "compare", "against": {"approach": "LRU"}, "studies": studies,
                       "pooled_change": {"value": pooled, "unit": "%"}}, **extra}


def test_example_solves():
    sol, out = ok(copy.deepcopy(GOOD))
    assert [o.question for o in out] == ["q1", "q2", "q3"]
    assert len([r for r in sol.results if "q1" in r.questions]) == 8          # 4 studies, 2 results each


@pytest.mark.parametrize("studies,pooled,measure", [
    ({"improves": 3, "no_effect": 1}, -18, "p99 latency"),
    ({"improves": 4}, -35.5, "p99 latency"),
    ({"worsens": 2, "no_effect": 2}, 9, "p99 latency"),
    ({"improves": 1, "no_effect": 2, "worsens": 1}, -2, "p99 latency"),
    ({"no_effect": 3}, 0, "p99 latency"),
    ({"improves": 2, "worsens": 1}, 12, "throughput"),       # higher is better: +12% is an improvement
    ({"improves": 1}, -40, "p99 latency"),
])
def test_compare_answers_recompute(studies, pooled, measure):
    sol, out = ok(with_questions(compare("q1", studies, pooled, measure)))
    got = out[0].recomputed
    assert got["studies"] == {d: studies.get(d, 0) for d in ("improves", "no_effect", "worsens")}
    assert F.rounded(got["pooled_change"]["value"], F.decimals_of(pooled)) == pooled


@pytest.mark.parametrize("studies,pooled,words", [
    ({"improves": 2, "worsens": 2}, -70, "they pool to between -66."),
    ({"improves": 4}, -0.5, "not possible with these studies (4 improves)"),
])
def test_impossible_compare_has_a_reason(studies, pooled, words):
    msg = failed(with_questions(compare("q1", studies, pooled)), "q1")
    assert words in msg and "Change pooled_change" in msg


def test_was_wrongly_rejected_by_random_tries():
    """1 improving study out of 4 can still pool to -60% (the improving study is precise and the others are not)."""
    ok(with_questions(compare("q1", {"improves": 1, "no_effect": 3}, -60)))


@pytest.mark.parametrize("studies", [{"improves": 1, "no_effect": 3}, {"improves": 2, "worsens": 1},
                                     {"no_effect": 2}])
def test_exact_bound_from_both_sides(studies):
    """Just inside the exact bound solves; just outside is rejected."""
    outs = [d for d in ("improves", "no_effect", "worsens") for _ in range(studies.get(d, 0))]
    ends = [ops.box_ends(d, -1, ops.YMAX) for d in outs]
    lo_se, hi_se = ops.se_range(ops.RUNS)
    for upper in (False, True):
        edge = ops.pct(ops.extreme(ends, lo_se, hi_se, upper)[0])
        inside, outside = (edge - 0.3, edge + 0.3) if upper else (edge + 0.3, edge - 0.3)
        ok(with_questions(compare("q1", studies, round(inside, 1))))
        assert "not possible" in failed(with_questions(compare("q1", studies, round(outside, 1))), "q1")


def test_best_spread_over_papers_no_study_has_both_top_two():
    q = {"id": "q2", "text": "t", "about": {"workload": "read-heavy trace", "measure": "throughput"},
         "answer": {"op": "best", "among": "approach", "item": "AdaptiveCache",
                    "margin_over_second": {"value": 6, "unit": "%"}}, "evidence_level": True}
    sol, out = ok(with_questions(q))
    assert out[0].recomputed["item"] == "AdaptiveCache"
    by_value = sorted(sol.results, key=lambda r: -r.value)
    assert by_value[0].study != by_value[1].study


def test_best_lower_is_better():
    q = {"id": "q2", "text": "t", "about": {"measure": "p99 latency"},
         "answer": {"op": "best", "among": "approach", "item": "LRU", "margin_over_second": {"value": 12.5, "unit": "%"}}}
    sol, out = ok(with_questions(q))
    assert min(sol.results, key=lambda r: r.value).about["approach"] == "LRU"


def test_lookup_in_a_given_year():
    q = {"id": "q4", "text": "t", "about": {"study": {"year": 2021}, "approach": "AdaptiveCache",
                                            "workload": "read-heavy trace", "measure": "p99 latency"},
         "answer": {"op": "lookup", "value": 12.4, "unit": "ms", "spread": 0.6}}
    sol, out = ok(with_questions(q))
    [r] = sol.results
    assert (r.value, r.spread, sol.studies[r.study].year) == (12.4, 0.6, 2021)


def test_ablation_compare():
    d = with_questions({"id": "q5", "text": "t", "about": {"approach": "AdaptiveCache", "measure": "p99 latency"},
                        "answer": {"op": "compare", "against": {"without": "admission filter"},
                                   "studies": {"improves": 2}, "pooled_change": {"value": -9, "unit": "%"}}})
    d["entities"]["component"] = [{"name": "admission filter", "part_of": "AdaptiveCache"}]
    sol, _ = ok(d)
    assert sorted(r.without or "-" for r in sol.results) == ["-", "-", "admission filter", "admission filter"]


def test_absent_that_other_facts_answer_is_rejected():
    absent = {"id": "q9", "text": "t", "about": {"approach": "AdaptiveCache", "measure": "p99 latency"},
              "answer": {"op": "absent"}}
    msg = failed(with_questions(compare("q1", {"improves": 2}, -20), absent), "q9")
    assert "already answer this" in msg


def test_same_seed_same_solution_and_other_seed_differs():
    a = json.dumps(solve.solve(copy.deepcopy(GOOD))[0].to_json(), sort_keys=True)
    b = json.dumps(solve.solve(copy.deepcopy(GOOD))[0].to_json(), sort_keys=True)
    c = json.dumps(solve.solve(copy.deepcopy(GOOD) | {"seed": 8})[0].to_json(), sort_keys=True)
    assert a == b != c


def test_values_stay_in_the_measure_range():
    sol, _ = ok(copy.deepcopy(GOOD))
    lat = [r.value for r in sol.results if r.measure == "p99 latency"]
    assert all(0.5 <= v <= 200 for v in lat)


def test_op_without_solver_says_so(monkeypatch):
    """A plugin op that has only its shape check (no solve) is reported, not crashed on."""
    class NoSolver(ops.Op):
        name = "nosolver"
        needs_measure = False

    reg = dict(ops.registry()) | {"nosolver": NoSolver()}
    monkeypatch.setattr(ops, "registry", lambda: reg)
    q = {"id": "q6", "text": "t", "about": {"approach": "AdaptiveCache"}, "answer": {"op": "nosolver"}}
    assert "not solved yet (nosolver questions); comes in a later phase" in failed(with_questions(q), "q6")


def test_input_that_fails_lint_is_not_solved():
    d = copy.deepcopy(GOOD)
    d["questions"][0]["answer"]["op"] = "bestt"
    with pytest.raises(F.Impossible, match="does not pass lint"):
        solve.solve(d)


def test_paper_year_is_the_study_year():
    """A year given as about.paper.year is the study's year, in the solution and in the world."""
    from paperbuilder import worldstep
    q = {"id": "q4", "text": "t", "about": {"paper": {"year": 2022}, "approach": "AdaptiveCache",
                                            "workload": "read-heavy trace", "measure": "p99 latency"},
         "answer": {"op": "lookup", "value": 12.4, "unit": "ms"}}
    d = with_questions(q)
    sol, out = ok(d)
    [r] = sol.results
    assert sol.studies[r.study].year == 2022
    w = worldstep.build(sol.to_json() | {"questions": [o.__dict__ for o in out]}, d, 7)
    assert w["papers"][w["studies"][r.study]["paper"]]["year"] == 2022
