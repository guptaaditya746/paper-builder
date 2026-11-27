"""World step: solution.json + input -> a valid world whose answers still hold, with names, papers and citations."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from paperbuilder import formats, solve, worldstep
from paperbuilder.schema import read_yaml

EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "caching-demo.yaml"
GOOD = read_yaml(EXAMPLE.read_text(encoding="utf-8"))


def solved(data):
    sol, out = solve.solve(data)
    assert all(o.ok for o in out), [o.message for o in out if not o.ok]
    return sol.to_json() | {"questions": [o.__dict__ for o in out]}


def built(data=None, seed=7):
    data = copy.deepcopy(data or GOOD)
    return worldstep.build(solved(data), data, seed), data


@pytest.fixture(scope="module")
def example():
    return built()


def test_example_is_a_valid_world(example):
    w, data = example
    assert formats.validate(w, "world") == []
    assert formats.recheck(w, data) == {}
    assert worldstep.rule_errors(w) == []
    sol = solved(copy.deepcopy(GOOD))
    assert set(w["entities"]) == set(sol["entities"]) and set(w["studies"]) == set(sol["studies"])
    assert [f["id"] for f in w["facts"] if f["kind"] == "result"] == [r["id"] for r in sol["results"]]


def test_every_unnamed_entity_is_named_and_names_do_not_clash(example):
    w, _ = example
    sol = solved(copy.deepcopy(GOOD))
    keys: dict[str, str] = {}
    for eid, e in w["entities"].items():
        if sol["entities"][eid]["name"] is None:
            assert e["name"] and not e["name"].startswith("new:")
        else:
            assert e["name"] == sol["entities"][eid]["name"]
        for n in [e["name"]] + e["aliases"]:
            k = n.lower().replace(" ", "").replace("-", "")
            assert keys.setdefault(k, eid) == eid, f"{n} of {eid} clashes with {keys[k]}"
    assert any(e["aliases"] for e in w["entities"].values() if e["new"])
    assert w["entities"]["AdaptiveCache"]["aliases"] == ["AC"]


def test_invented_fields_fit_names_and_become_setup_facts(example):
    w, _ = example
    cond = w["entities"]["new:condition:q1"]
    assert {"cores", "ram_gb"} <= set(cond["fields"])
    setups = {(f["entity"], f["field"]): f for f in w["facts"] if f["kind"] == "setup"}
    assert setups[("read-heavy trace", "read_share")]["value"] == 0.9
    assert all((eid, fn) in setups for eid, e in w["entities"].items() if e["kind"] != "measure" for fn in e["fields"])


def test_papers_years_and_counts(example):
    w, data = example
    for sid, s in w["studies"].items():
        p = w["papers"][s["paper"]]
        assert p["year"] == s["year"] and p["studies"] == [sid]
        assert p["authors"] and p["title"] and p["venue"]
    lo, hi = data["defaults"]["years"]
    for q, given in zip(w["questions"], data["questions"]):
        assert len(q["papers"]) == given.get("papers_per_question", data["defaults"]["papers_per_question"])
        for pid in q["papers"]:
            assert q["id"] in w["papers"][pid]["questions"]
            assert lo <= w["papers"][pid]["year"] <= hi
    assert len({p["title"] for p in w["papers"].values()}) == len(w["papers"])
    assert w["questions"][0]["facts"] == [f"R{i}" for i in range(1, 9)]


def test_citations_go_backwards_with_counts_and_disagreeing_share(example):
    w, _ = example
    papers = w["papers"]
    order = sorted(papers, key=lambda p: (papers[p]["year"], int(p[1:])))
    cites = [f for f in w["facts"] if f["kind"] == "citation"]
    for i, pid in enumerate(order):
        p = papers[pid]
        assert all(papers[c]["year"] <= p["year"] and order.index(c) < i for c in p["cites"])
        assert min(3, i) <= len(p["cites"]) <= 8
        assert sorted(p["cites"]) == sorted(f["cites"] for f in cites if f["paper"] == pid)
    pointing = [f for f in cites if f["result"]]
    assert all(f["stance"] == "neutral" for f in cites if not f["result"])
    assert sum(f["stance"] == "disagrees" for f in pointing) == round(0.2 * len(pointing))
    for f in pointing:
        study = next(x["study"] for x in w["facts"] if x["id"] == f["result"])
        assert w["studies"][study]["paper"] == f["cites"]


def test_evidence_level_best_is_split_across_papers():
    data = copy.deepcopy(GOOD)
    data["questions"][1]["evidence_level"] = True
    w, _ = built(data)
    q2 = w["questions"][1]
    papers = {w["studies"][f["study"]]["paper"] for f in w["facts"] if f["id"] in q2["facts"]}
    assert len(papers) == 2 and papers <= set(q2["papers"])


def conflict_input(cited):
    data = copy.deepcopy(GOOD)
    data["questions"].append({"id": "q4", "text": "Which reported throughputs of AdaptiveCache disagree?",
                              "about": {"approach": "AdaptiveCache", "measure": "throughput"},
                              "answer": {"op": "conflict", "values": [{"value": 1200, "unit": "req/s"},
                                                                      {"value": 2500, "unit": "req/s"}],
                                         "cited": cited},
                              "papers_per_question": 3})
    return data


def conflict_solution(data):
    """The conflict solver is not there yet: two studies by hand, one result each."""
    sol, out = solve.solve(data)
    sj = sol.to_json() | {"questions": [o.__dict__ for o in out]}
    for eid, kind in (("new:workload:q4", "workload"), ("new:condition:q4", "condition")):
        sj["entities"][eid] = {"id": eid, "kind": kind, "name": None, "fields": {}, "new": True}
    n = len(sj["results"])
    for i, (year, value) in enumerate(((2021, 2500.0), (2017, 1200.0))):
        sid = f"S{len(sj['studies']) + 1}"
        sj["studies"][sid] = {"id": sid, "question": "q4", "year": year, "runs": 5, "paper": {}}
        sj["results"].append({"id": f"R{n + i + 1}", "study": sid, "measure": "throughput", "value": value,
                              "spread": value * 0.03, "unit": "req/s", "without": None, "questions": ["q4"],
                              "about": {"approach": "AdaptiveCache", "workload": "new:workload:q4",
                                        "condition": "new:condition:q4"}})
    return sj


@pytest.mark.parametrize("cited", [True, False])
def test_conflict_cited_makes_a_disagreeing_citation(cited):
    data = conflict_input(cited)
    w = worldstep.build(conflict_solution(data), data, 7)
    q4 = w["questions"][3]
    r_old, r_new = sorted((f for f in w["facts"] if f["kind"] == "result" and "q4" in f["questions"]),
                          key=lambda f: w["studies"][f["study"]]["year"])
    p_old, p_new = (w["studies"][r["study"]]["paper"] for r in (r_old, r_new))
    between = [f for f in w["facts"] if f["kind"] == "citation" and {f["paper"], f["cites"]} == {p_old, p_new}]
    if cited:
        [c] = between
        assert (c["paper"], c["cites"], c["result"], c["stance"]) == (p_new, p_old, r_old["id"], "disagrees")
        assert c["role"] == "evidence" and c["id"] in q4["facts"]
    else:
        assert between == []
    assert len(q4["papers"]) == 3


def test_paper_venue_constraint_is_kept_and_reserved():
    data = copy.deepcopy(GOOD)
    data["questions"].append({"id": "q5", "text": "What energy per request did the EuroSys study report?",
                              "about": {"approach": "AdaptiveCache", "measure": "energy per request",
                                        "study": {"year": 2021}, "paper": {"venue": "EuroSys"}},
                              "answer": {"op": "lookup", "value": 1.25, "unit": "mJ"}})
    w, _ = built(data)
    [sid] = [s for s, x in w["studies"].items() if x["question"] == "q5"]
    pid = w["studies"][sid]["paper"]
    assert w["papers"][pid]["venue"] == "EuroSys"
    assert [p for p in w["papers"].values() if p["venue"] == "EuroSys"] == [w["papers"][pid]]


def test_deterministic_and_seed_changes_names():
    a, _ = built()
    b, _ = built()
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    c, _ = built(seed=8)
    invented = [eid for eid, e in a["entities"].items() if e["new"]]
    assert [a["entities"][e]["name"] for e in invented] != [c["entities"][e]["name"] for e in invented]


GENERIC = """
dataset: generic-demo
seed: 3
schema:
  kinds:
    method: {fields: {}}
    corpus: {fields: {docs: count}}
    metric: {fields: {unit: text, better: [lower, higher]}}
  result: {about: [method, corpus], measure: metric}
entities:
  method: [BaseRank]
  metric: [{name: recall, unit: "%", better: higher, range: [1, 99]}]
defaults: {papers_per_question: 3, years: [2018, 2024]}
questions:
  - id: g1
    text: "Which method has the best recall?"
    about: {metric: recall}
    answer: {op: best, among: method, item: BaseRank, margin_over_second: {value: 5, unit: "%"}}
"""


def test_schema_without_name_pools_uses_generic_names():
    data = read_yaml(GENERIC)
    assert worldstep.load_pools(None) == {}
    w = worldstep.build(solved(copy.deepcopy(data)), data, 3)
    assert worldstep.rule_errors(w) == [] and formats.recheck(w, data) == {}
    for e in w["entities"].values():
        if e["new"]:
            assert e["name"].endswith(" " + e["kind"]) and e["aliases"]
    assert all(p["venue"] and p["title"] for p in w["papers"].values())


def test_initials_and_name_key():
    assert worldstep.initials("AdaptiveCache") == "AC"
    assert worldstep.initials("SegLRU") == "SLRU"
    assert worldstep.initials("LRU") is None and worldstep.initials("read-heavy trace") is None
    assert worldstep.name_key("Halo-KV") == worldstep.name_key("halo kv")


def test_build_file(tmp_path):
    sol, out = solve.solve_file(EXAMPLE)
    sp = solve.write(sol, out, tmp_path / "run")
    p = worldstep.build_file(EXAMPLE, sp, tmp_path / "run")
    assert p.name == "world.json"
    w = json.loads(p.read_text(encoding="utf-8"))
    assert formats.validate(w, "world") == [] and w == built()[0]
