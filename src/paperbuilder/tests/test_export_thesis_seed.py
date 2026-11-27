"""Export to the thesis benchmark's data format (exporters/thesis_seed.py), checked against that format's contract.

The contract checks below are copied as test logic from the readers in thesis-research-agent (read-only there):
backend/evqa/seed/pfbench.py (facts.jsonl, entities.json, vocab.json, gold shape), backend/evqa/seed/pfview.py
(paperfactory.json), backend/evqa/corpus.py (dataset questions and papers), backend/webapp (seed.ttl marks a domain)
and services/thesis-scorer schema.py / text.py (gold file questions, rows, entities). One optional test runs evqa
itself on the export when that repo's venv is present (skipped otherwise).
"""
from __future__ import annotations

import json
import os
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest

from paperbuilder import cli, exporters
from paperbuilder.exporters import thesis_seed as ts

DATA = Path(__file__).parent / "data"
SCORER_TYPES = ("lookup", "effect", "best", "trend", "list", "conflict", "absent", "near_miss", "out_of_scope")
QUESTION_KEYS = ("qid", "question", "intent_card")          # evqa/corpus.py
CARD_KEYS = ("point", "answer")


# ---------------------------------------------------------------- runs to export
def fixture_run(tmp: Path) -> Path:
    """The caching-demo fixture world with its one checked paper (P1) and its verdicts."""
    run = tmp / "run"
    (run / "papers").mkdir(parents=True)
    (run / "verdicts").mkdir()
    (run / "world.json").write_text((DATA / "world-caching-demo.json").read_text(encoding="utf-8"), encoding="utf-8")
    (run / "papers" / "P1.json").write_text((DATA / "paper-caching-demo-P1.json").read_text(encoding="utf-8"),
                                            encoding="utf-8")
    (run / "verdicts" / "P1.json").write_text((DATA / "verdicts-caching-demo-P1.json").read_text(encoding="utf-8"),
                                              encoding="utf-8")
    return run


def _paper(pid: str, title: str, year: int, parts: list[tuple[str, str | None, str | None]]) -> dict:
    """A checked paper from (text, fact, field) parts: a part with a fact is a placed number."""
    text, numbers, spans = f"# {title}\n\n", [], []
    for i, (t, fact, fieldname) in enumerate(parts):
        if fact:
            numbers.append({"placeholder": f"N-{i}", "fact": fact, "field": fieldname, "section": "results",
                            "paragraph": "res-1", "start": len(text), "end": len(text) + len(t)})
            if fieldname == "value":
                spans.append({"kind": "fact", "id": fact, "part": None, "form": "sentence", "section": "results",
                              "paragraph": "res-1", "start": len(text), "end": len(text) + len(t), "level": "explicit",
                              "questions": []})
        text += t
    return {"format": "paperbuilder.paper/1", "paper": pid, "title": title, "authors": ["A. B"], "year": year,
            "venue": "X", "plan_sha256": "0", "writer": {"model": "fake", "prompt": "p"}, "status": "ok",
            "problems": [], "repairs": [], "text": text, "paragraphs": [], "spans": spans, "numbers": numbers,
            "references": []}


def tiny_run(tmp: Path) -> Path:
    """A hand-made build covering lookup, trend, list, count, conflict, absent and an op the format lacks."""
    ent = {"A": ("approach", []), "B": ("approach", ["Bee"]), "W": ("workload", []), "C": ("condition", []),
           "lat": ("measure", [])}
    world = {
        "format": "paperbuilder.world/1", "dataset": "tiny-demo", "seed": 1,
        "schema": {"kinds": {"approach": {}, "workload": {}, "condition": {}, "measure": {}},
                   "result_about": ["approach", "workload", "condition"], "measure_kind": "measure"},
        "entities": {k: {"id": k, "kind": kd, "name": {"A": "Alpha", "B": "Beta"}.get(k, k), "aliases": al,
                         "fields": {}, "new": False} for k, (kd, al) in ent.items()},
        "papers": {p: {"id": p, "title": f"Paper {p}", "authors": ["A. B"], "year": y, "venue": "X",
                       "studies": [s], "cites": [], "questions": []}
                   for p, y, s in (("P1", 2019, "S1"), ("P2", 2021, "S2"), ("P3", 2023, "S3"))},
        "studies": {s: {"id": s, "paper": p, "year": y, "runs": 5, "question": None}
                    for s, p, y in (("S1", "P1", 2019), ("S2", "P2", 2021), ("S3", "P3", 2023))},
        "facts": [], "questions": []}

    def res(rid, study, appr, value, decimals=1, wl="W"):
        world["facts"].append({"id": rid, "kind": "result", "role": "evidence", "questions": [], "study": study,
                               "about": {"approach": appr, "workload": wl, "condition": "C"}, "measure": "lat",
                               "value": value, "spread": 0.5, "unit": "ms", "without": None, "decimals": decimals})
    res("R1", "S1", "A", 10.0)
    res("R2", "S2", "A", 12.5)
    res("R3", "S3", "A", 15.0)
    res("R4", "S1", "B", 20.0)
    res("R5", "S2", "B", 30.0)
    world["questions"] = [
        {"id": "qL", "text": "What latency did the 2019 study report for Beta?",
         "about": {"study": {"year": 2019}, "approach": "B", "measure": "lat"},
         "answer": {"op": "lookup", "value": 20.0, "unit": "ms", "spread": 0.5}, "decimals": {"value": 1},
         "exact": {}, "papers": ["P1"], "facts": ["R4"]},
        {"id": "qT", "text": "How did Alpha's latency change?", "about": {"approach": "A", "measure": "lat"},
         "answer": {"op": "trend", "direction": "rising", "from": 2019, "to": 2023}, "decimals": {}, "exact": {},
         "papers": ["P1", "P2", "P3"], "facts": ["R1", "R2", "R3"]},
        {"id": "qList", "text": "Which approaches were run on W?", "about": {"workload": "W"},
         "answer": {"op": "list", "of": "approach", "items": ["Alpha", "Beta"]}, "decimals": {}, "exact": {},
         "papers": ["P1", "P2", "P3"], "facts": []},
        {"id": "qN", "text": "How many studies ran Alpha?", "about": {"approach": "A", "measure": "lat"},
         "answer": {"op": "count", "of": "study", "n": 3}, "decimals": {}, "exact": {"n": 3},
         "papers": ["P1", "P2", "P3"], "facts": []},
        {"id": "qC", "text": "Which latencies of Beta disagree?", "about": {"approach": "B", "measure": "lat"},
         "answer": {"op": "conflict", "values": [{"value": 20.0, "unit": "ms"}, {"value": 30.0, "unit": "ms"}]},
         "decimals": {}, "exact": {"pairs": [[20.0, 30.0]], "unit": "ms"}, "papers": ["P1", "P2"], "facts": []},
        {"id": "qA", "text": "What energy did Alpha use?", "about": {"approach": "A", "measure": "energy"},
         "answer": {"op": "absent"}, "decimals": {}, "exact": {"matches": 0}, "papers": [], "facts": []},
        {"id": "qX", "text": "A plugin op", "about": {"approach": "A"}, "answer": {"op": "median_of_medians"},
         "decimals": {}, "exact": {}, "papers": [], "facts": []},
    ]
    papers = [
        _paper("P1", "Paper P1", 2019, [("Alpha reached ", None, None), ("10.0", "R1", "value"),
                                        (" ms and Beta ", None, None), ("20.0", "R4", "value"),
                                        (" ms (sd ", None, None), ("0.5", "R4", "spread"), (").", None, None)]),
        _paper("P2", "Paper P2", 2021, [("Alpha: ", None, None), ("12.5", "R2", "value"), (" ms; Beta ", None, None),
                                        ("30.0", "R5", "value"), (" ms.", None, None)]),
        _paper("P3", "Paper P3", 2023, [("Alpha: ", None, None), ("15.0", "R3", "value"), (" ms.", None, None)]),
    ]
    run = tmp / "tiny"
    (run / "papers").mkdir(parents=True)
    (run / "world.json").write_text(json.dumps(world), encoding="utf-8")
    for p in papers:
        (run / "papers" / f"{p['paper']}.json").write_text(json.dumps(p), encoding="utf-8")
    return run


# ---------------------------------------------------------------- the contract
def _jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _decimal(v: str) -> bool:
    try:
        Decimal(v)
        return True
    except Exception:
        return False


def check_contract(data: Path, domain: str) -> dict:
    """Every rule the seed format's readers rely on; returns the loaded parts."""
    assert domain.isidentifier()
    seed, ds = data / "seed" / domain, data / "dataset" / domain
    assert (seed / "seed.ttl").is_file()                                   # webapp: a domain has seed.ttl
    man = json.loads((seed / "paperfactory.json").read_text(encoding="utf-8"))   # pfview.is_pf
    ents = json.loads((seed / "entities.json").read_text(encoding="utf-8"))
    vocab = json.loads((seed / "vocab.json").read_text(encoding="utf-8"))
    rows = _jsonl(seed / "facts.jsonl")
    for e in ents.values():                                                # scoring.pf_gold_file
        assert isinstance(e["kind"], str) and isinstance(e["label"], str) and isinstance(e.get("alt", []), list)
    papers = {p.parent.name: p.read_text(encoding="utf-8") for p in ds.glob("*/paper.md")}
    assert papers
    for p in man["papers"]:                                                # pfview.papers / paper / l0 / overview
        assert p["id"] in papers and isinstance(p["title"], str)
        for f in p["facts"]:
            assert {"id", "kind", "subject", "relation", "object", "spans"} <= set(f)
            for a, b in f["spans"]:
                assert 0 <= a < b <= len(papers[p["id"]])
    ids = set()
    for r in rows:                                                         # pfbench.Domain
        assert {"id", "paper", "what", "subject"} <= set(r) and r["id"] not in ids
        ids.add(r["id"])
        assert r["paper"] in papers and r["subject"] in ents
        if r.get("object") is not None:
            assert r["object"] in ents
        if r["what"] == "attr":
            assert _decimal(r["value"]) and isinstance(r["unit"], str)
            assert vocab["kinds"][ents[r["subject"]]["kind"]]["numbers"][r["attr"]]["label"]
        elif r["what"] == "effect":
            assert {"relation", "object", "stat"} <= set(r) and _decimal(r["value"])
        elif r["what"] == "relation":
            assert r["relation"] in vocab["relations"] and r["role"] in ("claim", "decoy", "background")
        if "span" in r:                                                    # the number stands where it says
            a, b = r["span"]
            assert papers[r["paper"]][a:b].replace(",", "").lstrip("-−") == r["value"].lstrip("-")
    assert "words" in vocab and "relations" in vocab
    qs = _jsonl(ds / "questions" / "test.jsonl")                           # corpus.questions
    golds = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted((seed / "gold").glob("*.json"))}
    assert [q["qid"] for q in qs] == sorted(golds)
    for q in qs:
        assert all(k in q for k in QUESTION_KEYS) and q["question"]
        assert all(all(k in c for k in CARD_KEYS) for c in q["intent_card"])
        g = golds[q["qid"]]
        assert q["type"] == g["type"] and q["answerable"] == g["answerable"] and q["question"] == g["wording"]["text"]
    for qid, g in golds.items():                                           # scorer GoldQuestion + text.targets
        assert g["qid"] == qid and g["domain"] == domain and g["split"] == "test" and g["type"] in SCORER_TYPES
        assert isinstance(g["slots"], dict) and isinstance(g["spec"], dict) and isinstance(g["answer"], dict)
        nr = g["type"] in ("absent", "near_miss", "out_of_scope")
        assert g["answerable"] is (not nr) and g["status"] == ("not_reported" if nr else "answered")
        if nr:
            assert g["answer"]["table"] == [] and g["row_ids"] == []
            continue
        table = g["answer"]["table"]
        for t in table:
            assert {"row", "paper", "papers", "cells", "value", "unit"} <= set(t)
            assert _decimal(t["value"]) and t["paper"] in t["papers"] and isinstance(t["cells"], dict)
        for e in g["answer"].get("entities") or []:                        # text.score_entities
            assert e["id"] in ents and {"id", "label", "papers", "row"} <= set(e)
        assert table or g["answer"].get("entities")
        assert g["row_ids"] == ([t["row"] for t in table] or [e["row"] for e in g["answer"]["entities"]])
    return {"manifest": man, "entities": ents, "rows": rows, "golds": golds, "questions": qs, "papers": papers}


# ---------------------------------------------------------------- tests
def test_exporter_is_registered_through_its_entry_point():
    assert isinstance(exporters.registry()["thesis-seed"], ts.ThesisSeed)


def test_fixture_run_exports_in_the_seed_format(tmp_path):
    got = ts.export(fixture_run(tmp_path), tmp_path / "data")
    assert got["domain"] == "pb_caching_demo" and got["papers"] == 1
    c = check_contract(tmp_path / "data", "pb_caching_demo")
    types = {g["paperbuilder"]["question"]: g["type"] for g in c["golds"].values()}
    assert types == {"q1": "effect", "q2": "best", "q3": "absent"}
    assert c["manifest"]["source"] == "paperbuilder" and c["manifest"]["papers"][0]["id"] == "P1"
    # every span of the checked paper is in the manifest, with the verifier's verdict where the verify step gave one
    p1 = json.loads((DATA / "paper-caching-demo-P1.json").read_text(encoding="utf-8"))
    facts = c["manifest"]["papers"][0]["facts"]
    assert len(facts) == len(p1["spans"])
    assert [f["verdict"] for f in facts] == [None, "verified", "unclear", "verified"]


def test_derived_number_keeps_exact_value_written_value_and_interval(tmp_path):
    run = fixture_run(tmp_path)
    w = json.loads((run / "world.json").read_text(encoding="utf-8"))
    w["questions"][0]["decimals"] = {"pooled_change.value": 0}
    w["questions"][0]["exact"] = {"studies": {"improves": 3, "no_effect": 1, "worsens": 0},
                                  "pooled_change": {"value": -18.436141, "unit": "%"}, "direction": "mixed"}
    (run / "world.json").write_text(json.dumps(w), encoding="utf-8")
    ts.export(run, tmp_path / "data")
    g = check_contract(tmp_path / "data", "pb_caching_demo")["golds"]["Q-pbcach-01"]
    pooled = g["answer"]["table"][0]
    assert pooled["value"] == "-18.436" and pooled["written"] == "-18" and pooled["interval"] == [-18.5, -17.5]
    counts = {t["cells"]["statistic"]: t["value"] for t in g["answer"]["table"][1:]}
    assert counts == {"studies that improve": "3", "studies with no effect": "1"}      # no row for a zero count
    assert g["answer"]["direction"] == "mixed" and g["paperbuilder"]["exact"]["pooled_change"]["value"] == -18.436141


def test_every_op_maps_to_a_seed_type_with_gold_from_the_papers(tmp_path):
    got = ts.export(tiny_run(tmp_path), tmp_path / "data")
    assert got["skipped"] == [{"question": "qX", "op": "median_of_medians",
                               "why": "no question type of the seed format fits this op"}]
    c = check_contract(tmp_path / "data", "pb_tiny_demo")
    by = {g["paperbuilder"]["question"]: g for g in c["golds"].values()}
    lk = by["qL"]["answer"]["table"]
    assert by["qL"]["type"] == "lookup"
    assert [(t["row"], t["value"], t["cells"]) for t in lk] == [("P1:R4:value", "20.0", {"statistic": "value"}),
                                                                 ("P1:R4:spread", "0.5", {"statistic": "spread"})]
    tr = by["qT"]
    assert tr["type"] == "trend" and [(t["cells"]["year"], t["value"]) for t in tr["answer"]["table"]] == [
        ("2019", "10.0"), ("2021", "12.5"), ("2023", "15.0")]
    assert tr["answer"]["direction"] == "rising"
    ls = by["qList"]
    assert ls["type"] == "list" and [(e["id"], e["papers"]) for e in ls["answer"]["entities"]] == [
        ("A", ["P1", "P2", "P3"]), ("B", ["P1", "P2"])]
    assert ls["answer"]["entities"][1]["alt"] == ["Bee"]
    n = by["qN"]
    assert n["type"] == "lookup" and n["answer"]["table"][0]["value"] == "3" and n["answer"]["op"] == "count"
    cf = by["qC"]
    assert cf["type"] == "conflict" and [(t["paper"], t["value"]) for t in cf["answer"]["table"]] == [
        ("P1", "20.0"), ("P2", "30.0")]
    ab = by["qA"]
    assert ab["type"] == "absent" and ab["answerable"] is False and "energy" in ab["answer"]["why"]
    assert "qX" not in by and len(c["questions"]) == 6


def test_a_number_in_two_papers_is_one_gold_row_with_both_papers(tmp_path):
    run = tiny_run(tmp_path)
    p3 = json.loads((run / "papers" / "P3.json").read_text(encoding="utf-8"))
    extra = _paper("P3", "Paper P3", 2023, [("Alpha: ", None, None), ("15.0", "R3", "value"), (" ms; earlier Beta ", None, None),
                                            ("20.0", "R4", "value"), (" ms.", None, None)])
    p3.update(text=extra["text"], numbers=extra["numbers"], spans=extra["spans"])
    (run / "papers" / "P3.json").write_text(json.dumps(p3), encoding="utf-8")
    ts.export(run, tmp_path / "data")
    by = {g["paperbuilder"]["question"]: g for g in check_contract(tmp_path / "data", "pb_tiny_demo")["golds"].values()}
    assert by["qL"]["answer"]["table"][0]["papers"] == ["P1", "P3"]


def test_failed_papers_are_left_out_and_reported(tmp_path):
    run = tiny_run(tmp_path)
    p2 = json.loads((run / "papers" / "P2.json").read_text(encoding="utf-8"))
    (run / "papers" / "P2.json").write_text(json.dumps(p2 | {"status": "failed", "text": ""}), encoding="utf-8")
    got = ts.export(run, tmp_path / "data")
    c = check_contract(tmp_path / "data", "pb_tiny_demo")
    assert got["failed_papers"] == ["P2"] and sorted(c["papers"]) == ["P1", "P3"]
    by = {g["paperbuilder"]["question"]: g for g in c["golds"].values()}
    r5 = [t for t in by["qC"]["answer"]["table"] if t["fact"] == "R5"][0]
    assert r5["placed"] is False and r5["value"] == "30.0"                      # from the world, marked unplaced


def test_written_number_text_keeps_the_papers_digits():
    assert ts.as_written("1,683", 1683.0, "req/s") == ("1683", "req/s")
    assert ts.as_written("18", -18.0, "%") == ("-18", "%")                       # the words carry the sign
    assert ts.as_written("90", 0.9, "") == ("90", "%")                           # a fraction printed as a percent
    assert ts.as_written("12.40", 12.4, "ms") == ("12.40", "ms")
    assert ts.domain_name("caching-demo") == "pb_caching_demo"


def test_refuses_to_overwrite_a_domain_it_did_not_write(tmp_path):
    (tmp_path / "data" / "seed" / "pb_tiny_demo").mkdir(parents=True)
    with pytest.raises(ValueError, match="not a paperbuilder export"):
        ts.export(tiny_run(tmp_path), tmp_path / "data")


def test_cli_export(tmp_path, capsys):
    run = tiny_run(tmp_path)
    assert cli.main(["export", str(run), "--to", "thesis-seed", "--out", str(tmp_path / "d"), "--domain", "x_y"]) == 0
    assert json.loads(capsys.readouterr().out)["domain"] == "x_y"
    check_contract(tmp_path / "d", "x_y")
    assert cli.main(["export", str(run), "--to", "nope", "--out", str(tmp_path / "d")]) == 2


# ---------------------------------------------------------------- optional: evqa itself (thesis repo venv)
THESIS = Path(os.environ.get("THESIS_REPO", Path(__file__).resolve().parents[4] / "thesis-research-agent"))
THESIS_PY = THESIS / ".venv" / "bin" / "python"
EVQA = """
import json, sys
from pathlib import Path
from evqa import shortcut
shortcut.use_data(Path(sys.argv[1]))
from evqa import cli, corpus, scoring
from evqa.seed import pfbench, pfview
d = sys.argv[2]
assert scoring.is_pf(d)
pfbench.Domain(d)
print(json.dumps({"papers": len(corpus.papers(d)), "questions": len(corpus.questions(d)),
                  "pfview": len(pfview.papers(d)), "gold": len(scoring.gold_file(d, "test")["questions"])}))
"""


@pytest.mark.skipif(not THESIS_PY.is_file(), reason="thesis-research-agent venv not found (set THESIS_REPO)")
def test_evqa_loads_the_export(tmp_path):
    ts.export(tiny_run(tmp_path), tmp_path / "data")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    p = subprocess.run([str(THESIS_PY), "-c", EVQA, str(tmp_path / "data"), "pb_tiny_demo"], cwd=tmp_path, env=env,
                       capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr[-2000:]
    assert json.loads(p.stdout.splitlines()[-1]) == {"papers": 3, "questions": 6, "pfview": 3, "gold": 6}
