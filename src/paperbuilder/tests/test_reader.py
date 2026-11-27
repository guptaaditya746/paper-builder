"""Blind reader (verify step 7b) with scripted fake readers: placing quotes, entities, spans, additions, precision and
coverage, notes. No model calls."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from paperbuilder import checkstep, config, formats, llm, reader, write
from paperbuilder.stats import clopper_pearson

HERE = Path(__file__).parent / "data"
PAPER = json.loads((HERE / "paper-caching-demo-P1.json").read_text(encoding="utf-8"))
WORLD = json.loads((HERE / "world-caching-demo.json").read_text(encoding="utf-8"))
DEMO = json.loads((HERE / "readclaims-caching-demo-P1.json").read_text(encoding="utf-8"))
INPUT = re.compile(r"## Your input\n\n```json\n(.*?)\n```", re.S)


# ------------------------------------------------------------------ helpers
def inp(user: str) -> dict:
    """The input JSON of a rendered reader prompt."""
    return json.loads(INPUT.search(user).group(1))


def claim(quote: str, kind: str = "other", subject: str = "x", **kw) -> dict:
    base = {"kind": kind, "subject": subject, "measure": None, "setting": None, "value": None, "unit": None,
            "direction": None, "against": None, "quote": quote}
    return base | kw


def caller(tmp_path, answers, notes_same_model: bool = False, seen: list | None = None) -> llm.Caller:
    """A caller whose fake reader answers by paragraph text: answers(paragraph, section) -> list of claims."""
    roles = {"reader": {"provider": "fake", "model": "fake-reader"}}
    raw = {"cache_dir": str(tmp_path / "cache"), "roles": roles}
    if notes_same_model:
        raw |= {"allow_same_model": True,
                "roles": roles | {"writer": {"provider": "openai", "base_url": "http://x/v1", "model": "m"},
                                  "verifier": {"provider": "fake", "model": "m"}}}
    s = config.settings(raw, tmp_path)

    def fake(role, system, user):
        assert role == "reader"
        if seen is not None:
            seen.append(user)
        x = inp(user)
        got = answers(x["paragraph"], x["section"])
        return got if isinstance(got, str) else json.dumps({"claims": got})
    return llm.Caller(s, tmp_path / "run", fake=fake, use_cache=False)


def demo_answers(paper: dict = PAPER, extra: dict | None = None):
    """The demo reader: the claims of readclaims-caching-demo-P1.json, by paragraph, plus extra[paragraph id]."""
    by: dict[str, list] = {}
    for c in DEMO["claims"]:
        by.setdefault(c["paragraph"], []).append({k: c[k] for k in reader.CLAIM_FIELDS})
    for k, v in (extra or {}).items():
        by.setdefault(k, []).extend(v)
    texts = {paper["text"][p["start"]:p["end"]]: p["id"] for p in paper["paragraphs"]}
    return lambda par, sec: by.get(texts[par], [])


def insert(paper: dict, at: int, s: str) -> dict:
    """A copy of a checked paper with s inserted at offset `at`: later positions move, the paragraph that ends at
    `at` grows, spans never grow."""
    p = copy.deepcopy(paper)
    p["text"] = p["text"][:at] + s + p["text"][at:]
    for x in p["paragraphs"]:
        x["start"] += len(s) if x["start"] > at else 0
        x["end"] += len(s) if x["end"] >= at else 0
    for x in p["spans"] + p["numbers"]:
        x["start"] += len(s) if x["start"] >= at else 0
        x["end"] += len(s) if x["end"] > at else 0
    return p


def par_of(paper: dict, pid: str) -> dict:
    return next(p for p in paper["paragraphs"] if p["id"] == pid)


def span_texts_reader(paper: dict, extra: dict | None = None):
    """A reader that quotes exactly the text of every planted prose span of the paragraph, plus extra[paragraph]."""
    texts = {paper["text"][p["start"]:p["end"]]: p for p in paper["paragraphs"]}

    def answers(par, sec):
        p = texts[par]
        out = [claim(paper["text"][s["start"]:s["end"]], "result") for s in reader.prose_spans(paper)
               if s["paragraph"] == p["id"]]
        return out + [claim(q) for q in (extra or {}).get(p["id"], [])]
    return answers


# ------------------------------------------------------------------ prompt
def test_prompt_shows_one_paragraph_and_its_section_only(tmp_path):
    seen: list[str] = []
    reader.read(PAPER, WORLD, caller(tmp_path, demo_answers(), seen=seen), [])
    assert len(seen) == len(PAPER["paragraphs"])
    pars = [PAPER["text"][p["start"]:p["end"]] for p in PAPER["paragraphs"]]
    got = sorted((inp(u)["paragraph"], inp(u)["section"], u) for u in seen)          # calls run in parallel
    assert [g[:2] for g in got] == sorted((par, p["section"]) for par, p in zip(pars, PAPER["paragraphs"]))
    for par, _, user in got:
        assert not [o for o in pars if o != par and o in user]          # no other paragraph
        for word in ("⟦", "R1", "C1", "q1", "Does AdaptiveCache", "26.9"):    # no markers, ids, question, facts
            assert word not in user or word in par


def test_prompt_examples_are_valid_answers_with_verbatim_quotes():
    text = reader.PROMPT_FILE.read_text(encoding="utf-8")
    blocks = re.findall(r"```json\n(.*?)\n```", text, re.S)
    pairs = [(json.loads(a), json.loads(b)) for a, b in zip(blocks[0:6:2], blocks[1:6:2])]
    assert len(pairs) == 3
    for i, o in pairs:
        assert llm.validate(reader.answer_schema(), o) is None
        assert all(c["quote"] in i["paragraph"] for c in o["claims"])
    assert "{{input}}" in text and "{{input}}" not in reader.render("p", "results")


# ------------------------------------------------------------------ placing and marking
def test_demo_reader_reproduces_the_example_file(tmp_path):
    rc = reader.read(PAPER, WORLD, caller(tmp_path, demo_answers()), [])
    assert formats.validate(rc, "readclaims") == []
    assert rc["claims"] == DEMO["claims"]
    assert rc["reader"] == {"provider": "fake", "model": "fake-reader", "prompt": "read_paragraph_v1"}


def test_planted_addition_outside_all_spans_is_caught(tmp_path):
    p = par_of(PAPER, "intro-1")
    s = " AdaptiveCache also needs less memory than LRU on the read-heavy trace."
    paper = insert(PAPER, p["end"], s)
    assert formats.validate(paper, "paper") == []
    rc = reader.read(paper, WORLD, caller(tmp_path, demo_answers(paper, {"intro-1": [
        claim("AdaptiveCache also needs less memory than LRU on the read-heavy trace", "comparison")]})), [])
    add = next(c for c in rc["claims"] if c["paragraph"] == "intro-1")
    assert add["id"] == "P1-intro-1-c1" and add["addition"] and add["spans"] == []
    assert add["entities"] == ["AdaptiveCache", "LRU", "read-heavy trace"]
    assert paper["text"][add["start"]:add["end"]] == add["quote"]
    # every claim of the demo keeps its verdict in the moved paper
    assert [(c["id"], c["addition"]) for c in rc["claims"] if c["paragraph"] != "intro-1"] == \
           [(c["id"], c["addition"]) for c in DEMO["claims"]]
    pr = reader.precision([rc], [paper])
    assert pr["additions"] == 3 and add["quote"] in [a["quote"] for a in pr["additions_list"]]


def test_inside_partly_inside_and_no_entity(tmp_path):
    concl = "AdaptiveCache reduces p99 latency compared with LRU"
    answers = {"concl-1": [claim(concl), claim(concl + "."), claim(concl + ", which makes it"),
                           claim("which makes it a good default for edge caches")],
               "intro-1": [claim("Caches in front of content delivery servers must keep slow requests rare")]}
    texts = {PAPER["text"][p["start"]:p["end"]]: p["id"] for p in PAPER["paragraphs"]}
    rc = reader.read(PAPER, WORLD, caller(tmp_path, lambda par, sec: answers.get(texts[par], [])), [])
    got = {c["id"]: (c["addition"], c["spans"], c["entities"]) for c in rc["claims"]}
    assert got["P1-concl-1-c1"] == (False, ["C1"], ["AdaptiveCache", "LRU", "p99 latency"])   # wholly inside
    assert got["P1-concl-1-c2"][0] is False                    # a closing full stop does not stick out
    assert got["P1-concl-1-c3"][0] is True                     # partly inside: adds words the plan did not plant
    assert got["P1-concl-1-c4"] == (False, [], [])             # outside, but names no world entity
    assert got["P1-intro-1-c1"] == (False, [], [])


def test_entities_whole_word_case_blind_longest_first():
    world = {"entities": {"LRU": {"name": "LRU", "aliases": []}, "LRU-K": {"name": "LRU-K", "aliases": ["LRUK"]},
                          "AC": {"name": "AdaptiveCache", "aliases": ["AC"]},
                          "sec9": {"name": "section 9", "aliases": []}}}
    t = reader.name_table(world)
    assert reader.entities_in("LRU-K wins", t) == ["LRU-K"]
    assert reader.entities_in("lru-k beats plain lru", t) == ["LRU", "LRU-K"]
    assert reader.entities_in("LRUs and ACE and adaptivecaches", t) == []
    assert reader.entities_in("adaptivecache (ac) wins", t) == ["AC"]
    assert reader.entities_in("see section 9.1 and section 91", t) == []
    assert reader.entities_in("see section 9, then", t) == ["sec9"]


def test_quote_not_found_verbatim_is_not_used_and_counted(tmp_path):
    bad = [claim("adaptivecache reduces p99 latency compared with LRU"),            # case changed
           claim("AdaptiveCache reduces ... LRU"),                                  # elided
           claim("We replay the CDN edge trace on a 16-core server")]              # in another paragraph
    texts = {PAPER["text"][p["start"]:p["end"]]: p["id"] for p in PAPER["paragraphs"]}
    rc = reader.read(PAPER, WORLD, caller(tmp_path, lambda par, sec: bad if texts[par] == "concl-1" else []), [])
    assert formats.validate(rc, "readclaims") == []
    assert [(c["start"], c["end"], c["entities"], c["spans"], c["addition"]) for c in rc["claims"]] == \
           [(None, None, [], [], False)] * 3
    pr = reader.precision([rc], [PAPER])
    assert pr["unplaced_quotes"] == 3 and pr["additions"] == 0 and pr["claims"] == 3
    assert [u["quote"] for u in pr["unplaced"]] == [c["quote"] for c in bad]
    assert pr["reader_coverage"]["k"] == 0                     # unplaced claims cover nothing


# ------------------------------------------------------------------ precision and coverage
def test_precision_and_coverage_on_a_hand_checked_set(tmp_path):
    a = reader.read(PAPER, WORLD, caller(tmp_path / "a", demo_answers()), [])
    # paper B: the same text, a reader that reads only the abstract and the setup paragraph
    b_paper = copy.deepcopy(PAPER) | {"paper": "P9"}
    only = demo_answers()
    b = reader.read(b_paper, WORLD, caller(tmp_path / "b", lambda par, sec: only(par, sec)
                                           if sec in ("abstract", "experimental_setup") else []), [])
    assert [c["id"] for c in b["claims"]] == ["P9-abs-1-c1", "P9-setup-1-c1"]
    # a duplicate addition (same quote twice) counts once
    b["claims"].append(b["claims"][1] | {"id": "P9-setup-1-c2"})
    pr = reader.precision([a, b], [PAPER, b_paper])
    # by hand: A planted 4 (R1, R2, C1 in abs-1, C1 in concl-1), additions 2 (setup, concl c2), all 4 covered;
    #          B planted 4, additions 1 (setup, counted once), covered 1 (C1 in abs-1)
    assert pr["by_paper"]["P1"]["writer_precision"] == {"k": 4, "n": 6, "rate": 0.6667,
                                                        "ci95_exact": clopper_pearson(4, 6)}
    assert pr["by_paper"]["P1"]["reader_coverage"]["ci95_exact"] == [round(0.025 ** 0.25, 4), 1.0]
    assert pr["planted"] == 8 and pr["planted_by_kind"] == {"fact": 4, "claim": 4} and pr["additions"] == 3
    assert pr["writer_precision"] == {"k": 8, "n": 11, "rate": 0.7273, "ci95_exact": clopper_pearson(8, 11)}
    assert pr["reader_coverage"] == {"k": 5, "n": 8, "rate": 0.625, "ci95_exact": clopper_pearson(5, 8)}
    lo, hi = pr["writer_precision"]["ci95_exact"]
    assert 0.38 < lo < 0.40 and 0.93 < hi < 0.95                 # Clopper-Pearson 8/11: [0.390, 0.940]
    assert sorted((u["paper"], u["span"]) for u in pr["uncovered"]) == [("P9", "C1"), ("P9", "R1"), ("P9", "R2")]
    assert [x["id"] for x in pr["additions_list"]] == ["P1-setup-1-c1", "P1-concl-1-c2", "P9-setup-1-c1"]


def test_precision_rejects_unknown_paper_and_handles_empty():
    with pytest.raises(ValueError, match="no checked paper P1"):
        reader.precision([DEMO], [])
    pr = reader.precision([], [])
    assert pr["writer_precision"] == {"k": 0, "n": 0, "rate": None, "ci95_exact": None}


def test_table_rows_are_not_read_and_not_counted():
    paper = copy.deepcopy(PAPER)
    paper["spans"].append({"kind": "fact", "id": "R9", "part": None, "form": "table", "table": "T1",
                           "section": "results", "paragraph": "res-1", "start": 0, "end": 5, "level": "explicit",
                           "questions": ["q1"]})
    assert len(reader.prose_spans(paper)) == 4
    assert reader.precision([DEMO], [paper])["planted"] == 4


# ------------------------------------------------------------------ notes, failures, files
def test_notes_are_copied(tmp_path):
    c = caller(tmp_path, demo_answers(), notes_same_model=True)
    rc = reader.read(PAPER, WORLD, c, None)
    assert rc["notes"] == [config.SAME_MODEL_NOTE] == ["verifier is the same model as writer"]
    assert reader.read(PAPER, WORLD, c, ["given note"])["notes"] == ["given note"]
    assert reader.precision([rc], [PAPER])["notes"] == [config.SAME_MODEL_NOTE]
    assert all(x["notes"] == [config.SAME_MODEL_NOTE] for x in llm.calls(tmp_path / "run"))


def test_rejected_answer_leaves_the_paragraph_unread(tmp_path):
    good = demo_answers()
    rc = reader.read(PAPER, WORLD, caller(tmp_path, lambda par, sec: "no json" if sec == "results"
                                          else good(par, sec)), [])
    assert formats.validate(rc, "readclaims") == []
    assert rc["notes"] == ["unread paragraph: res-1 (the reader's answer was rejected)"]
    assert not [c for c in rc["claims"] if c["paragraph"] == "res-1"]
    pr = reader.precision([rc], [PAPER])
    assert pr["unread_paragraphs"] == [{"paper": "P1", "note": rc["notes"][0]}] and pr["notes"] == []
    assert pr["reader_coverage"]["k"] == 2                         # R1 and R2 were in the unread paragraph


def test_failed_paper_is_not_read(tmp_path):
    failed = copy.deepcopy(PAPER) | {"status": "failed", "text": "", "paragraphs": [], "spans": [], "numbers": []}
    rc = reader.read(failed, WORLD, caller(tmp_path, demo_answers()), ["n"])
    assert rc["claims"] == [] and rc["notes"] == ["n", "paper not read: it failed the check step"]


def test_read_files_writes_valid_readclaims(tmp_path):
    pp = tmp_path / "paper-P1.json"
    pp.write_text(json.dumps(PAPER), encoding="utf-8")
    out = reader.read_files([pp], HERE / "world-caching-demo.json", caller(tmp_path, demo_answers()),
                            tmp_path / "out", [])
    assert [p.name for p in out] == ["readclaims-P1.json"]
    rc = json.loads(out[0].read_text(encoding="utf-8"))
    assert formats.validate(rc, "readclaims") == [] and rc["claims"] == DEMO["claims"]


# ------------------------------------------------------------------ pipeline papers
def pipeline_papers():
    """write (FakeWriter) -> check step fill on the example world's plans."""
    plans = json.loads((HERE / "d-plans-caching-demo.json").read_text(encoding="utf-8"))
    drafts = write.draft_all(plans, WORLD, write.FakeWriter())
    return [checkstep.fill(d, p, WORLD) for d, p in zip(drafts, plans)]


def test_pipeline_papers_clean_then_with_a_planted_addition(tmp_path):
    papers = pipeline_papers()
    clean = [reader.read(p, WORLD, caller(tmp_path / p["paper"], span_texts_reader(p)), []) for p in papers]
    assert all(formats.validate(rc, "readclaims") == [] for rc in clean)
    pr = reader.precision(clean, papers)
    assert pr["additions"] == 0 and pr["unplaced_quotes"] == 0 and pr["planted"] > 10
    assert pr["writer_precision"]["rate"] == 1.0 and pr["reader_coverage"]["rate"] == 1.0
    spans = {s for rc in clean for c in rc["claims"] for s in c["spans"]}
    assert "R4#1" in spans and "R4#2" in spans                      # parts of a distributed fact, as R4#2

    # plant one sentence about world entities outside every span of P2's last results paragraph
    p2 = next(p for p in papers if p["paper"] == "P2")
    res = [p for p in p2["paragraphs"] if p["section"] == "results"][-1]
    s = " ClockPro beats LRU on the read-heavy trace."
    bad = insert(p2, res["end"], s)
    assert formats.validate(bad, "paper") == []
    extra = {res["id"]: ["ClockPro beats LRU on the read-heavy trace"]}
    rc = reader.read(bad, WORLD, caller(tmp_path / "bad", span_texts_reader(bad, extra)), [])
    adds = [c for c in rc["claims"] if c["addition"]]
    assert [c["quote"] for c in adds] == ["ClockPro beats LRU on the read-heavy trace"]
    assert adds[0]["entities"] == ["LRU", "new:approach:q2-1", "read-heavy trace"]
    n = reader.precision([rc], [bad])
    assert n["additions"] == 1 and n["writer_precision"]["n"] == n["planted"] + 1


# ------------------------------------------------------------------ realism's section reader
def test_section_reader_counts_kinds_and_drops_unplaced(tmp_path):
    md = "# T\n\n## Results\n\nAlpha is fast. Beta is slow.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nGamma wins.\n"
    secs = reader.sections(md)
    assert len(secs) == 1 and reader.section_paragraphs(secs[0].text(md)) == [
        "Alpha is fast. Beta is slow.", "Gamma wins."]

    def answers(par, sec):
        assert sec == "T / Results"
        if par.startswith("Alpha"):
            return [claim("Alpha is fast", "result"), claim("Beta is very slow", "result")]
        return [claim("Gamma wins", "conclusion")]
    res = reader.Reader(caller(tmp_path, answers)).read("X-1", secs[0], md)
    assert res["read"] and res["dropped"] == 1 and [c["tool"] for c in res["calls"]] == ["result", "conclusion"]


def test_writer_of_and_sample_papers():
    assert reader.writer_of({"writer": {"model": "qwen", "prompt": "p"}}) == "qwen"
    assert reader.writer_of({"writer": "haiku"}) == "haiku" and reader.writer_of({}) == "unknown"
    ps = [{"id": str(i), "writer": "a" if i % 3 else "b"} for i in range(30)]
    s = reader.sample_papers(ps, 9, 1)
    assert len(s) == 9 and sum(p["writer"] == "b" for p in s) == 3 and s == reader.sample_papers(ps, 9, 1)


def test_export_additions_for_hand_labels(tmp_path):
    import csv
    import json as _j
    from pathlib import Path as _P
    data = _P(__file__).parent / "data"
    rc = _j.loads((data / "readclaims-caching-demo-P1.json").read_text(encoding="utf-8"))
    paper = _j.loads((data / "paper-caching-demo-P1.json").read_text(encoding="utf-8"))
    world = _j.loads((data / "world-caching-demo.json").read_text(encoding="utf-8"))
    info = reader.export_additions([rc], [paper], world, tmp_path / "add.csv")
    rows = list(csv.DictReader((tmp_path / "add.csv").open(encoding="utf-8")))
    assert info["rows"] == 2 and [r["id"] for r in rows] == ["P1-setup-1-c1", "P1-concl-1-c2"]
    assert rows[0]["sentence"].startswith("We replay the CDN edge trace") and rows[0]["label"] == ""
    assert "CDN edge trace" in rows[0]["names"]
