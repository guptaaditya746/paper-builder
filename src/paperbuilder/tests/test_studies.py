"""Study setup facts, titles that fit the studies, and the checks that use them: the span verifier's setting, year
and kind gates, the check step's study-kind check and the contradiction check's world_setting rule.

Built from examples/caching-demo.yaml through build.plans_for (code only) and the fake writer; no model calls."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from paperbuilder import build, checkstep, contradict, formats, lint, studies, write
from paperbuilder import verifyspans as V
from paperbuilder.schema import read_yaml

EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "caching-demo.yaml"


@pytest.fixture(scope="module")
def built():
    data = read_yaml(EXAMPLE.read_text(encoding="utf-8"))
    data["defaults"].pop("pages", None)          # these tests read the natural-length world (no fill step)
    st = build.plans_for(data)
    plans = {p["paper"]: p for p in st["plans"]}
    drafts = write.draft_all(st["plans"], st["world"], write.FakeWriter())
    papers = {p["paper"]: checkstep.fill(d, p, st["world"]) for d, p in zip(drafts, st["plans"])}
    return data, st["world"], plans, papers


def study_facts(world, pid=None):
    return [f for f in world["facts"] if f["kind"] == "study" and (pid is None or f["paper"] == pid)]


def edit(paper, old, new):
    p = copy.deepcopy(paper)
    i = p["text"].index(old)
    d = len(new) - len(old)
    p["text"] = p["text"][:i] + new + p["text"][i + len(old):]
    for xs in (p["spans"], p["paragraphs"], p["numbers"]):
        for x in xs:
            if x["start"] > i:
                x["start"] += d
            if x["end"] > i:
                x["end"] += d
    return p


def span_of(paper, fid):
    return next(s for s in paper["spans"] if s["id"] == fid)


def gates_of(paper, world, plan, fid):
    return {g["name"]: g for g in V.gates(span_of(paper, fid), paper, world, plan)}


# ------------------------------------------------------------------ world and plan
def test_every_study_gets_one_setup_fact_in_its_papers_setup_section(built):
    _, world, plans, _ = built
    assert formats.validate(world, "world") == []
    with_results = {f["study"] for f in world["facts"] if f["kind"] == "result"}
    facts = study_facts(world)
    assert sorted(f["study"] for f in facts) == sorted(with_results)
    for f in facts:
        assert f["setting"] == studies.setup_of(world, f["study"])
        assert f["runs"] == world["studies"][f["study"]]["runs"] and f["year"] == world["studies"][f["study"]]["year"]
        where = [s["name"] for s in plans[f["paper"]]["sections"] for g in s["paragraphs"]
                 for pl in g["placements"] if pl["fact"] == f["id"]]
        assert where == ["experimental_setup"]


def test_titles_name_only_settings_and_study_kinds_the_paper_has(built):
    _, world, _, _ = built
    for pid, p in world["papers"].items():
        kinds = {f["study_kind"] for f in study_facts(world, pid)}
        assert set(studies.kinds_in(p["title"])) <= kinds, (pid, p["title"])
        used = studies._used(world, pid)
        if used:
            assert studies._named(world, p["title"]) <= used, (pid, p["title"])


def test_a_title_from_a_question_setting_is_replaced_when_the_results_ran_elsewhere(built):
    data, world, _, _ = built
    w = copy.deepcopy(world)
    uses = {f["paper"] for f in study_facts(w) if "read-heavy trace" in f["setting"].get("workload", [])}
    pid = next(f["paper"] for f in study_facts(w) if f["paper"] not in uses)
    w["papers"][pid]["title"] = "Understanding throughput of Cache Admission under the read-heavy trace"
    w["facts"] = [f for f in w["facts"] if f["kind"] != "study"]
    out = studies.add(w, data, int(data["seed"]))
    assert out["papers"][pid]["title"] != w["papers"][pid]["title"]
    assert "read-heavy" not in out["papers"][pid]["title"]


def test_study_kinds_follow_the_input_shares_and_lint_checks_them(built):
    data, world, _, _ = built
    d = copy.deepcopy(data)
    d["defaults"]["study_kinds"] = {"lab": 1}
    w = copy.deepcopy(world)
    w["facts"] = [f for f in w["facts"] if f["kind"] != "study"]
    assert {f["study_kind"] for f in study_facts(studies.add(w, d, 7))} == {"lab"}
    d["defaults"]["study_kinds"] = {"lab": 0.5, "field": 0.5}
    probs = [p for p in lint.check(d)[0] if p.level == "error"]
    assert any("study_kinds" in p.where for p in probs)


def test_negated_kind_words_name_no_kind():
    assert studies.kinds_in("a lab experiment on a test system, not a production deployment") == {
        "lab": ["lab", "test system"]}
    assert studies.kinds_in("we did this without deploying it") == {}
    assert set(studies.kinds_in("deploying AdaptiveCache in a production system")) == {"deployment"}


# ------------------------------------------------------------------ span verifier and check step
def test_the_study_fact_as_planned_passes_every_gate_and_the_check_step(built):
    _, world, plans, papers = built
    for f in study_facts(world):
        p = papers[f["paper"]]
        assert p["status"] == "ok", p["problems"]
        gs = gates_of(p, world, plans[f["paper"]], f["id"])
        assert {"setting_fits", "year_fits", "kind_fits", "numbers_match"} <= set(gs)
        assert all(g["ok"] for g in gs.values()), gs


def _lab_paper(built):
    _, world, plans, papers = built
    f = next(f for f in study_facts(world) if f["study_kind"] == "lab" and len(study_facts(world, f["paper"])) == 1)
    return world, plans[f["paper"]], papers[f["paper"]], f


def test_a_wrong_study_kind_fails_the_kind_gate_and_the_check_step(built):
    world, plan, paper, f = _lab_paper(built)
    p = edit(paper, "a lab experiment on a test system, not a production deployment",
             "a deployment in a production system")
    g = gates_of(p, world, plan, f["id"])["kind_fits"]
    assert not g["ok"] and "deployment" in g["detail"]
    d = write.draft(plan, world, write.FakeWriter())
    for x in d["paragraphs"]:
        x["text"] = x["text"].replace("a lab experiment on a test system, not a production deployment",
                                      "a deployment in a production system")
    assert any(x.check == "study-kind" for x in checkstep.problems(d, plan, world))


def test_a_wrong_or_missing_year_fails_the_year_gate(built):
    world, plan, paper, f = _lab_paper(built)
    y = str(f["year"])
    g = gates_of(edit(paper, f"carried out in {y}", f"carried out in {int(y) - 3}"), world, plan, f["id"])
    assert not g["year_fits"]["ok"] and str(int(y) - 3) in g["year_fits"]["detail"]
    assert g["numbers_match"]["ok"]                 # the year is judged by year_fits only
    g = gates_of(edit(paper, f"; carried out in {y}", ""), world, plan, f["id"])
    assert not g["year_fits"]["ok"]


def test_a_missing_setting_fails_an_explicit_study_fact(built):
    world, plan, paper, f = _lab_paper(built)
    cond = world["entities"][f["setting"]["condition"][0]]["name"]
    level = next(pl["level"] for s in plan["sections"] for g in s["paragraphs"] for pl in g["placements"]
                 if pl["fact"] == f["id"])
    p = edit(paper, f" and {cond};", ";")
    g = gates_of(p, world, plan, f["id"])["setting_fits"]
    assert g["ok"] is (level != "explicit") and "not named" in g["detail"]


def test_a_wrong_year_in_a_result_span_fails(built):
    _, world, plans, papers = built
    r = next(f for f in world["facts"] if f["kind"] == "result" and f["role"] == "evidence")
    pid = world["studies"][r["study"]]["paper"]
    p, plan = papers[pid], plans[pid]
    sp = span_of(p, r["id"])
    if sp.get("form") != "sentence":
        pytest.skip("the result sits in a table")
    pos = sp["end"]
    p2 = copy.deepcopy(p)
    p2["text"] = p["text"][:pos] + " in 1999" + p["text"][pos:]
    for xs in (p2["spans"], p2["paragraphs"], p2["numbers"]):
        for x in xs:
            if x["start"] > pos:
                x["start"] += 8
            if x["end"] >= pos:
                x["end"] += 8
    g = {x["name"]: x for x in V.gates(span_of(p2, r["id"]), p2, world, plan)}
    assert not g["year_fits"]["ok"] and "1999" in g["year_fits"]["detail"]


# ------------------------------------------------------------------ contradiction check: world_setting
def _with_sentences(paper, sentences, section="results"):
    p = copy.deepcopy(paper)
    claims = []
    for i, s in enumerate(sentences, 1):
        start = len(p["text"]) + 1
        p["text"] += " " + s
        claims.append({"id": f"{p['paper']}-t-c{i}", "paragraph": p["paragraphs"][-1]["id"], "section": section,
                       "kind": "setup", "subject": "x", "measure": None, "setting": None, "value": None,
                       "unit": None, "direction": None, "against": None, "quote": s.rstrip("."),
                       "start": start, "end": start + len(s) - 1, "entities": [], "spans": [], "addition": True})
    rc = {"format": "paperbuilder.readclaims/1", "paper": p["paper"],
          "reader": {"provider": "fake", "model": "fake", "prompt": "read_paragraph_v1"}, "notes": [],
          "claims": claims}
    return p, rc


def test_world_setting_catches_wrong_workload_kind_and_runs_about_own_work_only(built):
    _, world, plans, papers = built
    f = next(f for f in study_facts(world) if f["study_kind"] == "lab"
             and "read-heavy trace" not in f["setting"].get("workload", []))
    pid = f["paper"]
    own_runs = {world["studies"][s]["runs"] for s in world["papers"][pid]["studies"]}
    bad_runs = next(n for n in (7, 11, 13) if n not in own_runs)
    p, rc = _with_sentences(papers[pid], [
        "This paper studies the read-heavy trace.",                        # wrong workload, own work
        "We report on deploying it in a production system.",               # wrong kind, own work
        f"Our numbers are averages over {bad_runs} runs.",                 # wrong runs, own work
        "The read-heavy trace is a popular benchmark.",                    # not about own work: not judged
    ])
    assert formats.validate(rc, "readclaims") == []
    [res] = contradict.check(world, list(plans.values()), [p], [rc])
    assert formats.validate(res, "contradictions") == []
    got = {(x["claims"][0], tuple(sorted(x["found"]))) for x in res["findings"] if x["kind"] == "world_setting"}
    assert got == {(f"{pid}-t-c1", ("setting",)), (f"{pid}-t-c2", ("study_kind", "words")),
                   (f"{pid}-t-c3", ("runs",))}
    assert res["counts"]["contradicted"] == 3
    assert f"{pid}-t-c4" not in {x for y in res["findings"] for x in y["claims"]}


def test_world_setting_passes_the_papers_own_setup_and_skips_related_work(built):
    _, world, plans, papers = built
    f = next(f for f in study_facts(world) if f["study_kind"] == "lab")
    pid = f["paper"]
    wl = world["entities"][f["setting"]["workload"][0]]["name"]
    p, rc = _with_sentences(papers[pid], [f"We replay the {wl} on our testbed."])
    [res] = contradict.check(world, list(plans.values()), [p], [rc])
    assert res["findings"] == [] and res["counts"]["judgeable"] >= 1
    p, rc = _with_sentences(papers[pid], ["Our earlier work used the read-heavy trace."], section="related_work")
    [res] = contradict.check(world, list(plans.values()), [p], [rc])
    assert not [x for x in res["findings"] if x["kind"] == "world_setting"]


def test_rather_than_and_far_negations_name_no_kind():
    assert set(studies.kinds_in("a lab experiment on a test system rather than a production deployment")) == {"lab"}


def test_world_setting_skips_kind_words_in_limitations_and_after_a_negation(built):
    _, world, plans, papers = built
    f = next(f for f in study_facts(world) if f["study_kind"] == "lab" and len(study_facts(world, f["paper"])) == 1)
    pid = f["paper"]
    p, rc = _with_sentences(papers[pid], ["Our workloads cover only part of what production deployments see."],
                            section="limitations")
    [res] = contradict.check(world, list(plans.values()), [p], [rc])
    assert not res["findings"]
    p, rc = _with_sentences(papers[pid], ["We do not claim that these results carry over to deployment settings."])
    [res] = contradict.check(world, list(plans.values()), [p], [rc])
    assert not res["findings"]



def test_a_value_that_looks_like_a_year_is_not_judged_as_a_year():
    from paperbuilder import verifyspans as V
    n = [V.Num("value", 21436.0, 0), V.Num("spread", 2072.0, 0), V.Num("runs", 5.0, 0)]
    t = V.Target(kind="result", fid="F1", part=None, form="sentence", year=2018, numbers=n, main="value")
    text = "it reached 21,436 req/s (sd 2072) over 5 runs"
    paper = {"text": text}
    span = {"start": 0, "end": len(text), "form": "sentence"}
    world = {"entities": {}}
    gates = V.gates(span, paper, world, {}, V.Names.of(world), t)
    assert not any(g["name"] == "year_fits" and not g["ok"] for g in gates), gates
