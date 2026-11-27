"""Plan check: the hand-made plans for the example world pass; one broken copy per rule is caught (docs/plan.md)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from paperbuilder import plancheck
from paperbuilder.schema import read_yaml

ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = Path(__file__).parent / "data"
DATA = read_yaml((ROOT / "examples" / "caching-demo.yaml").read_text(encoding="utf-8"))
WORLD = json.loads((DATA_DIR / "world-caching-demo.json").read_text(encoding="utf-8"))
PLANS = json.loads((DATA_DIR / "d-plans-caching-demo.json").read_text(encoding="utf-8"))


def run(plans=None, world=None, data=None):
    return plancheck.check(world or WORLD, PLANS if plans is None else plans, data or DATA)


def errors(probs):
    return [str(p) for p in probs if p.level == "error"]


def plans():
    return copy.deepcopy(PLANS)


def plan(ps, pid):
    return next(p for p in ps if p["paper"] == pid)


def para(p, gid):
    return next(g for s in p["sections"] for g in s["paragraphs"] if g["id"] == gid)


def caught(probs, *words):
    errs = errors(probs)
    assert any(all(w in e for w in words) for e in errs), errs


def test_hand_made_plans_pass():
    assert run() == []


def test_schema_error():
    ps = plans()
    para(plan(ps, "P1"), "res-1")["placements"][0]["form"] = "figure"
    ps[0]["sections"][0]["name"] = "summary"
    probs = run(ps)
    caught(probs, "P1", "does not follow plan.schema.json", "figure")
    caught(probs, "summary")


def test_distributed_needs_a_part_by_schema():
    ps = plans()
    del para(plan(ps, "P2"), "setup-1")["placements"][0]["part"]
    caught(run(ps), "P2", "plan.schema.json")


def test_missing_evidence_fact():
    ps = plans()
    para(plan(ps, "P1"), "res-1")["placements"].pop(0)        # R1
    caught(run(ps), "R1", "placed nowhere", "P1")


def test_fact_placed_twice():
    ps = plans()
    para(plan(ps, "P1"), "concl-1")["placements"].append(
        {"fact": "R1", "form": "sentence", "level": "explicit", "questions": ["q1"]})
    caught(run(ps), "R1 is placed 2 times")


def test_result_in_the_wrong_paper():
    ps = plans()
    moved = para(plan(ps, "P1"), "res-1")["placements"].pop(0)
    para(plan(ps, "P2"), "res-1")["placements"].append(moved)
    caught(run(ps), "R1 (result) belongs to paper P1, not P2")


def test_distributed_fact_in_one_section():
    ps = plans()
    p2 = plan(ps, "P2")
    part1 = para(p2, "setup-1")["placements"].pop()
    para(p2, "res-1")["placements"].append(part1)
    caught(run(ps), "both parts of R4 are in the section results")


def test_distributed_fact_with_one_part():
    ps = plans()
    para(plan(ps, "P2"), "setup-1")["placements"].pop()
    caught(run(ps), "R4", "exactly two placements")


def test_distractor_placed_twice():
    ps = plans()
    para(plan(ps, "P6"), "intro-1")["placements"].append(
        {"fact": "F1", "form": "sentence", "level": "explicit", "questions": []})
    caught(run(ps), "F1 is placed 2 times")


def test_unknown_ids():
    ps = plans()
    para(plan(ps, "P1"), "res-1")["placements"].append(
        {"fact": "R99", "form": "sentence", "level": "explicit", "questions": ["q1"]})
    plan(ps, "P1")["author_claims"][0]["question"] = "q9"
    ps.append({"format": "paperbuilder.plan/1", "paper": "P42",
               "sections": [{"name": "abstract", "paragraphs": [{"id": "a", "placements": []}]}],
               "author_claims": []})
    probs = run(ps)
    caught(probs, "R99 is not a fact of the world")
    caught(probs, "q9 is not a question of the world")
    caught(probs, "P42 is not a paper of the world")


def test_missing_plan_and_wrong_question_list():
    ps = [p for p in plans() if p["paper"] != "P9"]
    para(plan(ps, "P1"), "res-1")["placements"][0]["questions"] = ["q2"]
    probs = run(ps)
    caught(probs, "paper P9 has no plan")
    caught(probs, "R1", "lists questions ['q2']")


def test_sections_out_of_order():
    ps = plans()
    p1 = plan(ps, "P1")
    p1["sections"][0], p1["sections"][1] = p1["sections"][1], p1["sections"][0]
    caught(run(ps), "sections are out of order")


def test_evidence_level_answer_stated_by_a_claim():
    ps = plans()
    plan(ps, "P1")["author_claims"][0]["statement"]["pooled_change"] = {"value": -18, "unit": "%"}
    caught(run(ps), "q1", "P1 states its final answer alone", "sums up all studies")


def test_evidence_level_answer_stated_by_one_paper_holding_every_study():
    w = copy.deepcopy(WORLD)
    for s in ("S2", "S3", "S4"):
        w["studies"][s]["paper"] = "P1"
    ps = plans()
    for pid in ("P2", "P3", "P4"):
        p = plan(ps, pid)
        for s in p["sections"]:
            for g in s["paragraphs"]:
                keep = [x for x in g["placements"] if not x["fact"].startswith("R")]
                para(plan(ps, "P1"), "res-1")["placements"] += [
                    x | {"level": "explicit"} for x in g["placements"] if x["fact"].startswith("R")
                    and x.get("part", 2) == 2]
                for x in para(plan(ps, "P1"), "res-1")["placements"]:
                    x.pop("part", None)
                g["placements"] = keep
    caught(run(ps, world=w), "P1 states its final answer alone", "its own results give the whole answer")


def test_best_evidence_level_answer_stated_in_one_paper():
    w = copy.deepcopy(WORLD)
    next(q for q in w["questions"] if q["id"] == "q2")["evidence_level"] = True
    probs = run(world=w)
    caught(probs, "q2", "P5", "its own results give the whole answer")
    caught(probs, "q2", "P5", "names AdaptiveCache as the best known")


def test_wrong_overclaim_count():
    ps = plans()
    plan(ps, "P4")["author_claims"] = []
    caught(run(ps), "0 paper(s) overclaim on q1", "overclaiming_papers is 1")


def test_overclaim_that_does_not_overstate():
    ps = plans()
    plan(ps, "P4")["author_claims"][0]["overclaims"] = False      # the overclaim moves to P1, whose study improves
    plan(ps, "P1")["author_claims"][0]["overclaims"] = True
    probs = run(ps)
    caught(probs, "P1", "C1", "does not overstate", "its own studies show improves")
    caught(probs, "P4", "C1", "says more or other than", "no_effect")


def test_best_claim_over_own_results():
    ps = plans()
    plan(ps, "P5")["author_claims"][0]["statement"] = {"op": "best", "item": "LRU", "over": "own"}
    caught(run(ps), "P5", "the best in its own results is AdaptiveCache")
    plan(ps, "P5")["author_claims"][0]["statement"]["item"] = "Nonesuch"
    caught(run(ps), "Nonesuch is not a named approach")


def test_table_mixing_studies():
    ps = plans()
    w = copy.deepcopy(WORLD)
    w["studies"]["S6"] = {"id": "S6", "paper": "P5", "year": 2019, "runs": 5, "question": None}
    w["papers"]["P5"]["studies"].append("S6")
    r = copy.deepcopy(next(f for f in w["facts"] if f["id"] == "R10"))
    r.update(id="R14", study="S6", role="background", questions=[])
    w["facts"].append(r)
    para(plan(ps, "P5"), "res-1")["placements"].append(
        {"fact": "R14", "form": "table", "table": "T1", "level": "explicit", "questions": []})
    caught(run(ps, world=w), "table T1 mixes results of studies S5, S6")


def test_table_only_for_results():
    ps = plans()
    para(plan(ps, "P5"), "setup-1")["placements"][0] |= {"form": "table", "table": "T2"}
    caught(run(ps), "F1 is a setup fact; only result facts go in tables")


def test_levels_off_mix_is_a_warning_not_an_error():
    ps = plans()
    for p in ps:
        for s in p["sections"]:
            for g in s["paragraphs"]:
                for x in g["placements"]:
                    if "q1" in x["questions"] and x["level"] in ("paraphrased", "complex", "contradictory"):
                        x["level"] = "explicit"
    probs = run(ps)
    assert errors(probs) == []
    warned = {p.where.split(" › ")[-1] for p in probs if p.level == "warning"}
    assert warned == {"explicit", "paraphrased"}, probs        # 6 explicit vs 3.2; 0 paraphrased vs 1.6
    assert all("q1" in p.where for p in probs)


def test_levels_follow_a_question_override():
    data = copy.deepcopy(DATA)
    data["questions"][1]["difficulty"] = {"explicit": 1.0}
    probs = run(data=data)
    assert errors(probs) == []
    assert {p.where for p in probs} == {"questions › q2 › difficulty › explicit"}   # 2 of 5 vs 5 (slack 1)
