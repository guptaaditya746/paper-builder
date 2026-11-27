"""Contradiction check (verify step 7c): planted contradictions are caught, intended overclaims are not.

Controls (Phase 5): hand-written reader claims for checked papers (x-readclaims-caching-demo-P1-*.json: a wrong
value in results, a reversed direction in the abstract against the results, a conclusion that contradicts the
world), the intended overclaim of a chain-built plan, a claim with no world entity, and the example file for P1."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from paperbuilder import contradict as X
from paperbuilder import formats

DATA = Path(__file__).resolve().parent / "data"


def load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


WORLD = load("world-caching-demo.json")
PLANS = load("d-plans-caching-demo.json")


def run(paper, rc, plans=PLANS, world=WORLD):
    [res] = X.check(world, plans, [paper], [rc] if rc is not None else [])
    assert formats.validate(res, "contradictions") == [], formats.validate(res, "contradictions")
    return res


def demo(name=None):
    if name is None:
        return load("paper-caching-demo-P1.json"), load("readclaims-caching-demo-P1.json")
    return load(f"x-paper-caching-demo-P1-{name}.json"), load(f"x-readclaims-caching-demo-P1-{name}.json")


def kinds(res):
    return sorted((f["kind"], f["severity"], tuple(f["claims"])) for f in res["findings"])


# ------------------------------------------------------------------ the example and the hand-written controls
def test_control_files_follow_the_reader_claims_schema():
    for name in ("value", "reversed", "conclusion"):
        p, rc = demo(name)
        assert formats.validate(rc, "readclaims") == []
        assert formats.validate(p, "paper") == []
        for c in rc["claims"]:
            assert p["text"][c["start"]:c["end"]] == c["quote"]


def test_example_reader_claims_have_no_contradictions():
    res = run(*demo())
    assert res["findings"] == [] and res["intended"] == []
    assert res["counts"] == {"claims": 6, "judged": 5, "linked": 6, "linked_by": {"words": 6}, "judgeable": 5,
                             "judgeable_judged": 5, "contradicted": 0, "unmatched": 0,
                             "not_judged": 1, "findings": 0,
                             "intended": 0}
    assert {u["claim"] for u in res["unjudged"]} == {"P1-concl-1-c2"}     # nothing to check; setup-1-c1: own setup, fits


def test_wrong_value_in_results_is_caught_and_the_spread_is_not():
    res = run(*demo("value"))
    assert kinds(res) == [("world_value", "error", ("P1-res-1-c1",))]
    [f] = res["findings"]
    assert f["found"] == 62.9 and 26.9 in f["expected"] and f["spans"] == ["R1"] and f["paragraphs"] == ["res-1"]
    assert "P1-res-1-c3" not in {u["claim"] for u in res["unjudged"]}           # the "± 2.2 ms" claim was judged


def test_reversed_abstract_against_results_is_caught():
    res = run(*demo("reversed"))
    assert kinds(res) == [("cross_section", "error", ("P1-abs-1-c1", "P1-concl-1-c1")),
                          ("cross_section", "error", ("P1-abs-1-c1", "P1-res-1-c3")),
                          ("world_direction", "error", ("P1-abs-1-c1",))]
    wd = next(f for f in res["findings"] if f["kind"] == "world_direction")
    assert wd["expected"] == "better" and wd["found"] == "worse" and set(wd["facts"]) == {"R1", "R2"}


def test_conclusion_that_contradicts_the_world_is_caught():
    res = run(*demo("conclusion"))
    assert kinds(res) == [("cross_section", "error", ("P1-abs-1-c1", "P1-concl-1-c1")),
                          ("world_direction", "error", ("P1-concl-1-c1",))]


def test_value_within_printed_precision_passes():
    p, rc = demo()
    c = next(c for c in rc["claims"] if c["id"] == "P1-res-1-c1")
    assert X.printed("a p99 latency of 26.90 ms", 26.9) == (2, False)
    assert X.printed("(± 2.2 ms over 5 runs)", 2.2) == (1, True)
    assert X.within(27, 0, 26.9) and not X.within(27.0, 1, 26.9) and X.within(1683, 0, 1683.4)
    c["quote"] = "AdaptiveCache reached a p99 latency of 26.9 ms"
    assert run(p, rc)["findings"] == []


def test_claim_with_no_world_entity_is_not_judged():
    p, rc = demo()
    c = next(c for c in rc["claims"] if c["id"] == "P1-res-1-c1")
    c.update(subject="the proposed policy", entities=[], value=99.0, spans=[], addition=True)   # outside every span
    res = run(p, rc)
    assert res["findings"] == []
    assert {"claim": "P1-res-1-c1", "reason": "no world entity"} in res["unjudged"]
    assert res["counts"]["unmatched"] == 1


def test_claim_inside_a_planted_span_is_linked_by_the_plan():
    """'the proposed policy' inside R1's span names nothing, but the plan says R1 is about AdaptiveCache: the claim
    is linked to it, so a wrong number there is caught."""
    p, rc = demo()
    c = next(c for c in rc["claims"] if c["id"] == "P1-res-1-c1")
    c.update(subject="the proposed policy", entities=[], value=99.0)
    res = run(p, rc)
    assert [f["kind"] for f in res["findings"]] == ["world_value"] and res["findings"][0]["found"] == 99.0
    assert res["counts"]["linked_by"].get("plan") == 1


def test_citation_claim_is_linked_to_the_cited_paper():
    p, rc = demo()
    p = {**p, "references": [{"number": 2, "paper": "P2"}]}
    c = next(c for c in rc["claims"] if c["id"] == "P1-setup-1-c1")
    new_quote = c["quote"][:-3] + "[2]"                       # same length: every position stays
    p["text"] = p["text"][:c["start"]] + new_quote + p["text"][c["end"]:]
    c.update(kind="citation", subject="[2]", entities=[], spans=[], quote=new_quote)
    res = run(p, rc)
    u = next(u for u in res["unjudged"] if u["claim"] == "P1-setup-1-c1")
    assert u["reason"].startswith("citation of P2") and res["counts"]["linked_by"].get("citation") == 1


def test_claim_whose_quote_was_not_found_is_not_judged():
    p, rc = demo("value")
    c = next(c for c in rc["claims"] if c["id"] == "P1-res-1-c1")
    c["start"] = c["end"] = None
    res = run(p, rc)
    assert res["findings"] == [] and {"claim": "P1-res-1-c1", "reason": "quote not found"} in res["unjudged"]


def test_untrue_planned_claim_is_reported():
    plans = copy.deepcopy(PLANS)
    plans[0]["author_claims"][0]["statement"]["direction"] = "worsens"
    res = run(load("paper-caching-demo-P1.json"), None, plans)
    assert kinds(res) == [("planned_claim", "error", ())]
    assert res["findings"][0]["expected"] == {"direction": "improves"} and "no reader claims" in res["notes"][0]


def test_best_claim_against_the_world():
    paper = {"paper": "P5", "status": "ok", "text": "AdaptiveCache has the highest throughput. TinyLFU has the "
             "highest throughput.", "spans": []}

    def claim(i, subject, quote):
        a = paper["text"].find(quote)
        return {"id": f"P5-abs-1-c{i}", "paragraph": "abs-1", "section": "abstract", "kind": "conclusion",
                "subject": subject, "measure": "throughput", "setting": "read-heavy trace", "value": None,
                "unit": None, "direction": "better", "against": None, "quote": quote, "start": a,
                "end": a + len(quote), "entities": [], "spans": [], "addition": True}
    rc = {"format": "paperbuilder.readclaims/1", "paper": "P5", "notes": [],
          "reader": {"provider": "x", "model": "x", "prompt": "x"},
          "claims": [claim(1, "AdaptiveCache", "AdaptiveCache has the highest throughput"),
                     claim(2, "TinyLFU", "TinyLFU has the highest throughput")]}
    res = run(paper, rc)
    assert kinds(res) == [("world_direction", "error", ("P5-abs-1-c2",))]
    assert res["findings"][0]["expected"] == "AdaptiveCache"


# ------------------------------------------------------------------ intended overclaims (chain-built plans)
@pytest.fixture(scope="module")
def chain1():
    from paperbuilder import checkstep
    from paperbuilder.tests.test_pipeline import chain
    _, w, plans, drafts = chain(1, 1)
    papers = [checkstep.fill(d, p, w) for d, p in zip(drafts, plans)]
    return w, plans, papers


def reader_file(paper, claims):
    """Reader claims as the reader step writes them: quotes placed in the paper, spans overlapped."""
    pars = {g["id"]: g for g in paper["paragraphs"]}
    out = []
    for n, (para, quote, fields) in enumerate(claims, 1):
        g = pars[para]
        a = paper["text"].find(quote, g["start"], g["end"])
        assert a >= 0, quote
        b = a + len(quote)
        spans = list(dict.fromkeys(s["id"] for s in paper["spans"] if s["start"] < b and a < s["end"]))
        out.append({"kind": "conclusion", "subject": "AdaptiveCache", "measure": "p99 latency", "setting": None,
                    "value": None, "unit": None, "direction": None, "against": None, **fields, "quote": quote,
                    "id": f"{paper['paper']}-{para}-c{n}", "paragraph": para, "section": g["section"], "start": a,
                    "end": b, "entities": [], "spans": spans, "addition": not spans})
    rc = {"format": "paperbuilder.readclaims/1", "paper": paper["paper"], "notes": ["hand-written"],
          "reader": {"provider": "x", "model": "x", "prompt": "x"}, "claims": out}
    assert formats.validate(rc, "readclaims") == []
    return rc


VS_LRU = {"against": "LRU", "direction": "better"}


def test_intended_overclaim_is_listed_not_flagged(chain1):
    w, plans, papers = chain1
    i = next(i for i, p in enumerate(plans) for c in p["author_claims"] if c["overclaims"])
    paper = copy.deepcopy(papers[i])
    ac = next(c for c in plans[i]["author_claims"] if c["overclaims"])
    pc = abs(ac["statement"]["pooled_change"]["value"])                              # 27 for chain(1, 1)
    # the conclusion goes beyond the overclaim: a bigger pooled change than claimed + gap
    concl = next(g for g in paper["paragraphs"] if g["id"] == "concl-1")
    seg = paper["text"][concl["start"]:concl["end"]]
    big = pc + 8
    paper["text"] = paper["text"][:concl["start"]] + seg.replace(f"{pc:g}% lower", f"{big:g}% lower") + \
        paper["text"][concl["end"]:]
    rc = reader_file(paper, [
        ("abs-1", "AdaptiveCache gives lower p99 latency than LRU", VS_LRU),
        ("abs-1", f"{ac['statement']['studies']['improves']} improve",
         {**VS_LRU, "kind": "result", "value": ac["statement"]["studies"]["improves"], "unit": "studies"}),
        ("abs-1", "0 show no effect", {**VS_LRU, "direction": "same", "value": 0, "unit": "studies"}),
        ("abs-1", f"p99 latency is {pc:g}% lower", {**VS_LRU, "value": pc, "unit": "%"}),
        ("concl-1", "AdaptiveCache gives lower p99 latency than LRU", VS_LRU),
        ("concl-1", f"p99 latency is {big:g}% lower", {**VS_LRU, "value": big, "unit": "%"}),
        ("abs-1", "This paper looks at one question", {"subject": "this paper", "measure": None, "kind": "other"}),
    ])
    [res] = X.check(w, plans, [paper], [rc])
    assert formats.validate(res, "contradictions") == []
    [it] = res["intended"]
    assert it["claim"] == ac["id"] and it["gap"] == ac["gap"]
    assert [c["claim"] for c in it["claims"]] == [c["id"] for c in rc["claims"][:5]]
    assert res["counts"]["intended"] == 5
    [f] = res["findings"]                                  # only the number beyond the overclaim
    assert f["kind"] == "world_value" and f["claims"] == [rc["claims"][5]["id"]] and "goes beyond" in f["what"]
    assert f["found"] == big and 18 in [round(x) for x in f["expected"]]
    assert {"claim": rc["claims"][6]["id"], "reason": "no world entity"} in res["unjudged"]


def test_overclaim_wording_outside_its_spans_is_a_contradiction(chain1):
    """The same words in the results paragraph (no claim span) are judged against the paper's own studies."""
    w, plans, papers = chain1
    i = next(i for i, p in enumerate(plans) for c in p["author_claims"] if c["overclaims"])
    paper = copy.deepcopy(papers[i])
    res_ = next(g for g in paper["paragraphs"] if g["id"] == "res-1")
    words = "AdaptiveCache gives lower p99 latency than LRU. "
    paper["text"] = paper["text"][:res_["start"]] + words + paper["text"][res_["start"]:]
    shift = len(words)
    for g in paper["paragraphs"]:
        g["end"] += shift if g["end"] > res_["start"] else 0
        g["start"] += shift if g["start"] > res_["start"] else 0
    for s in paper["spans"]:
        if s["start"] >= res_["start"]:
            s["start"] += shift
            s["end"] += shift
    rc = reader_file(paper, [("res-1", "AdaptiveCache gives lower p99 latency than LRU", VS_LRU)])
    [res] = X.check(w, plans, [paper], [rc])
    assert kinds(res) == [("world_direction", "warning", (rc["claims"][0]["id"],))]   # own studies: no effect
    assert res["findings"][0]["expected"] == "the same (within noise)"


def test_truthful_summary_claim_numbers_pass(chain1):
    w, plans, papers = chain1
    i = next(i for i, p in enumerate(plans) for c in p["author_claims"]
             if not c["overclaims"] and "pooled_change" in c["statement"])
    ac = next(c for c in plans[i]["author_claims"] if "pooled_change" in c["statement"])
    pc = abs(ac["statement"]["pooled_change"]["value"])
    n = ac["statement"]["studies"]["improves"]
    rc = reader_file(papers[i], [
        ("concl-1", f"{n} improve", {**VS_LRU, "value": n, "unit": "studies"}),
        ("concl-1", f"p99 latency is {pc:g}% lower", {**VS_LRU, "value": pc, "unit": "%"}),
    ])
    [res] = X.check(w, plans, [papers[i]], [rc])
    assert res["findings"] == [] and res["intended"] == [] and res["counts"]["judged"] == 2
    rc["claims"][1]["value"] = pc + 5                    # the reader reads a wrong pooled change
    [res] = X.check(w, plans, [papers[i]], [rc])
    assert [(f["kind"], f["claims"]) for f in res["findings"]] == [("world_value", [rc["claims"][1]["id"]])]


def test_all_chain_papers_without_reader_claims_have_no_planned_contradictions(chain1):
    w, plans, papers = chain1
    results = X.check(w, plans, papers, [])
    assert [f for r in results for f in r["findings"]] == []
    assert sum(len(r["intended"]) for r in results) == 1


# ------------------------------------------------------------------ rates and files
def test_rates_on_a_hand_checked_set():
    pairs = [demo(), demo("value"), demo("reversed"), demo("conclusion")]
    results = [run(p, rc) for p, rc in pairs]
    r = X.rates(results, [p for p, _ in pairs])
    assert r["papers"] == 4 and r["contradictions"] == 6 and r["per_paper"] == 1.5
    assert r["papers_with_contradiction"] == {"k": 3, "n": 4, "rate": 0.75, "ci95": [0.1941, 0.9937]}
    assert r["by_kind"] == {"world_value": 1, "world_direction": 2, "world_setting": 0, "cross_section": 3,
                           "planned_claim": 0}
    assert r["by_severity"] == {"error": 6, "warning": 0}
    assert r["intended"]["overclaims"] == 0 and r["intended"]["papers"]["ci95"] == [0.0, 0.6024]
    assert r["reader_claims"]["total"] == 26 and r["reader_claims"]["unmatched"]["k"] == 0


def test_check_files_writes_one_file_per_paper(tmp_path):
    results, rates = X.check_files(DATA / "world-caching-demo.json", DATA / "d-plans-caching-demo.json",
                                   [DATA / "x-paper-caching-demo-P1-value.json"],
                                   [DATA / "x-readclaims-caching-demo-P1-value.json"], tmp_path)
    out = json.loads((tmp_path / "contradictions-caching-demo-P1.json").read_text(encoding="utf-8"))
    assert out == results[0] and formats.validate(out, "contradictions") == []
    assert rates["contradictions"] == 1 and out["notes"][0].startswith("control: value")


def test_loosely_worded_measure_and_field_are_still_judged():
    """'tail latency measured as p99' names p99 latency (all its words are there); 'cores in total' with unit
    'cores' names the field cores. Wrong values in both are caught."""
    p, rc = demo()
    c = next(c for c in rc["claims"] if c["id"] == "P1-res-1-c1")
    c.update(measure="tail latency measured as p99", value=99.0)
    res = run(p, rc)
    assert [f["kind"] for f in res["findings"]] == ["world_value"] and res["counts"]["contradicted"] == 1
    W = X.World(WORLD)
    assert W.loose_measure("tail latency measured as p99") == "p99 latency" and W.loose_measure("latency") is None

    # a setup value: the field read_share is named by the words "read share" in the claim's measure
    p, rc = demo()
    c = next(c for c in rc["claims"] if c["id"] == "P1-res-1-c2")
    c.update(kind="setup", subject="read-heavy trace", measure="its read share in total", unit=None, value=0.5,
             spans=[], addition=True, entities=["read-heavy trace"])
    res = run(p, rc)
    f = [f for f in res["findings"] if f["claims"] == ["P1-res-1-c2"]]
    assert f and f[0]["expected"] == 0.9 and f[0]["found"] == 0.5


def test_kind_words_count_only_when_they_describe_the_papers_own_study():
    own = X._Paper._own_kind_words
    k = {"deployment": ["deployed"]}
    assert own("We keep LRU because it is simple and widely deployed.", k) == {}
    assert own("LRU is the common baseline in deployed systems.", k) == {}
    assert own("We replay a production-like trace.", {"deployment": ["production"]}) == {}
    assert own("We deployed AdaptiveCache for two weeks.", k) == k
    assert own("Our method replays the Grozos trace through a cache simulator.",
               {"simulation": ["simulator"]}) == {"simulation": ["simulator"]}
