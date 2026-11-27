"""Plan maker: plans for the example world and for pipeline worlds (all eight ops) pass the plan check; levels meet
the difficulty mix; overclaims are exact and impossible ones are refused; no paper states an evidence-level answer;
same seed, same plans."""
from __future__ import annotations

import copy
import json
import random
from collections import Counter
from functools import cache
from pathlib import Path

import pytest

from paperbuilder import distract, ops, plancheck, planmake, solve, worldstep
from paperbuilder.schema import read_yaml
from paperbuilder.tests.test_ops_more import GOOD, with_questions
from paperbuilder.tests.test_pipeline import eight_ops_input

ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = Path(__file__).parent / "data"
DATA = read_yaml((ROOT / "examples" / "caching-demo.yaml").read_text(encoding="utf-8"))
WORLD = json.loads((DATA_DIR / "world-caching-demo.json").read_text(encoding="utf-8"))


@cache
def _built(kind: str, seed: int) -> str:
    """A world from the pipeline (solve -> world step -> distractors), as JSON text so each test gets a copy."""
    data = INPUTS[kind]()
    sol, out = solve.solve(data)
    assert all(o.ok for o in out), [o.message for o in out if not o.ok]
    world = worldstep.build(sol.to_json() | {"questions": [o.__dict__ for o in out]}, data, seed)
    return json.dumps({"world": distract.add(world, data, seed), "data": data})


def built(kind: str, seed: int) -> tuple[dict, dict]:
    x = json.loads(_built(kind, seed))
    return x["world"], x["data"]


def _best_on_evidence_level():
    d = copy.deepcopy(GOOD)
    d["questions"][0]["evidence_level"] = False               # q1: a compare question that may be summed up
    d["questions"][1] |= {"evidence_level": True, "overclaiming_papers": 1}
    return d


def _ablation():
    d = with_questions({"id": "q5", "text": "t", "about": {"approach": "AdaptiveCache", "measure": "p99 latency"},
                        "answer": {"op": "compare", "against": {"without": "admission filter"},
                                   "studies": {"improves": 2, "no_effect": 1},
                                   "pooled_change": {"value": -9, "unit": "%"}},
                        "overclaiming_papers": 1})
    d["entities"]["component"] = [{"name": "admission filter", "part_of": "AdaptiveCache"}]
    return d


INPUTS = {"eight": eight_ops_input, "best-ev": _best_on_evidence_level, "ablation": _ablation}


def worlds():
    """(name, world, input): the example world and pipeline worlds over several seeds."""
    yield "fixture", copy.deepcopy(WORLD), copy.deepcopy(DATA)
    for seed in (1, 2, 3):
        yield f"eight-{seed}", *built("eight", seed)
    yield "best-ev-1", *built("best-ev", 1)
    yield "ablation-1", *built("ablation", 1)


def placements(plan):
    for s in plan["sections"]:
        for g in s["paragraphs"]:
            for pl in g["placements"]:
                yield s["name"], g, pl


def levels(plans):
    return {pl["fact"]: pl["level"] for p in plans for _, _, pl in placements(p)}


# ------------------------------------------------------------------ the plan check passes
@pytest.mark.parametrize("seed", [0, 1, 2, 7])
def test_fixture_plans_pass_with_no_problems(seed):
    plans = planmake.make(WORLD, DATA, seed)
    assert plancheck.check(WORLD, plans, DATA) == []
    assert [p["paper"] for p in plans] == list(WORLD["papers"])


@pytest.mark.parametrize("wseed", [1, 2, 3])
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_eight_op_pipeline_worlds_pass(wseed, seed):
    world, data = built("eight", wseed)
    probs = plancheck.check(world, planmake.make(world, data, seed), data)
    assert [str(p) for p in probs if p.level == "error"] == []
    assert [str(p) for p in probs] == []          # no difficulty warnings either, on these worlds


@pytest.mark.parametrize("kind", ["best-ev", "ablation"])
def test_other_pipeline_worlds_pass(kind):
    world, data = built(kind, 1)
    for seed in (0, 1):
        assert plancheck.check(world, planmake.make(world, data, seed), data) == []


# ------------------------------------------------------------------ sections, tables, paragraphs
def test_facts_go_in_sensible_sections():
    for name, world, data in worlds():
        facts = {f["id"]: f for f in world["facts"]}
        for p in planmake.make(world, data, 0):
            names = [s["name"] for s in p["sections"]]
            assert names[:2] == ["abstract", "introduction"] and names[-1] == "conclusion", name
            for sec, _, pl in placements(p):
                kind = facts[pl["fact"]]["kind"]
                if pl.get("part") == 1:
                    assert sec in ("introduction", "method", "experimental_setup"), (name, pl)
                elif kind == "result":
                    assert sec in ("results", "ablation"), (name, pl)
                    if sec == "ablation":
                        assert "results" in names
                elif kind == "setup":
                    assert sec in ("method", "experimental_setup"), (name, pl)
                elif kind == "citation":
                    assert sec in ("introduction", "related_work"), (name, pl)


def test_ablation_results_go_in_ablation_or_results():
    world, data = built("ablation", 1)
    facts = {f["id"]: f for f in world["facts"]}
    secs = {pl["fact"]: sec for p in planmake.make(world, data, 0) for sec, _, pl in placements(p)
            if pl.get("part") != 1}
    q5 = next(q for q in world["questions"] if q["id"] == "q5")
    assert {secs[f] for f in q5["facts"]} <= {"ablation", "results"}
    assert any(facts[f]["without"] for f in q5["facts"])


def test_paragraphs_are_bounded_and_tables_hold_one_study():
    seen_table = False
    for name, world, data in worlds():
        facts = {f["id"]: f for f in world["facts"]}
        for p in planmake.make(world, data, 0):
            for s in p["sections"]:
                for g in s["paragraphs"]:
                    forms = {pl["form"] for pl in g["placements"]}
                    if "table" in forms:
                        seen_table = True
                        assert forms == {"table"}, (name, g["id"])
                        assert len({pl["table"] for pl in g["placements"]}) == 1
                        assert planmake.MIN_ROWS <= len(g["placements"]) <= planmake.MAX_ROWS
                        assert len({facts[pl["fact"]]["study"] for pl in g["placements"]}) == 1
                    else:
                        assert len(g["placements"]) <= planmake.MAX_SENTENCES, (name, g["id"])
    assert seen_table


def test_papers_without_studies_get_a_plan():
    plans = {p["paper"]: p for p in planmake.make(WORLD, DATA, 0)}
    p6 = plans["P6"]
    assert WORLD["papers"]["P6"]["studies"] == []
    assert [s["name"] for s in p6["sections"]][0] == "abstract" and p6["author_claims"] == []


# ------------------------------------------------------------------ difficulty mix
def test_difficulty_mix_is_met_to_rounding():
    """Each level is within 0.6 facts of share x facts (the rounding of whole facts) on these worlds."""
    for name, world, data in worlds():
        mix = data["defaults"]["difficulty"]
        lv = levels(planmake.make(world, data, 0))
        for q in world["questions"]:
            n = len(q["facts"])
            c = Counter(lv[f] for f in q["facts"])
            for level, share in mix.items():
                assert abs(c[level] - share * n) <= 0.6 + 1e-9, (name, q["id"], dict(c))


def test_targets_round_by_largest_remainder():
    mix = DATA["defaults"]["difficulty"]
    t = planmake.targets(mix, 8, random.Random(0))
    assert sum(t.values()) == 8 and t["explicit"] == 3 and t["complex"] == 1 and t["contradictory"] == 1
    assert planmake.targets(mix, 0, random.Random(0)) == dict.fromkeys(mix, 0)


def test_a_question_may_override_the_mix():
    data = copy.deepcopy(DATA)
    data["questions"][0]["difficulty"] = {"explicit": 0.5, "paraphrased": 0.5}
    plans = planmake.make(WORLD, data, 0)
    assert plancheck.check(WORLD, plans, data) == []
    lv = levels(plans)
    assert Counter(lv[f] for f in WORLD["questions"][0]["facts"]) == {"explicit": 4, "paraphrased": 4}


def test_contradictory_only_where_something_seems_to_disagree():
    for name, world, data in worlds():
        plans = planmake.make(world, data, 0)
        over = {(p["paper"], c["question"]) for p in plans for c in p["author_claims"] if c["overclaims"]}
        facts = {f["id"]: f for f in world["facts"]}
        ops_of = {q["id"]: q["answer"]["op"] for q in world["questions"]}
        for p in plans:
            for _, _, pl in placements(p):
                if pl["level"] != "contradictory":
                    continue
                f = facts[pl["fact"]]
                disputed = any(g["kind"] == "citation" and g.get("result") == f["id"] and g["stance"] == "disagrees"
                               for g in world["facts"])
                assert (any((p["paper"], q) in over for q in f["questions"]) or disputed
                        or any(ops_of[q] == "conflict" for q in f["questions"])
                        or f.get("stance") == "disagrees" or f.get("overclaims")), (name, pl)


# ------------------------------------------------------------------ claims and overclaims
def test_overclaim_count_is_exact_and_every_holder_concludes():
    for name, world, data in worlds():
        plans = planmake.make(world, data, 0)
        for q in world["questions"]:
            if q["answer"]["op"] not in ("compare", "best"):
                continue
            facts = {f["id"]: f for f in world["facts"]}
            holders = {world["studies"][facts[f]["study"]]["paper"] for f in q["facts"]
                       if facts[f]["kind"] == "result"}
            claims = {p["paper"]: c for p in plans for c in p["author_claims"] if c["question"] == q["id"]}
            assert set(claims) == holders, (name, q["id"])
            assert sum(c["overclaims"] for c in claims.values()) == int(q.get("overclaiming_papers") or 0)
            for c in claims.values():
                if c["overclaims"]:
                    assert set(c["paragraphs"]) == {"abs-1", "concl-1"}


def _ask_overclaims(world, data, qid, n):
    world, data = copy.deepcopy(world), copy.deepcopy(data)
    next(q for q in world["questions"] if q["id"] == qid)["overclaiming_papers"] = n
    next(q for q in data["questions"] if str(q["id"]) == qid)["overclaiming_papers"] = n
    return world, data


def test_too_many_overclaims_are_refused_with_a_reason():
    world, data = _ask_overclaims(WORLD, DATA, "q1", 2)
    with pytest.raises(ValueError) as e:
        planmake.make(world, data, 0)
    msg = str(e.value)
    assert "q1" in msg and "at most 1" in msg and "its own study shows improves" in msg and "Fix" in msg


def test_best_question_with_one_paper_cannot_overclaim():
    world, data = _ask_overclaims(WORLD, DATA, "q2", 1)      # P5 holds every item: its best is the best known
    with pytest.raises(ValueError, match="at most 0"):
        planmake.make(world, data, 0)


def test_zero_overclaims_where_one_is_possible():
    world, data = _ask_overclaims(WORLD, DATA, "q1", 0)
    plans = planmake.make(world, data, 0)
    assert plancheck.check(world, plans, data) == []
    assert not any(c["overclaims"] for p in plans for c in p["author_claims"])


def test_overclaims_overstate_the_papers_own_numbers():
    plans = {p["paper"]: p for p in planmake.make(WORLD, DATA, 0)}
    [c] = plans["P4"]["author_claims"]                 # S4: AdaptiveCache is not faster than LRU within noise
    assert c["overclaims"] and c["statement"]["direction"] == "improves"
    world, data = built("best-ev", 1)
    over = [c for p in planmake.make(world, data, 0) for c in p["author_claims"] if c["overclaims"]
            and c["question"] == "q2"]
    assert len(over) == 1 and over[0]["statement"]["over"] == "all" and over[0]["statement"]["item"] != "AdaptiveCache"


def test_summary_claim_only_without_evidence_level():
    world, data = built("best-ev", 1)                 # q1 is not on evidence level here
    sums = [c for p in planmake.make(world, data, 0) for c in p["author_claims"] if "studies" in c["statement"]]
    truthful = [c for c in sums if not c["overclaims"]]
    loud = [c for c in sums if c["overclaims"]]        # q1 overclaims once: that paper sums up with a gap
    assert len(truthful) == 1 and truthful[0]["statement"]["pooled_change"]["value"] == -18 and "gap" not in truthful[0]
    assert len(loud) == 1 and loud[0]["statement"]["pooled_change"]["value"] == -18 + loud[0]["gap"]["pooled_change"]
    for name, world, data in worlds():
        ev = {q["id"] for q in world["questions"] if q.get("evidence_level") is True}
        for p in planmake.make(world, data, 0):
            for c in p["author_claims"]:
                if c["question"] in ev:
                    assert "studies" not in c["statement"] and "pooled_change" not in c["statement"]


# ------------------------------------------------------------------ evidence level
def test_no_paper_states_an_evidence_level_answer():
    for name, world, data in worlds():
        plans = planmake.make(world, data, 0)
        chk = plancheck._Checker(world, plans, data, plancheck._Out())
        chk.run()
        for q in world["questions"]:
            if q.get("evidence_level") is True:
                for p in world["papers"]:
                    assert chk._states_answer(p, q) == "", (name, q["id"], p)
                    if q["answer"]["op"] == "best":
                        claims = [c for pl in plans if pl["paper"] == p for c in pl["author_claims"]
                                  if c["question"] == q["id"]]
                        assert not any(c["statement"]["over"] == "all" and c["statement"]["item"] == q["answer"]["item"]
                                       for c in claims)


def test_world_that_states_an_answer_in_one_paper_is_refused():
    world, data = copy.deepcopy(WORLD), copy.deepcopy(DATA)
    world["questions"][1]["evidence_level"] = True           # q2: P5 holds every item, so it states the answer
    data["questions"][1]["evidence_level"] = True
    with pytest.raises(ValueError, match="states its final answer alone"):
        planmake.make(world, data, 0)


def test_a_summarising_comparison_is_left_out_on_evidence_level():
    world = copy.deepcopy(WORLD)
    world["facts"].append({"id": "F9", "kind": "comparison", "role": "background", "questions": [],
                           "results": ["R1", "R2"], "change": {"value": -18, "unit": "%"}})
    plans = planmake.make(world, DATA, 0)
    assert "F9" not in levels(plans)
    assert plancheck.check(world, plans, DATA) == []


# ------------------------------------------------------------------ determinism and file
def test_same_seed_same_plans_other_seed_differs():
    world, data = built("eight", 1)
    a = json.dumps(planmake.make(world, data, 5), sort_keys=True)
    b = json.dumps(planmake.make(copy.deepcopy(world), copy.deepcopy(data), 5), sort_keys=True)
    assert a == b
    assert any(json.dumps(planmake.make(world, data, s), sort_keys=True) != a for s in (6, 7, 8))


def test_make_file(tmp_path):
    wp = tmp_path / "world.json"
    wp.write_text(json.dumps(WORLD), encoding="utf-8")
    out = planmake.make_file(wp, ROOT / "examples" / "caching-demo.yaml", tmp_path / "out" / "plans.json", 3)
    plans = json.loads(out.read_text(encoding="utf-8"))
    assert plans == planmake.make(WORLD, DATA, 3)
    assert plancheck.check(WORLD, plans, DATA) == []


def test_claims_use_only_question_ops():
    for name, world, data in worlds():
        qs = {q["id"]: q for q in world["questions"]}
        for p in planmake.make(world, data, 1):
            for c in p["author_claims"]:
                assert qs[c["question"]]["answer"]["op"] == c["statement"]["op"] in ("compare", "best")
                assert c["statement"].get("direction", "improves") in ops.DIRECTIONS
