"""solve -> world step -> distractors and background, with all eight ops: the added facts change no answer."""
from __future__ import annotations

import copy

import pytest

from paperbuilder import distract, formats, lint, ops, solve, worldstep
from paperbuilder.solve import SolveCtx
from paperbuilder.tests.test_ops_more import GOOD, conflictq, countq, listq, q_of, trend, with_questions

NEW_OPS = ("trend", "list", "count", "conflict")


def eight_ops_input():
    qs = copy.deepcopy(GOOD["questions"]) + [
        q_of("q4", {"study": {"year": 2021}, "approach": "AdaptiveCache", "workload": "read-heavy trace",
                    "measure": "p99 latency"}, op="lookup", value=12.4, unit="ms", spread=0.6),
        trend(direction="falling", about={"workload": "mixed trace", "measure": "p99 latency"}),
        listq(about={"approach": "AdaptiveCache", "measure": "throughput"}),
        countq(of="study", n=3, about={"approach": "LRU", "measure": "energy per request"}),
        conflictq(),
    ]
    return with_questions(*qs)


def recomputed(world, data):
    """{question id: recomputed answer} for every question, read from all result facts of the world."""
    _, ctx = lint.check(data)
    sc = SolveCtx(ctx, int(data["seed"]))
    sol = formats.solution_from_world(world)
    return {str(q["id"]): ops.registry()[q["answer"]["op"]].recompute(sc, q, sol) for q in data["questions"]}


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_distractors_and_background_leave_new_op_answers_unchanged(seed):
    data = eight_ops_input()
    sol, out = solve.solve(data)
    assert all(o.ok for o in out), [o.message for o in out if not o.ok]
    world = worldstep.build(sol.to_json() | {"questions": [o.__dict__ for o in out]}, data, seed)
    before = recomputed(world, data)
    full = distract.add(world, data, seed)
    after = recomputed(full, data)

    # the step really added facts, including distractors aimed at the four new ops
    added = [f for f in full["facts"] if f["role"] in ("distractor", "background")]
    aimed = {f["near_miss_of"] for f in added if f["role"] == "distractor"}
    by_op = {str(q["id"]): q["answer"]["op"] for q in data["questions"]}
    assert {by_op[q] for q in aimed} >= set(NEW_OPS)

    # every answer is read the same before and after, and still equals the given answer
    for q in data["questions"]:
        qid, op = str(q["id"]), q["answer"]["op"]
        assert after[qid] == before[qid], f"{qid} ({op}) changed"
        assert ops.registry()[op].differences(q["answer"], after[qid]) == [], qid
    assert formats.recheck(full, data) == {}
    assert formats.validate(full, "world") == []


def test_fake_writer_drafts_pass_the_check_step_and_fill():
    """write (FakeWriter) -> check -> fill on the example world's plans: no problems, valid papers, exact spans."""
    import json
    from pathlib import Path

    from paperbuilder import checkstep, write
    here = Path(__file__).parent / "data"
    world = json.loads((here / "world-caching-demo.json").read_text(encoding="utf-8"))
    plans = json.loads((here / "d-plans-caching-demo.json").read_text(encoding="utf-8"))
    for d, p in zip(write.draft_all(plans, world, write.FakeWriter()), plans):
        assert [str(x) for x in checkstep.problems(d, p, world)] == [], p["paper"]
        paper = checkstep.fill(d, p, world)
        assert formats.validate(paper, "paper") == [], p["paper"]


def chain(overclaiming: int, seed: int):
    """The whole chain for the eight-op input with q1 a compare question that is NOT evidence-level."""
    from paperbuilder import planmake, write
    data = eight_ops_input()
    for q in data["questions"]:
        if q["id"] == "q1":
            q["evidence_level"], q["overclaiming_papers"] = False, overclaiming
    sol, out = solve.solve(data)
    w = distract.add(worldstep.build(sol.to_json() | {"questions": [o.__dict__ for o in out]}, data, seed),
                     data, seed)
    plans = planmake.make(w, data, seed)
    return data, w, plans, write.draft_all(plans, w, write.FakeWriter())


def summing_claims(plans):
    return [(i, c) for i, p in enumerate(plans) for c in p["author_claims"]
            if c["question"] == "q1" and "pooled_change" in c["statement"]]


@pytest.mark.parametrize("overclaiming", [0, 1])
@pytest.mark.parametrize("seed", [1, 2])
def test_non_evidence_compare_claim_numbers_pass_the_check(overclaiming, seed):
    from paperbuilder import checkstep, plancheck
    data, w, plans, drafts = chain(overclaiming, seed)
    assert [str(x) for x in plancheck.check(w, plans, data) if x.level == "error"] == []
    claims = summing_claims(plans)
    truthful = [c for _, c in claims if not c["overclaims"]]
    loud = [c for _, c in claims if c["overclaims"]]
    assert len(truthful) == 1 and len(loud) == overclaiming
    for c in loud:                               # the overclaim's numbers overstate by the recorded gap
        assert c["gap"]["pooled_change"] < 0 and c["statement"]["studies"]["no_effect"] == 0
    for d, p in zip(drafts, plans):
        assert [str(x) for x in checkstep.problems(d, p, w)] == [], p["paper"]
        assert formats.validate(checkstep.fill(d, p, w), "paper") == []


def _claim_number(drafts, i, claim_id, field):
    return next(k for k, n in drafts[i]["numbers"].items() if n["fact"] == claim_id and n["field"] == field)


@pytest.mark.parametrize("overclaims", [False, True])
def test_wrong_claim_number_is_caught(overclaims):
    from paperbuilder import checkstep
    _, w, plans, drafts = chain(1, 1)
    i, c = next((i, c) for i, c in summing_claims(plans) if c["overclaims"] == overclaims)
    k = _claim_number(drafts, i, c["id"], "pooled_change")
    drafts[i]["numbers"][k]["value"] += 3
    drafts[i]["numbers"][k]["text"] = str(drafts[i]["numbers"][k]["value"])
    probs = checkstep.problems(drafts[i], plans[i], w)
    assert any(x.check == "claim-number" for x in probs), [str(x) for x in probs]


def test_plan_and_draft_agreeing_on_a_wrong_number_is_caught():
    """The plan and the draft both say 3 improving studies more than the world has: recomputed from the world, wrong."""
    import copy

    from paperbuilder import checkstep, write
    _, w, plans, drafts = chain(0, 1)
    [(i, c)] = summing_claims(plans)
    plan = copy.deepcopy(plans[i])
    pc = next(x for x in plan["author_claims"] if x["id"] == c["id"])
    pc["statement"]["studies"]["improves"] += 3
    k = _claim_number(drafts, i, c["id"], "studies.improves")
    drafts[i]["numbers"][k]["value"] += 3
    drafts[i]["numbers"][k]["text"] = str(drafts[i]["numbers"][k]["value"])
    drafts[i]["plan_sha256"] = write.plan_sha256(plan)
    probs = checkstep.problems(drafts[i], plan, w)
    assert any(x.check == "claim-number" and "recomputed from the world" in x.message for x in probs)


def test_gap_on_a_truthful_claim_and_a_gap_toward_worse_are_rejected():
    import copy

    from paperbuilder import plancheck
    data, w, plans, _ = chain(1, 1)
    claims = summing_claims(plans)
    bad = copy.deepcopy(plans)
    i, c = next((i, c) for i, c in claims if not c["overclaims"])
    next(x for x in bad[i]["author_claims"] if x["id"] == c["id"])["gap"] = {"pooled_change": -5.0}
    assert any("is not an overclaim" in str(x) for x in plancheck.check(w, bad, data))
    bad = copy.deepcopy(plans)
    i, c = next((i, c) for i, c in claims if c["overclaims"])
    x = next(x for x in bad[i]["author_claims"] if x["id"] == c["id"])
    x["statement"]["pooled_change"]["value"] -= 2 * x["gap"]["pooled_change"]        # same size, worse side
    x["gap"]["pooled_change"] = -x["gap"]["pooled_change"]
    assert any("toward the worse side" in str(y) for y in plancheck.check(w, bad, data))


def test_written_precision_reaches_papers_and_gold():
    """A lookup written as 12.40 ± 0.60 is printed as 12.40 and 0.60; gold keeps 2 decimals and the exact value."""
    from paperbuilder import checkstep, planmake, write
    from paperbuilder.schema import read_yaml
    from paperbuilder.tests.test_solve import EXAMPLE
    text = EXAMPLE.read_text(encoding="utf-8") + """
  - id: q4
    text: "What p99 latency did the 2021 study report for AdaptiveCache on the read-heavy trace?"
    about: {study: {year: 2021}, approach: AdaptiveCache, workload: read-heavy trace, measure: p99 latency}
    answer: {op: lookup, value: 12.40, unit: ms, spread: 0.60}
"""
    data = read_yaml(text)
    sol, out = solve.solve(data)
    assert all(o.ok for o in out)
    w = distract.add(worldstep.build(sol.to_json() | {"questions": [o.__dict__ for o in out]}, data, 1), data, 1)
    q4 = next(q for q in w["questions"] if q["id"] == "q4")
    assert q4["decimals"] == {"value": 2, "spread": 2} and q4["exact"]["value"] == 12.4
    q1 = next(q for q in w["questions"] if q["id"] == "q1")
    assert q1["decimals"] == {"pooled_change.value": 0} and abs(q1["exact"]["pooled_change"]["value"] + 18) < 0.5
    plans = planmake.make(w, data, 1)
    r = next(f for f in w["facts"] if f["kind"] == "result" and f["questions"] == ["q4"])
    papers = [checkstep.fill(d, p, w) for d, p in zip(write.draft_all(plans, w, write.FakeWriter()), plans)]
    [paper] = [p for p in papers if p["paper"] == w["studies"][r["study"]]["paper"]]
    assert "12.40" in paper["text"] and "0.60" in paper["text"]


def with_comparisons(w):
    """Add two background comparison facts from two studies: one decrease (first result lower) and one increase."""
    import copy
    w = copy.deepcopy(w)
    by_study = {}
    for f in w["facts"]:
        if f["kind"] == "result" and f["role"] == "evidence":
            by_study.setdefault(f["study"], []).append(f)
    pairs = [rs[:2] for rs in by_study.values() if len(rs) >= 2 and rs[0]["value"] != rs[1]["value"]][:2]
    assert len(pairs) == 2
    made = []
    for i, (a, b) in enumerate(pairs):
        lo, hi = sorted((a, b), key=lambda r: r["value"])
        first, second = (lo, hi) if i == 0 else (hi, lo)          # 0: decrease, 1: increase
        change = round((first["value"] - second["value"]) / second["value"] * 100, 1)
        fid = f"F{900 + i}"
        w["facts"].append({"id": fid, "kind": "comparison", "role": "background", "questions": [],
                           "results": [first["id"], second["id"]], "change": {"value": change, "unit": "%"}})
        made.append((fid, change))
    assert made[0][1] < 0 < made[1][1]
    return w, made


def test_comparisons_decrease_and_increase_pass_the_check_and_wrong_words_fail():
    import copy

    from paperbuilder import checkstep, planmake, write
    data, w, _, _ = chain(0, 1)
    w, made = with_comparisons(w)
    assert formats.validate(w, "world") == [] and formats.recheck(w, data) == {}
    plans = planmake.make(w, data, 1)
    placed = {pl["fact"] for p in plans for s in p["sections"] for g in s["paragraphs"] for pl in g["placements"]}
    assert {fid for fid, _ in made} <= placed
    drafts = write.draft_all(plans, w, write.FakeWriter())
    for d, p in zip(drafts, plans):
        assert [str(x) for x in checkstep.problems(d, p, w)] == [], p["paper"]
        assert formats.validate(checkstep.fill(d, p, w), "paper") == []
    # the same size with the opposite word fails; so does a span that gives no direction
    for fid, change in made:
        i = next(i for i, d in enumerate(drafts) if any(f"⟦{fid}" in g["text"] for g in d["paragraphs"]))
        good, wrong = ("lower", "higher") if change < 0 else ("higher", "lower")
        for replacement, words in ((wrong, f"says {wrong}"), ("different", "not which way")):
            d = copy.deepcopy(drafts[i])
            g = next(g for g in d["paragraphs"] if f"⟦{fid}" in g["text"])
            assert good in g["text"]
            g["text"] = g["text"].replace(f"% {good}", f"% {replacement}")
            probs = [x for x in checkstep.problems(d, plans[i], w) if x.check == "direction"]
            assert probs and words in probs[0].message, (fid, replacement, [str(x) for x in probs])
