"""Distractors and background facts (distract.py): the near-miss rule, the answer guard, the background share."""
from __future__ import annotations

import copy
import json
import math
import re
import warnings
from pathlib import Path

from paperbuilder import distract, formats
from paperbuilder import facts as F
from paperbuilder.schema import read_yaml

ROOT = Path(__file__).resolve().parents[3]
DATA = read_yaml((ROOT / "examples" / "caching-demo.yaml").read_text(encoding="utf-8"))
WORLD = json.loads((Path(__file__).parent / "data" / "world-caching-demo.json").read_text(encoding="utf-8"))
OUT = distract.add(WORLD, DATA, 1)


def by_role(w, role):
    return [f for f in w["facts"] if f["role"] == role]


def missed(w, fact, q):
    """Independent of distract.py: for each of q's filters, the about keys (study fields as study.<f>) fact misses."""
    st = w["studies"][fact["study"]]
    ents = w["entities"]
    sides = [q["about"]] + ([q["about"] | q["answer"]["against"]] if q["answer"]["op"] == "compare" else [])
    out = []
    for about in sides:
        miss = set()
        for k, v in about.items():
            if k == "study":
                miss |= {f"study.{f}" for f, x in v.items() if str(st[f]) != str(x)}
            elif k == "measure":
                miss |= {k} if fact["measure"] != v else set()
            elif k == "without":
                miss |= {k} if fact["without"] != v else set()
            else:
                miss |= {k} if ents[fact["about"][k]]["name"] != v else set()
        if "without" not in about and fact["without"] is not None:
            miss.add("without")
        out.append(miss)
    return out


def test_each_question_gets_its_distractors_and_the_world_stays_valid():
    assert formats.validate(OUT, "world") == []
    assert formats.recheck(OUT, DATA) == {}
    ds = by_role(OUT, "distractor")
    assert sorted(f["near_miss_of"] for f in ds) == ["q1", "q1", "q2", "q2", "q3", "q3"]


def test_per_question_override():
    data = copy.deepcopy(DATA)
    data["questions"][0]["distractors_per_question"] = 4
    out = distract.add(WORLD, data, 2)
    assert [f["near_miss_of"] for f in by_role(out, "distractor")].count("q1") == 4
    assert formats.recheck(out, data) == {}


def test_each_distractor_differs_in_exactly_the_declared_dimension():
    qs = {q["id"]: q for q in DATA["questions"]}
    for seed in (1, 2, 3):
        out = distract.add(WORLD, DATA, seed)
        for f in by_role(out, "distractor"):
            sides = missed(out, f, qs[f["near_miss_of"]])
            assert all(sides), f                                   # it answers no side
            assert [f["differs_in"]] == [sorted(s) for s in sides if len(s) == 1][:1], f


def test_absent_question_stays_unanswerable_but_has_near_misses():
    for seed in (1, 4, 7):
        out = distract.add(WORLD, DATA, seed)
        q3 = [f for f in by_role(out, "distractor") if f["near_miss_of"] == "q3"]
        assert {tuple(f["differs_in"]) for f in q3} == {("measure",), ("study.year",)}
        for f in q3:
            year = out["studies"][f["study"]]["year"]
            if f["differs_in"] == ["measure"]:          # the asked study's year, another measure
                assert year == 2019 and f["measure"] != "energy per request"
            else:                                       # the asked measure, another year
                assert year != 2019 and f["measure"] == "energy per request"
        assert "q3" not in formats.recheck(out, DATA)
        assert "energy per request" in out["entities"]


def with_lookup(about, value, unit, rid, papers, n):
    """The fixture plus a lookup question q4 whose evidence is the existing result rid."""
    data, world = copy.deepcopy(DATA), copy.deepcopy(WORLD)
    q4 = {"id": "q4", "text": "A lookup", "about": about, "answer": {"op": "lookup", "value": value, "unit": unit},
          "evidence_level": False, "distractors_per_question": n}
    data["questions"].append(q4)
    world["questions"].append({k: v for k, v in q4.items() if k != "distractors_per_question"}
                              | {"overclaiming_papers": 0, "papers": papers, "facts": [rid]})
    next(f for f in world["facts"] if f["id"] == rid)["questions"].append("q4")
    assert formats.recheck(world, data) == {}
    return data, world, q4


def test_study_year_distractor_for_a_lookup():
    data, world, q4 = with_lookup({"study": {"year": 2015}, "approach": "AdaptiveCache", "measure": "p99 latency"},
                                  26.9, "ms", "R1", ["P1"], 3)
    for seed in (1, 2, 3):
        out = distract.add(world, data, seed)
        d4 = [f for f in by_role(out, "distractor") if f["near_miss_of"] == "q4"]
        assert sorted(f["differs_in"][0] for f in d4) == ["approach", "measure", "study.year"]
        assert formats.recheck(out, data) == {}
        for f in d4:
            assert [sorted(s) for s in missed(out, f, q4)] == [f["differs_in"]]


def test_a_dimension_that_would_change_another_answer_is_skipped():
    """A 2019 lookup on q2's setting: an AdaptiveCache throughput result on the read-heavy trace from another year
    would also be read by q2 (which fixes no year) and move its margin, so no study.year distractor is made."""
    data, world, q4 = with_lookup({"study": {"year": 2019}, "approach": "AdaptiveCache",
                                   "workload": "read-heavy trace", "measure": "throughput"},
                                  1683.0, "req/s", "R9", ["P5"], 4)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        out = distract.add(world, data, 3)
    d4 = [f for f in by_role(out, "distractor") if f["near_miss_of"] == "q4"]
    assert sorted(f["differs_in"][0] for f in d4) == ["approach", "measure", "workload"]
    assert any("only 3 of 4" in str(w.message) for w in caught)
    assert formats.recheck(out, data) == {}


def test_guard_rejects_a_fact_that_would_change_an_answer():
    b = distract.Builder(copy.deepcopy(WORLD), DATA, 1)
    n = len(b.w["facts"])
    fact = {"id": b.fid(), "kind": "result", "role": "distractor", "questions": [], "near_miss_of": "q2",
            "differs_in": ["condition"], "study": "S5",
            "about": {"workload": "read-heavy trace", "condition": "new:condition:q1", "approach": "LRU"},
            "measure": "throughput", "value": 5000.0, "spread": 200.0, "unit": "req/s", "without": None}
    assert not b.offer(fact)                         # LRU would become the best on throughput
    assert len(b.w["facts"]) == n and len(b.sol.results) == n - 2 and formats.recheck(b.w, DATA) == {}
    fact["about"]["approach"] = "new:approach:q2-3"  # the last approach, at about its value: the answer holds
    fact["value"] = 850.0
    assert b.offer(fact)
    assert formats.recheck(b.w, DATA) == {}


def test_guard_rejects_a_result_that_would_answer_the_absent_question():
    b = distract.Builder(copy.deepcopy(WORLD), DATA, 1)
    fact = {"id": b.fid(), "kind": "result", "role": "background", "questions": [], "study": "S2",
            "about": {"approach": "LRU", "workload": "new:workload:q1", "condition": "new:condition:q1"},
            "measure": "energy per request", "value": 1.2, "spread": 0.05, "unit": "mJ", "without": None}
    assert not b.offer(fact)
    assert "energy per request" not in b.w["entities"] and "energy per request" not in b.sol.entities


def test_background_share_reached_without_overshoot():
    for data_share in (0.3, 0.5):
        data = copy.deepcopy(DATA)
        data["defaults"]["background_share"] = data_share
        out = distract.add(WORLD, data, 1)
        bg, total = len(by_role(out, "background")), len(out["facts"])
        assert bg / total >= data_share and (bg - 1) / (total - 1) < data_share
        sol = formats.solution_from_world(out)
        new_bg = [f for f in by_role(out, "background") if f["id"] not in {g["id"] for g in WORLD["facts"]}]
        assert any(f["kind"] == "result" for f in new_bg)
        for f in new_bg:
            if f["kind"] == "result":
                r = next(x for x in sol.results if x.id == f["id"])
                assert not any(distract.uses(sol, r, q, "measure") for q in data["questions"])
                assert f["measure"] not in {"p99 latency", "throughput", "energy per request"}
            else:
                assert out["entities"][f["entity"]]["fields"][f["field"]] == f["value"]


def test_numbers_studies_and_entities_follow_the_world_rules():
    data_m = {m["name"]: m for m in DATA["entities"]["measure"]}
    for f in OUT["facts"][len(WORLD["facts"]):]:
        if f["kind"] != "result":
            continue
        m = OUT["entities"][f["measure"]]["fields"]
        lo, hi = m.get("range") or data_m.get(f["measure"], {}).get("range")
        assert lo <= f["value"] <= hi and f["unit"] == m["unit"]
        d = F.report_decimals(f["value"])
        assert F.rounded(f["value"], d) == f["value"]
        tol = 10 ** -max(d, F.decimals_of(f["spread"])) / 2 + 1e-12
        assert f["value"] * 0.02 - tol <= f["spread"] <= f["value"] * 0.10 + tol + 10 ** -d
        assert all(e in OUT["entities"] for e in f["about"].values())
    for sid, s in OUT["studies"].items():
        assert s["year"] == OUT["papers"][s["paper"]]["year"] and sid in OUT["papers"][s["paper"]]["studies"]
    for p in OUT["papers"].values():
        qs = [OUT["studies"][s]["question"] for s in p["studies"]]
        assert len(qs) == len(set(qs))                          # one study per question (and one for none)
    new = sorted(int(s[1:]) for s in OUT["studies"] if s not in WORLD["studies"])
    assert new == list(range(len(WORLD["studies"]) + 1, len(WORLD["studies"]) + 1 + len(new)))
    for e in OUT["entities"].values():
        assert e["name"] and isinstance(e["aliases"], list)


def test_distractors_prefer_the_questions_papers_without_a_study_for_it():
    q3 = [f for f in by_role(OUT, "distractor") if f["near_miss_of"] == "q3" and f["differs_in"] == ["study.year"]]
    assert OUT["studies"][q3[0]["study"]]["paper"] in {"P9", "P10"}


def test_invented_names_come_from_the_world_naming_and_do_not_clash():
    from paperbuilder.worldstep import name_key
    b = distract.Builder(copy.deepcopy(WORLD), DATA, 1)
    made = [b.invent("workload") for _ in range(5)]
    for e in made:
        b.w["entities"][e["id"]] = e
    taken = [name_key(n) for e in WORLD["entities"].values() for n in [e["name"], *e["aliases"]]]
    new = [name_key(n) for e in made for n in [e["name"], *e["aliases"]]]
    assert len(set(new)) == len(new) and not set(new) & set(taken)
    assert all(e["id"].startswith("new:workload:c") for e in made)
    assert not any(re.fullmatch(r"Workload [A-Z]\d*", e["name"]) for e in made)     # not the old stopgap names


def test_invents_an_entity_when_no_other_exists():
    data, world = copy.deepcopy(DATA), copy.deepcopy(WORLD)
    data["questions"] = [q for q in data["questions"] if q["id"] == "q2"]
    data["questions"][0]["about"] = {"workload": "read-heavy trace", "condition": "new:condition:q2",
                                     "measure": "throughput"}
    world["questions"] = [q for q in world["questions"] if q["id"] == "q2"]
    world["questions"][0]["about"] = data["questions"][0]["about"]
    for e in ("new:workload:q1", "new:condition:q1"):             # no other workload or condition left
        del world["entities"][e]
    world["facts"] = [f for f in world["facts"] if f["id"] not in {f"R{i}" for i in range(1, 9)}]
    for p in world["papers"].values():
        p["studies"] = [s for s in p["studies"] if s == "S5"]
    world["studies"] = {"S5": world["studies"]["S5"]}
    data["questions"][0]["distractors_per_question"] = 6
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        out = distract.add(world, data, 1)
    kinds = {f["differs_in"][0] for f in by_role(out, "distractor")}
    assert {"workload", "condition"} <= kinds
    invented = [e for e in out["entities"].values() if re.fullmatch(r"new:\w+:c\d+", e["id"])]
    assert invented and all(e["name"] and isinstance(e["aliases"], list) for e in invented)
    assert formats.recheck(out, data) == {}


def test_deterministic_and_seed_dependent():
    assert distract.add(WORLD, DATA, 1) == OUT
    assert distract.add(WORLD, DATA, 2) != OUT


def test_input_not_mutated():
    w, d = copy.deepcopy(WORLD), copy.deepcopy(DATA)
    distract.add(w, d, 1)
    assert w == WORLD and d == DATA


def test_needed_background_count():
    b = distract.Builder(copy.deepcopy(WORLD), DATA, 1)
    bg, total = b.share()
    x = b.needed()
    assert (bg + x) / (total + x) >= 0.3 > (bg + x - 1) / (total + x - 1)
    assert math.isclose(bg, 2)
