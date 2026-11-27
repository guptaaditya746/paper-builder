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


def test_example_draft_follows_its_schema_and_its_plan():
    import hashlib
    draft = json.loads((Path(__file__).parent / "data" / "draft-caching-demo-P1.json").read_text(encoding="utf-8"))
    assert formats.validate(draft, "draft") == []
    plans = json.loads((Path(__file__).parent / "data" / "d-plans-caching-demo.json").read_text(encoding="utf-8"))
    plan = next(p for p in plans if p["paper"] == "P1")
    canon = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    assert draft["plan_sha256"] == hashlib.sha256(canon).hexdigest()
    assert [p["id"] for p in draft["paragraphs"]] == [g["id"] for s in plan["sections"] for g in s["paragraphs"]]
    bad = copy.deepcopy(draft)
    bad["numbers"]["N7"] = bad["numbers"]["N-1"]
    assert formats.validate(bad, "draft")


def test_example_verdicts_and_reader_claims_follow_their_schemas_and_the_paper():
    here = Path(__file__).parent / "data"
    paper = json.loads((here / "paper-caching-demo-P1.json").read_text(encoding="utf-8"))
    assert formats.validate(paper, "paper") == []
    v = json.loads((here / "verdicts-caching-demo-P1.json").read_text(encoding="utf-8"))
    assert formats.validate(v, "verdicts") == []
    spans = {(s["kind"], s["id"], s["paragraph"], s["start"], s["end"]) for s in paper["spans"]}
    assert all((x["span"]["kind"], x["span"]["id"], x["span"]["paragraph"], x["span"]["start"], x["span"]["end"])
               in spans for x in v["verdicts"])
    rc = json.loads((here / "readclaims-caching-demo-P1.json").read_text(encoding="utf-8"))
    assert formats.validate(rc, "readclaims") == []
    for c in rc["claims"]:
        assert paper["text"][c["start"]:c["end"]] == c["quote"]
    assert [c["id"] for c in rc["claims"] if c["addition"]] == ["P1-setup-1-c1", "P1-concl-1-c2"]
    bad = copy.deepcopy(rc)
    bad["claims"][0]["direction"] = "up"
    assert formats.validate(bad, "readclaims")
