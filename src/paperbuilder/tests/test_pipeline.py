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
