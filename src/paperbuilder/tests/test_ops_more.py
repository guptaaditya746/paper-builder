"""Trend, list, count and conflict: solved answers recompute to the given ones, impossible inputs are rejected with a
reason and a fix, and the same input and seed give the same facts."""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import pytest

from paperbuilder import facts as F
from paperbuilder import lint, solve
from paperbuilder.schema import read_yaml

EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "caching-demo.yaml"
GOOD = read_yaml(EXAMPLE.read_text(encoding="utf-8"))
GOOD["entities"]["workload"] += ["mixed trace", "scan-heavy trace"]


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


def same_twice(d):
    a = json.dumps(solve.solve(copy.deepcopy(d))[0].to_json(), sort_keys=True)
    b = json.dumps(solve.solve(copy.deepcopy(d))[0].to_json(), sort_keys=True)
    c = json.dumps(solve.solve(copy.deepcopy(d) | {"seed": 99})[0].to_json(), sort_keys=True)
    assert a == b != c


def q_of(qid, about, **answer):
    return {"id": qid, "text": "t", "about": about, "answer": answer}


# ------------------------------------------------------------------ trend
def trend(qid="q5", direction="falling", a=2016, b=2024, about=None, **extra):
    q = q_of(qid, about or {"workload": "read-heavy trace", "measure": "p99 latency"},
             op="trend", direction=direction, **{"from": a, "to": b})
    return q | extra


@pytest.mark.parametrize("direction,measure,a,b,papers", [
    ("falling", "p99 latency", 2016, 2024, 4),
    ("rising", "throughput", 2015, 2025, 4),
    ("flat", "p99 latency", 2018, 2022, 3),
    ("rising", "p99 latency", 2020, 2021, 2),          # two points in two neighbouring years
    ("falling", "energy per request", 2016, 2021, 6),  # every year from 2016 to 2021 used
    ("flat", "throughput", 2015, 2025, 8),
])
def test_trend_recomputes(direction, measure, a, b, papers):
    q = trend(direction=direction, a=a, b=b, about={"workload": "read-heavy trace", "measure": measure},
              papers_per_question=papers)
    sol, out = ok(with_questions(q))
    got = out[0].recomputed
    assert (got["direction"], got["from"], got["to"], got["points"]) == (direction, a, b, papers)
    rs = sorted(sol.results, key=lambda r: sol.studies[r.study].year)
    years = [sol.studies[r.study].year for r in rs]
    assert len(set(years)) == len(years) == papers and len({r.study for r in rs}) == papers
    lo, hi = GOOD_RANGE[measure]
    assert all(lo <= r.value <= hi for r in rs)
    steps = [r2.value - r1.value for r1, r2 in zip(rs, rs[1:])]
    if direction == "rising":
        assert all(s > 0 for s in steps)
    elif direction == "falling":
        assert all(s < 0 for s in steps)


GOOD_RANGE = {"p99 latency": (0.5, 200), "throughput": (100, 5e6), "energy per request": (0.001, 50)}


def test_trend_noise_rule():
    """flat: the first-to-last change lies within 1.96 se; rising: beyond it."""
    for direction in ("flat", "rising"):
        sol, out = ok(with_questions(trend(direction=direction)))
        got = out[0].recomputed
        y = math.log(1 + got["total_change"]["value"] / 100)
        assert (abs(y) > got["noise"]) == (direction == "rising")


def test_trend_over_paper_year():
    q = trend(direction="rising")
    q["answer"]["over"] = "paper.year"
    sol, out = ok(with_questions(q))
    assert all(s.paper["year"] == s.year for s in sol.studies.values())
    assert out[0].recomputed["from"] == 2016


def test_trend_with_fixed_runs():
    q = trend(direction="falling", about={"approach": "LRU", "study": {"runs": 3}, "measure": "p99 latency"})
    sol, _ = ok(with_questions(q))
    assert {s.runs for s in sol.studies.values()} == {3}


def test_trend_needs_enough_years():
    with pytest.raises(F.Impossible, match="(?s)needs 4 distinct years.*set papers_per_question: 3 or less"):
        solve.solve(with_questions(trend(a=2016, b=2018)))


def test_trend_year_fixed_in_about_is_rejected():
    q = trend(about={"study": {"year": 2019}, "measure": "p99 latency"})
    with pytest.raises(F.Impossible, match="remove year from about › study"):
        solve.solve(with_questions(q))


def test_trend_in_a_too_narrow_range_is_rejected():
    d = with_questions(trend(direction="rising", about={"measure": "hit ratio"}))
    d["entities"]["measure"].append({"name": "hit ratio", "unit": "%", "better": "higher", "range": [90, 90.1]})
    msg = failed(d, "q5")
    assert "too narrow for a rising trend" in msg and "widen the measure's range" in msg
    d["questions"][0]["answer"]["direction"] = "flat"
    ok(d)


def test_trend_that_other_results_match_is_rejected():
    lookup = q_of("q4", {"study": {"year": 2021}, "approach": "AdaptiveCache", "workload": "read-heavy trace",
                         "measure": "p99 latency"}, op="lookup", value=12.4, unit="ms")
    msg = failed(with_questions(lookup, trend()), "q5")
    assert "1 result(s) made for other questions already match" in msg and "more specific" in msg


def test_trend_is_deterministic():
    same_twice(with_questions(trend(direction="rising"), trend("q6", "flat", about={"measure": "throughput"})))


# ------------------------------------------------------------------ list
def listq(qid="q6", items=("read-heavy trace", "mixed trace", "scan-heavy trace"), of="workload", about=None, **x):
    return q_of(qid, about if about is not None else {"approach": "AdaptiveCache"}, op="list", of=of,
                items=list(items)) | x


@pytest.mark.parametrize("q", [
    listq(),                                                              # no measure: the first known one
    listq(about={"approach": "LRU", "measure": "throughput"}),
    listq(items=["read-heavy trace"]),
    listq(papers_per_question=2),                                         # 3 items over 2 papers
    listq(of="approach", items=["AdaptiveCache", "LRU", "ARC"], about={"workload": "mixed trace"}),
    listq(of="measure", items=["p99 latency", "throughput"], about={"approach": "LRU"}),
    listq(about={"approach": "AdaptiveCache", "study": {"year": 2020}}),
])
def test_list_recomputes(q):
    sol, out = ok(with_questions(q))
    assert sorted(out[0].recomputed["items"]) == sorted(q["answer"]["items"])
    papers = q.get("papers_per_question", 4)
    assert len(sol.studies) == min(papers, len(q["answer"]["items"]))


def test_list_without_measure_uses_the_first_known_measure():
    sol, _ = ok(with_questions(listq()))
    assert {r.measure for r in sol.results} == {"p99 latency"}
    assert all(0.5 <= r.value <= 200 for r in sol.results)


def test_list_with_items_other_questions_already_add():
    best = q_of("q2", {"workload": "read-heavy trace", "measure": "throughput"}, op="best", among="approach",
                item="AdaptiveCache", margin_over_second={"value": 6, "unit": "%"})
    ok(with_questions(best, listq(about={"approach": "AdaptiveCache", "measure": "throughput"})))
    msg = failed(with_questions(best, listq(items=["mixed trace"],
                                            about={"approach": "AdaptiveCache", "measure": "throughput"})), "q6")
    assert 'already add "read-heavy trace" to this list' in msg and "add them to items" in msg


def test_list_of_a_kind_results_are_not_about():
    d = with_questions(listq(of="component", items=["admission filter"]))
    assert any("cannot list it" in p.message for p in lint.lint(d) if p.level == "error")


def test_list_is_deterministic():
    same_twice(with_questions(listq()))


# ------------------------------------------------------------------ count
def countq(qid="q7", of="study", n=3, about=None, **x):
    return q_of(qid, about or {"approach": "LRU", "measure": "throughput"}, op="count", of=of, n=n) | x


@pytest.mark.parametrize("q,studies", [
    (countq(), 3),
    (countq(of="paper", n=4), 4),
    (countq(n=1), 1),
    (countq(of="workload", n=6), 4),                                      # 6 workloads over 4 papers
    (countq(of="measure", n=2, about={"approach": "LRU"}), 2),
    (countq(of="approach", n=2, about={"workload": "mixed trace"}), 2),   # no measure: the first known one
    (countq(n=2, about={"approach": "LRU", "study": {"year": 2019}, "measure": "p99 latency"}), 2),
    (countq(n=0), 0),
])
def test_count_recomputes(q, studies):
    sol, out = ok(with_questions(q))
    assert out[0].recomputed["n"] == q["answer"]["n"]
    assert len(sol.studies) == studies


def test_count_counts_what_other_questions_already_add():
    best = q_of("q2", {"workload": "read-heavy trace", "measure": "throughput"}, op="best", among="approach",
                item="AdaptiveCache", margin_over_second={"value": 6, "unit": "%"})
    sol, out = ok(with_questions(best, countq(of="workload", n=3, about={"approach": "AdaptiveCache",
                                                                         "measure": "throughput"})))
    assert len([r for r in sol.results if "q7" in r.questions]) == 2      # read-heavy trace comes from q2


@pytest.mark.parametrize("q", [countq(of="workload", n=3), countq(of="measure", n=2, about={"approach": "LRU"})])
def test_count_keeps_the_entities_it_adds(q):
    """Entities count adds (new workloads, picked measures) are in the solution, not only in its results: they were
    once made on the solution before the trial copy replaced it, and the world named them by their ids."""
    sol, _ = ok(with_questions(q))
    used = {e for r in sol.results for e in [*r.about.values(), r.measure]}
    assert used - set(sol.entities) == set()


def test_count_of_zero_that_other_results_match_is_rejected():
    lookup = q_of("q4", {"study": {"year": 2021}, "approach": "LRU", "workload": "read-heavy trace",
                         "measure": "throughput"}, op="lookup", value=1200, unit="req/s")
    msg = failed(with_questions(lookup, countq(n=0)), "q7")
    assert "already give 1 studys here, more than 0" in msg and "change about" in msg


def test_count_of_more_measures_than_known_is_rejected():
    msg = failed(with_questions(countq(of="measure", n=7, about={"approach": "LRU"})), "q7")
    assert "only 6 measures are known" in msg and "or lower n" in msg


def test_count_of_studies_may_filter_by_study_fields():
    d = with_questions(countq(about={"study": {"year": 2019}, "measure": "throughput"}))
    assert not [p for p in lint.lint(d) if p.level == "error"]


def test_count_is_deterministic():
    same_twice(with_questions(countq(of="workload", n=5)))


# ------------------------------------------------------------------ conflict
def conflictq(qid="q8", values=((9.8, "ms"), (21.5, "ms")), about=None, **x):
    about = about or {"approach": "AdaptiveCache", "workload": "scan-heavy trace", "measure": "p99 latency"}
    return q_of(qid, about, op="conflict", values=[{"value": v, "unit": u} for v, u in values], cited=True) | x


def intervals_apart(sol):
    a, b = sol.results
    ra, rb = sol.studies[a.study].runs, sol.studies[b.study].runs
    return abs(a.value - b.value) > F.Z * (a.spread / math.sqrt(ra) + b.spread / math.sqrt(rb))


@pytest.mark.parametrize("q", [
    conflictq(),
    conflictq(values=((21.5, "ms"), (9.8, "ms"))),
    conflictq(values=((12.0, "ms"), (13.5, "ms"))),
    conflictq(values=((1200, "req/s"), (1650, "req/s")), about={"approach": "LRU", "measure": "throughput"}),
    conflictq(about={"approach": "LRU", "study": {"runs": 3}, "measure": "p99 latency"}),
])
def test_conflict_recomputes(q):
    sol, out = ok(with_questions(q))
    assert out[0].recomputed["pairs"] == [sorted(v["value"] for v in q["answer"]["values"])]
    assert len({r.study for r in sol.results}) == 2 and intervals_apart(sol)
    a, b = sol.results
    assert a.about == b.about and a.measure == b.measure


def test_conflict_too_close_is_rejected():
    msg = failed(with_questions(conflictq(values=((10.0, "ms"), (10.1, "ms")))), "q8")
    assert "too close to disagree" in msg and "move the values more than" in msg


def test_conflict_is_deterministic():
    same_twice(with_questions(conflictq()))


# ------------------------------------------------------------------ all ops together
def test_all_eight_ops_solve_together():
    qs = copy.deepcopy(GOOD["questions"]) + [
        q_of("q4", {"study": {"year": 2021}, "approach": "AdaptiveCache", "workload": "read-heavy trace",
                    "measure": "p99 latency"}, op="lookup", value=12.4, unit="ms", spread=0.6),
        trend(direction="falling", about={"workload": "mixed trace", "measure": "p99 latency"}),
        listq(about={"approach": "AdaptiveCache", "measure": "throughput"}),
        countq(of="study", n=3, about={"approach": "LRU", "measure": "energy per request"}),
        conflictq(),
    ]
    d = with_questions(*qs)
    sol, out = ok(d)
    assert sorted(o.op for o in out) == sorted(["compare", "best", "absent", "lookup", "trend", "list", "count",
                                                "conflict"])
    assert all(o.message == "recomputed answer equals the given answer" for o in out)
    same_twice(d)
