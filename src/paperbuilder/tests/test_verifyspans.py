"""Verify step 7a (span verifier): gates, scripted fake verifier, verdict rule, rates, hand labels (Phase 5 controls).

No live model calls: the verifier is llm.Caller with a fake function that reads the prompt's input fields and
answers by a script."""
from __future__ import annotations

import copy
import csv
import json
from pathlib import Path

import pytest

from paperbuilder import checkstep, config, formats, llm, write
from paperbuilder import verifyspans as V
from paperbuilder.stats import clopper_pearson

DATA = Path(__file__).parent / "data"
WORLD = json.loads((DATA / "world-caching-demo.json").read_text(encoding="utf-8"))
PLAN_LIST = json.loads((DATA / "d-plans-caching-demo.json").read_text(encoding="utf-8"))
PLANS = {p["paper"]: p for p in PLAN_LIST}
P1 = json.loads((DATA / "paper-caching-demo-P1.json").read_text(encoding="utf-8"))
YES = {"subject": "yes", "measure": "yes", "value": "yes"}


def k_paper(pid):
    d = json.loads((DATA / f"k-draft-caching-demo-{pid}.json").read_text(encoding="utf-8"))
    return checkstep.fill(d, PLANS[pid], WORLD)


def fake_papers():
    """write (FakeWriter) -> checkstep.fill for every plan of the example world: checked papers with spans."""
    return {p["paper"]: checkstep.fill(d, p, WORLD)
            for d, p in zip(write.draft_all(PLAN_LIST, WORLD, write.FakeWriter()), PLAN_LIST)}


def item_of(user: str) -> dict:
    return json.loads(user.split("## Your input")[1].split("```json")[1].split("```")[0])


def script(rules=None, seen=None):
    """A fake verifier. rules: [(words in the span, answer dict or reply text)]; the first match answers, else all
    yes with the whole span as evidence."""
    def fake(role, system, user):
        it = item_of(user)
        if seen is not None:
            seen.append(it)
        for words, ans in rules or []:
            if words in it["span"]:
                return ans if isinstance(ans, str) else json.dumps(ans)
        return json.dumps(YES | {"evidence": it["span"]})
    return fake


def caller(tmp_path, fake, raw=None):
    raw = raw or {"cache_dir": str(tmp_path / "cache"),
                  "roles": {"writer": {"provider": "fake"}, "verifier": {"provider": "fake", "model": "judge"}}}
    return llm.Caller(config.settings(raw, tmp_path), tmp_path / "run", fake=fake)


def edit(paper, old, new, after=0):
    """Replace the first `old` at or after `after` in the paper text and shift every position behind it."""
    p = copy.deepcopy(paper)
    i = p["text"].index(old, after)
    d = len(new) - len(old)
    p["text"] = p["text"][:i] + new + p["text"][i + len(old):]
    for xs in (p["spans"], p["paragraphs"], p["numbers"]):
        for x in xs:
            if x["start"] > i:
                x["start"] += d
            if x["end"] > i:
                x["end"] += d
    return p


def verdict(out, sid, part=None, paragraph=None):
    return next(v for v in out["verdicts"] if v["span"]["id"] == sid and v["span"]["part"] == part
                and (paragraph is None or v["span"]["paragraph"] == paragraph))


def gate(v, name):
    return next(g for g in v["gates"] if g["name"] == name)


def failed_gates(v):
    return [g["name"] for g in v["gates"] if not g["ok"]]


# ------------------------------------------------------------------ the example paper
R2_UNSURE = ("53.7", {"subject": "yes", "measure": "unclear", "value": "yes", "evidence": "needed 53.7 ms"})
R2_NO = ("53.7", {"subject": "yes", "measure": "no", "value": "yes", "evidence": "x"})


def test_example_paper_matches_the_documented_verdicts(tmp_path):
    out = V.verify(P1, WORLD, PLANS["P1"], caller(tmp_path, script([R2_UNSURE])))
    assert formats.validate(out, "verdicts") == []
    assert out["verifier"] == {"provider": "fake", "model": "judge", "prompt": "verify_span_v1"}
    assert out["notes"] == []
    fixture = json.loads((DATA / "verdicts-caching-demo-P1.json").read_text(encoding="utf-8"))
    for want in fixture["verdicts"]:
        got = verdict(out, want["span"]["id"], paragraph=want["span"]["paragraph"])
        assert got["span"] == want["span"] and got["verdict"] == want["verdict"]
        assert failed_gates(got) == failed_gates(want)
    r1, r2 = verdict(out, "R1"), verdict(out, "R2")
    assert [g["name"] for g in r1["gates"]] == ["subject_named", "measure_named", "setting_fits", "numbers_match"]
    assert gate(r1, "numbers_match")["detail"] == "26.9, 2.2 and 5 as in the world"
    # R2 is planned as paraphrased: its missing measure name is advisory, so the verifier decides
    g = gate(r2, "measure_named")
    assert g["detail"] == "no name or alias of p99 latency in the span (advisory: the fact is paraphrased)"
    assert g["binding"] is False and r2["model"] is not None and r2["verdict"] == "unclear"
    assert verdict(out, "C1", paragraph="concl-1")["verdict"] == "verified"


def test_only_spans_that_pass_every_binding_gate_reach_the_model(tmp_path):
    seen = []
    V.verify(P1, WORLD, PLANS["P1"], caller(tmp_path, script(seen=seen)))
    assert sorted(x["span"] for x in seen) == sorted(P1["text"][s["start"]:s["end"]] for s in P1["spans"])
    # an explicit fact without its measure name fails the binding gate and never reaches the model
    seen.clear()
    bad = edit(P1, "AdaptiveCache reached a p99 latency of", "AdaptiveCache reached")
    out = V.verify(bad, WORLD, PLANS["P1"], caller(tmp_path, script(seen=seen)))
    r1 = verdict(out, "R1")
    assert r1["verdict"] == "failed" and r1["model"] is None and "measure_named" in failed_gates(r1)
    assert not any(x["span"].startswith("AdaptiveCache reached") for x in seen)
    seen.clear()
    V.verify(P1, WORLD, PLANS["P1"], caller(tmp_path / "again", script(seen=seen)))
    r1 = next(x for x in seen if x["span"].startswith("AdaptiveCache reached"))
    assert r1["fact"] == {"subject": "AdaptiveCache", "measure": "p99 latency",
                          "setting": "CDN edge trace, 16-core server",
                          "value": "26.9 ms (standard deviation 2.2 ms, over 5 runs)"}
    assert r1["part"] == "whole" and r1["other_part"] is None and "the recency-based LRU" in r1["paragraph"]


# ------------------------------------------------------------------ Phase 5 controls
def test_wrong_number_is_caught_by_the_gate(tmp_path):
    bad = edit(P1, "26.9 ms", "27.4 ms")
    out = V.verify(bad, WORLD, PLANS["P1"], caller(tmp_path, script()))
    v = verdict(out, "R1")
    assert v["verdict"] == "failed" and v["model"] is None and failed_gates(v) == ["numbers_match"]
    assert "27.4" in gate(v, "numbers_match")["detail"]


def test_right_number_on_the_wrong_subject_is_caught(tmp_path):
    bad = edit(P1, "needed 53.7 ms", "needed 26.9 ms")                # R1's value written for LRU (R2's span)
    out = V.verify(bad, WORLD, PLANS["P1"], caller(tmp_path, script()))
    v = verdict(out, "R2")
    assert v["verdict"] == "failed" and "numbers_match" in failed_gates(v)
    assert gate(v, "numbers_match")["detail"].startswith("26.9 is not a number of R2")


def test_right_number_with_the_wrong_measure_is_caught(tmp_path):
    bad = edit(P1, "reached a p99 latency of", "reached a throughput of")
    out = V.verify(bad, WORLD, PLANS["P1"], caller(tmp_path, script()))
    v = verdict(out, "R1")
    assert v["verdict"] == "failed" and failed_gates(v) == ["measure_named"]
    assert "it names throughput" in gate(v, "measure_named")["detail"]
    both = edit(P1, "reached a p99 latency of", "reached a p99 latency and throughput of")
    v = verdict(V.verify(both, WORLD, PLANS["P1"], caller(tmp_path, script())), "R1")
    assert failed_gates(v) == ["measure_named"] and "but also throughput" in gate(v, "measure_named")["detail"]


def test_subject_swap_is_caught(tmp_path):
    bad = edit(P1, "AdaptiveCache reached", "LRU reached")             # R1's numbers given to LRU
    v = verdict(V.verify(bad, WORLD, PLANS["P1"], caller(tmp_path, script())), "R1")
    assert failed_gates(v) == ["subject_named"]


def test_wrong_setting_is_caught(tmp_path):
    papers = fake_papers()
    bad = edit(papers["P1"], "CDN edge trace", "read-heavy trace", papers["P1"]["text"].index("## Results"))
    v = verdict(V.verify(bad, WORLD, PLANS["P1"], caller(tmp_path, script())), "R1")
    assert failed_gates(v) == ["setting_fits"]
    assert "read-heavy trace, which is not the setting of R1" in gate(v, "setting_fits")["detail"]


def test_passes_gates_but_the_model_says_no_is_failed(tmp_path):
    # the measure is a rebuild time: no world measure is named instead, so only the model can see it
    bad = edit(P1, "AdaptiveCache reached a p99 latency of 26.9 ms",
               "AdaptiveCache, judged by p99 latency, took 26.9 ms to rebuild its index")
    ans = {"subject": "yes", "measure": "no", "value": "no", "evidence": "took 26.9 ms to rebuild its index"}
    out = V.verify(bad, WORLD, PLANS["P1"], caller(tmp_path, script([("rebuild", ans)])))
    v = verdict(out, "R1")
    assert all(g["ok"] for g in v["gates"])
    assert v["verdict"] == "failed" and v["model"] == ans
    assert v["reasons"] == ["the verifier says the span does not state its measure",
                            "the verifier says the span does not state its value"]


@pytest.mark.parametrize("evidence,why", [
    (None, "the verifier quoted no evidence"),
    ("AdaptiveCache reached a p99 latency of 62.9 ms", "the verifier's evidence is not found inside the span"),
    ("On the CDN edge trace", "the verifier's evidence is not found inside the span"),   # in the paragraph only
])
def test_missing_evidence_gives_unclear(tmp_path, evidence, why):
    out = V.verify(P1, WORLD, PLANS["P1"], caller(tmp_path, script([("26.9 ms", YES | {"evidence": evidence})])))
    v = verdict(out, "R1")
    assert v["verdict"] == "unclear" and v["reasons"] == [why]


def test_model_unclear_and_no_answer_give_unclear(tmp_path):
    ans = {"subject": "unclear", "measure": "yes", "value": "yes", "evidence": "reached a p99 latency of 26.9 ms"}
    v = verdict(V.verify(P1, WORLD, PLANS["P1"], caller(tmp_path, script([("26.9 ms", ans)]))), "R1")
    assert v["verdict"] == "unclear" and v["reasons"] == ["the verifier is unsure whether the span states its subject"]
    v = verdict(V.verify(P1, WORLD, PLANS["P1"], caller(tmp_path / "b", script([("26.9 ms", "not json")]))), "R1")
    assert v["verdict"] == "unclear" and v["model"] is None
    assert v["reasons"] == ["the verifier gave no valid answer"]


def test_no_beats_unclear_and_evidence(tmp_path):
    ans = {"subject": "unclear", "measure": "no", "value": "yes", "evidence": None}
    v = verdict(V.verify(P1, WORLD, PLANS["P1"], caller(tmp_path, script([("26.9 ms", ans)]))), "R1")
    assert v["verdict"] == "failed"


def test_same_model_note_is_copied(tmp_path):
    raw = {"cache_dir": str(tmp_path / "c"), "allow_same_model": True,
           "roles": {"writer": {"provider": "openai", "base_url": "http://x/v1", "model": "m"},
                     "verifier": {"provider": "fake", "model": "m"}}}
    c = caller(tmp_path, script(), raw)
    assert c.s.notes == [config.SAME_MODEL_NOTE]
    out = V.verify(P1, WORLD, PLANS["P1"], c)
    assert out["notes"] == ["verifier is the same model as writer"]
    out = V.verify(P1, WORLD, PLANS["P1"], c, notes=["pilot run", config.SAME_MODEL_NOTE])
    assert out["notes"] == ["pilot run", "verifier is the same model as writer"]
    assert V.rates([out])["notes"] == out["notes"]


def test_attempt_comes_from_the_paragraph(tmp_path):
    p = copy.deepcopy(P1)
    next(x for x in p["paragraphs"] if x["id"] == "res-1")["attempt"] = 2
    out = V.verify(p, WORLD, PLANS["P1"], caller(tmp_path, script()))
    assert verdict(out, "R1")["attempt"] == 2 and verdict(out, "C1", paragraph="concl-1")["attempt"] == 1


# ------------------------------------------------------------------ claims
@pytest.mark.parametrize("new,ok", [
    ("AdaptiveCache reduces p99 latency", True),
    ("AdaptiveCache raises p99 latency", False),
    ("AdaptiveCache does not reduce p99 latency", False),               # negated: no effect
    ("AdaptiveCache keeps p99 latency", False),                         # no direction word
])
def test_claim_direction(tmp_path, new, ok):
    bad = edit(P1, "AdaptiveCache reduces p99 latency", new)
    v = verdict(V.verify(bad, WORLD, PLANS["P1"], caller(tmp_path, script())), "C1", paragraph="concl-1")
    assert gate(v, "direction_fits")["ok"] is ok
    assert v["verdict"] == ("verified" if ok else "failed")


def test_best_claim_and_claim_without_subject(tmp_path):
    p5 = k_paper("P5")
    out = V.verify(p5, WORLD, PLANS["P5"], caller(tmp_path, script()))
    assert verdict(out, "C1", paragraph="abs-1")["verdict"] == "verified"
    bad = edit(p5, "gives the highest throughput", "gives the lowest throughput")
    v = verdict(V.verify(bad, WORLD, PLANS["P5"], caller(tmp_path, script())), "C1", paragraph="abs-1")
    assert failed_gates(v) == ["direction_fits"]
    p2 = k_paper("P2")                                  # "Adaptive replacement lowers ...": the subject is not named
    v = verdict(V.verify(p2, WORLD, PLANS["P2"], caller(tmp_path, script())), "C1")
    assert failed_gates(v) == ["subject_named"]


# ------------------------------------------------------------------ fact kinds
def test_kinds_parts_tables_citations_and_setup(tmp_path):
    seen = []
    p5 = k_paper("P5")
    out = V.verify(p5, WORLD, PLANS["P5"], caller(tmp_path, script(seen=seen)))
    names = lambda v: [g["name"] for g in v["gates"]]  # noqa: E731
    part1, part2 = verdict(out, "R13", 1), verdict(out, "R13", 2)
    assert names(part1) == ["subject_named", "setting_fits", "numbers_match"]
    assert names(part2) == ["measure_named", "setting_fits", "numbers_match"]
    # the parts are judged together: one model call on both texts; part 2's missing measure name is advisory
    assert part1["verdict"] == part2["verdict"] == "verified" and gate(part2, "measure_named")["binding"] is False
    both = [x for x in seen if x["part"] == "all 2 parts of one fact, read together"]
    assert len(both) == 1 and " … " in both[0]["span"] and "846 req/s" in both[0]["span"]
    f1 = verdict(out, "F1")                             # setup, a fraction printed as a percent: "90%"
    assert names(f1) == ["subject_named", "numbers_match"] and f1["verdict"] == "verified"
    row = verdict(out, "R9")                            # a table row: names from its caption and header too
    assert names(row) == ["subject_named", "measure_named", "setting_fits", "numbers_match"]
    assert row["verdict"] == "verified" and gate(row, "numbers_match")["detail"] == "1,683 and 108 as in the world"
    r11 = verdict(out, "R11")                           # "ClockPro \| CP": evidence with the escaped bar is found
    assert r11["verdict"] == "verified"
    tab = next(x for x in seen if "1,683" in x["span"])
    assert tab["paragraph"].startswith("**Table 1.** Throughput") and "| Policy |" in tab["paragraph"]
    assert not any(x["part"] in ("part 1 of 2", "part 2 of 2") for x in seen)
    bad = edit(p5, "| 1,588 | 52 |", "| 1,588 | 55 |")
    assert failed_gates(verdict(V.verify(bad, WORLD, PLANS["P5"], caller(tmp_path, script())), "R10")) == [
        "numbers_match"]


def test_citation_needs_its_own_reference(tmp_path):
    p2 = k_paper("P2")
    seen = []
    out = V.verify(p2, WORLD, PLANS["P2"], caller(tmp_path, script(seen=seen)))
    v = verdict(out, "F2")                               # neutral citation: settled by code, no model call
    assert [g["name"] for g in v["gates"]] == ["cites_paper", "stance_fits"] and v["verdict"] == "verified"
    assert v["model"] is None and not any("[2]" in x["span"] and "authors" in x["span"] for x in seen)
    bad = edit(p2, "by its authors [2]", "by its authors [1]")
    v = verdict(V.verify(bad, WORLD, PLANS["P2"], caller(tmp_path, script())), "F2")
    assert failed_gates(v) == ["cites_paper"] and "[2]" in gate(v, "cites_paper")["detail"]


def test_citation_stance_by_code_then_model():
    import copy as _c
    w = _c.deepcopy(WORLD)
    f2 = next(f for f in w["facts"] if f["id"] == "F2")
    p2 = k_paper("P2")
    span = next(s for s in p2["spans"] if s["id"] == "F2")
    text = p2["text"][span["start"]:span["end"]]
    for stance, sentence, want in [("agrees", "consistent with", "ok"), ("disagrees", "agrees with", "fail"),
                                   ("disagrees", "does not agree with", "ok"), ("agrees", "", "none")]:
        f2["stance"] = stance
        new = edit(p2, text, f"{text} {sentence}".strip()) if sentence else p2
        sp = next(s for s in new["spans"] if s["id"] == "F2")
        gs = V.gates(sp, new, w, PLANS["P2"])
        st = [g for g in gs if g["name"] == "stance_fits"]
        if want == "none":
            assert st == []                              # no stance words: the verifier judges the stance
        else:
            assert st and st[0]["ok"] == (want == "ok"), (stance, sentence, st)


def test_all_fake_writer_papers_pass(tmp_path):
    c = caller(tmp_path, script())
    papers = fake_papers()
    outs = [V.verify(p, WORLD, PLANS[pid], c) for pid, p in papers.items()]
    assert all(formats.validate(o, "verdicts") == [] for o in outs)
    assert {v["verdict"] for o in outs for v in o["verdicts"]} == {"verified"}
    r = V.rates(outs, PLAN_LIST)
    assert r["facts"]["verified"] == r["facts"]["of"] == 15 and r["claims"]["of"] == 9


def test_comparison_fact(tmp_path):
    w = copy.deepcopy(WORLD)
    w["facts"].append({"id": "F9", "kind": "comparison", "role": "background", "questions": [],
                       "results": ["R2", "R1"], "change": {"value": 99.6, "unit": "%"}})
    # a positive change: checkstep compares a number entry with the signed world change, while write prints sizes
    plan = copy.deepcopy(PLANS["P1"])
    para = next(g for s in plan["sections"] for g in s["paragraphs"] if g["id"] == "res-1")
    para["placements"].append({"fact": "F9", "form": "sentence", "level": "explicit", "questions": []})
    d = write.draft(plan, w, write.FakeWriter())
    paper = checkstep.fill(d, plan, w)
    out = V.verify(paper, w, plan, caller(tmp_path, script()))
    v = verdict(out, "F9")
    assert [g["name"] for g in v["gates"]] == ["subject_named", "measure_named", "setting_fits", "numbers_match"]
    assert v["verdict"] == "verified", v
    bad = edit(paper, "99.6%", "98.6%")
    assert failed_gates(verdict(V.verify(bad, w, plan, caller(tmp_path, script())), "F9")) == ["numbers_match"]


def test_numbers_at_printed_precision():
    n = V.Num("value", 26.9, 1)
    assert V.matches("26.9", n) and V.matches("26.90", n)
    assert not V.matches("27", n) and not V.matches("26.8", n)
    assert V.matches("29.0", V.Num("value", 29.0, 0)) and V.matches("29", V.Num("value", 29.0, 0))
    assert V.matches("12.40", V.Num("value", 12.4, 2)) and not V.matches("12.4", V.Num("value", 12.4, 2))
    assert V.matches("1,683", V.Num("value", 1683.0, 0))
    assert V.matches("90", V.Num("value", 0.9, 1, percent=True)) and V.matches("0.9", V.Num("value", 0.9, 1, True))
    assert V.matches("18", V.Num("pooled_change", 18.0, 0))
    names = V.Names.of(WORLD)
    assert V.number_hits("on the 16-core server [2], see Table 1: 26.9 ms", names) == ["26.9"]


# ------------------------------------------------------------------ failed papers, files
def test_failed_paper_and_rates_with_plans(tmp_path):
    failed = copy.deepcopy(P1) | {"status": "failed", "text": "", "paragraphs": [], "spans": [], "numbers": []}
    out = V.verify(failed, WORLD, PLANS["P1"], caller(tmp_path, script()))
    assert out["verdicts"] == [] and formats.validate(out, "verdicts") == []
    r = V.rates([out], [PLANS["P1"]])
    assert r["facts"] | {"ci95": None} == {"verified": 0, "of": 2, "rate": 0.0, "ci95": None, "failed": 0,
                                           "unclear": 0, "missing": 2}
    assert r["claims"]["missing"] == 2


def test_verify_files(tmp_path):
    src = tmp_path / "in" / "paper-caching-demo-P1.json"
    src.parent.mkdir()
    src.write_text(json.dumps(P1), encoding="utf-8")
    paths = V.verify_files([src], DATA / "world-caching-demo.json", DATA / "d-plans-caching-demo.json",
                           tmp_path / "out", caller(tmp_path, script()))
    assert [p.name for p in paths] == ["verdicts-caching-demo-P1.json"]
    got = json.loads(paths[0].read_text(encoding="utf-8"))
    assert formats.validate(got, "verdicts") == [] and len(got["verdicts"]) == 4


def test_prompt_and_output_schema():
    it = V.model_input(P1["spans"][1], P1, V.target(P1["spans"][1], P1, WORLD, PLANS["P1"]))
    text = V.render(it)
    assert "{{input}}" not in text and json.dumps(it, ensure_ascii=False) in text
    assert text.count("## Example") == 3 and "(normal)" in text and "(confusing" in text and "(missing" in text
    schema = V.model_schema()
    fixture = json.loads((DATA / "verdicts-caching-demo-P1.json").read_text(encoding="utf-8"))
    for v in fixture["verdicts"]:
        if v["model"]:
            assert llm.validate(schema, v["model"]) is None
    assert llm.validate(schema, {"subject": "maybe", "measure": "yes", "value": "yes", "evidence": None})


# ------------------------------------------------------------------ rates
def vfile(pid, rows, notes=()):
    """A hand-made verdicts file: rows = (kind, id, part, paragraph, verdict, reason gate or None)."""
    vs = []
    for i, (kind, sid, part, para, verdict_, bad) in enumerate(rows):
        gates = [{"name": "subject_named", "ok": bad != "subject_named", "detail": "-"},
                 {"name": "numbers_match", "ok": bad != "numbers_match", "detail": "-"}]
        model = None if bad else ({"subject": "yes", "measure": "yes", "value": "yes", "evidence": "x"}
                                  if verdict_ == "verified" else
                                  {"subject": "yes", "measure": "no" if verdict_ == "failed" else "unclear",
                                   "value": "yes", "evidence": "x"})
        vs.append({"span": {"kind": kind, "id": sid, "part": part, "paragraph": para, "start": i, "end": i + 1},
                   "gates": gates, "model": model, "verdict": verdict_, "reasons": [] if verdict_ == "verified"
                   else ["-"], "attempt": 1})
    out = {"format": V.FORMAT, "paper": pid, "verifier": {"provider": "fake", "model": "m", "prompt": V.PROMPT},
           "notes": list(notes), "verdicts": vs}
    assert formats.validate(out, "verdicts") == []
    return out


def test_rates_on_a_hand_checked_set():
    a = vfile("P1", [("fact", "R1", None, "res-1", "verified", None),
                     ("fact", "R2", None, "res-1", "failed", "numbers_match"),
                     ("fact", "R4", 1, "setup-1", "verified", None),           # distributed: both parts verified
                     ("fact", "R4", 2, "res-1", "verified", None),
                     ("claim", "C1", None, "abs-1", "verified", None),
                     ("claim", "C1", None, "concl-1", "failed", None)])
    b = vfile("P2", [("fact", "R3", None, "res-1", "verified", None),
                     ("fact", "R5", 1, "method-1", "verified", None),          # distributed: part 2 unclear
                     ("fact", "R5", 2, "res-1", "unclear", None),
                     ("fact", "R6", None, "res-1", "failed", "subject_named"),
                     ("claim", "C1", None, "concl-1", "verified", None)], notes=[config.SAME_MODEL_NOTE])
    r = V.rates([a, b])
    # facts: R1 yes, R2 no, R4 yes (2 parts), R3 yes, R5 unclear, R6 no -> 3 of 6
    assert r["facts"] == {"verified": 3, "of": 6, "rate": 0.5, "ci95": [0.1181, 0.8819], "failed": 2, "unclear": 1,
                          "missing": 0}
    # claims per span: 2 of 3
    assert r["claims"] == {"verified": 2, "of": 3, "rate": 0.6667, "ci95": [0.0943, 0.9916], "failed": 1,
                           "unclear": 0, "missing": 0}
    assert r["spans"] == {"verified": 7, "failed": 3, "unclear": 1}
    assert r["top_reasons"] == {"failed": [["gate: numbers_match", 1], ["model: measure no", 1],
                                           ["gate: subject_named", 1]],
                                "unclear": [["model: measure unclear", 1]]}
    assert r["notes"] == [config.SAME_MODEL_NOTE]
    # the exact intervals are the textbook Clopper-Pearson values
    assert clopper_pearson(3, 6) == [0.1181, 0.8819] and clopper_pearson(2, 3) == [0.0943, 0.9916]


# ------------------------------------------------------------------ hand labels
def test_export_labels_and_agreement(tmp_path):
    out = V.verify(P1, WORLD, PLANS["P1"], caller(tmp_path, script([R2_NO])))
    path = tmp_path / "labels.csv"
    info = V.export_labels([out], [P1], path, world=WORLD, plans=PLAN_LIST)
    assert info["rows"] == 4 and info["key"] is None
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert [r["label"] for r in rows] == [""] * 4
    r1 = next(r for r in rows if r["fact"] == "R1")
    assert r1["span"] == P1["text"][551:620] and r1["verdict"] == "verified"
    assert r1["fact_in_words"] == ("subject: AdaptiveCache; measure: p99 latency; setting: CDN edge trace, 16-core "
                                   "server; value: 26.9 ms (standard deviation 2.2 ms, over 5 runs)")
    # verdicts: C1 verified, R1 verified, R2 failed (model: measure no), C1 verified; labels: yes, yes, yes, no
    for r, lab in zip(rows, ["yes", "yes", "yes", "no"]):
        r["label"] = lab
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=V.COLUMNS)
        w.writeheader()
        w.writerows(rows)
    a = V.agreement(path)
    # pairs (model, label): (yes, yes), (yes, yes), (no, yes), (yes, no) -> 2 of 4 agree
    # p_o = 0.5; model yes 3/4, label yes 3/4: p_e = 0.75*0.75 + 0.25*0.25 = 0.625; kappa = (0.5-0.625)/0.375 = -1/3
    assert a["scored"] == 4 and a["agree"] == 2 and a["percent_agreement"] == 50.0
    assert a["kappa"] == -0.3333 and a["ci95"] == [6.76, 93.24]
    assert a["counts"] == {"model_yes_label_yes": 2, "model_yes_label_no": 1, "model_no_label_yes": 1,
                           "model_no_label_no": 0}


def test_blind_labels_and_kappa():
    assert V.kappa([("yes", "yes"), ("yes", "no"), ("no", "no"), ("no", "no")]) == 0.5
    assert V.kappa([]) is None and V.kappa([("yes", "yes")]) is None


def test_blind_export_hides_the_verdict(tmp_path):
    out = V.verify(P1, WORLD, PLANS["P1"], caller(tmp_path, script([R2_NO])))
    path = tmp_path / "blind.csv"
    info = V.export_labels([out], [P1], path, world=WORLD, plans=PLAN_LIST, blind=True)
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert {r["verdict"] for r in rows} == {""} and Path(info["key"]).is_file()
    for r in rows:
        r["label"] = "yes" if r["fact"] != "R2" else "no"
    rows[0]["label"] = ""
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=V.COLUMNS)
        w.writeheader()
        w.writerows(rows)
    a = V.agreement(path)
    assert a["unlabeled"] == 1 and a["scored"] == 3 and a["agree"] == 3 and a["kappa"] == 1.0


def test_number_inside_a_name_counts_for_its_own_fact():
    """'the 24-core VM has 24 cores in total': the alias '24 cores' holds the setup value; it still counts."""
    w = copy.deepcopy(WORLD)
    w["entities"]["new:condition:x"] = {"id": "new:condition:x", "kind": "condition", "name": "24-core VM",
                                        "aliases": ["24 cores"], "fields": {"cores": 24}, "new": True}
    w["facts"].append({"id": "F99", "kind": "setup", "role": "background", "questions": [],
                       "entity": "new:condition:x", "field": "cores", "value": 24})
    text = "the 24-core VM has 24 cores in total"
    span = {"kind": "fact", "id": "F99", "part": None, "paragraph": "setup-1", "start": 0, "end": len(text),
            "form": "sentence", "level": "explicit"}
    paper = {"paper": "P1", "text": text, "spans": [span], "references": [],
             "paragraphs": [{"id": "setup-1", "section": "experimental_setup", "start": 0, "end": len(text)}]}
    g = gate({"gates": V.gates(span, paper, w, PLANS["P1"])}, "numbers_match")
    assert g["ok"], g
    wrong = {**paper, "text": "the 24-core VM has 32 cores in total"}
    assert not gate({"gates": V.gates(span, wrong, w, PLANS["P1"])}, "numbers_match")["ok"]
