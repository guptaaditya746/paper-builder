"""solution.json and world.json follow their schemas; recheck reads a world the way the solver reads a solution."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from paperbuilder import formats, solve
from paperbuilder.schema import read_yaml

ROOT = Path(__file__).resolve().parents[3]
DATA = read_yaml((ROOT / "examples" / "caching-demo.yaml").read_text(encoding="utf-8"))
WORLD = json.loads((Path(__file__).parent / "data" / "world-caching-demo.json").read_text(encoding="utf-8"))


def test_written_solution_follows_its_schema(tmp_path):
    sol, outs = solve.solve(copy.deepcopy(DATA))
    p = solve.write(sol, outs, tmp_path)
    assert formats.validate(json.loads(p.read_text()), "solution") == []


def test_example_world_follows_its_schema_and_its_answers_hold():
    assert formats.validate(WORLD, "world") == []
    assert formats.recheck(WORLD, DATA) == {}


def test_recheck_sees_a_changed_result():
    w = copy.deepcopy(WORLD)
    r = next(f for f in w["facts"] if f["kind"] == "result" and f["questions"] == ["q2"]
             and f["about"]["approach"] == "AdaptiveCache")
    r["value"] = r["value"] / 2            # the best approach is no longer best
    assert "q2" in formats.recheck(w, DATA)


def test_schema_errors_are_readable():
    w = copy.deepcopy(WORLD)
    w["facts"].append({"id": "F9", "kind": "citation", "role": "distractor", "questions": [], "paper": "P1"})
    errs = formats.validate(w, "world")
    assert any("near_miss_of" in e for e in errs) and any("'cites' is a required property" in e for e in errs)
