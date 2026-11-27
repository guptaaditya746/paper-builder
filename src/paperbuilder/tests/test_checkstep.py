"""Check step: good drafts fill into valid papers with exact positions; hand-made bad drafts are caught with clear
messages (the Phase 4 acceptance test); one repair call per failed paragraph (docs/paper.md)."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from paperbuilder import checkstep, formats

DATA = Path(__file__).parent / "data"
WORLD = json.loads((DATA / "world-caching-demo.json").read_text(encoding="utf-8"))
PLANS = {p["paper"]: p for p in json.loads((DATA / "d-plans-caching-demo.json").read_text(encoding="utf-8"))}
DRAFTS = {"P1": json.loads((DATA / "draft-caching-demo-P1.json").read_text(encoding="utf-8")),
          "P2": json.loads((DATA / "k-draft-caching-demo-P2.json").read_text(encoding="utf-8")),
          "P5": json.loads((DATA / "k-draft-caching-demo-P5.json").read_text(encoding="utf-8"))}


def draft(pid="P1"):
    return copy.deepcopy(DRAFTS[pid])


def para(d, gid):
    return next(p for p in d["paragraphs"] if p["id"] == gid)


def edit(d, gid, old, new):
    p = para(d, gid)
    assert old in p["text"], (old, p["text"])
    p["text"] = p["text"].replace(old, new, 1)
    return d


def probs(d):
    return checkstep.problems(d, PLANS[d["paper"]], WORLD)


def caught(d, check, paragraph, *words):
    ps = [p for p in probs(d) if p.level == "error"]
    hit = [p for p in ps if p.check == check and p.paragraph == paragraph and all(w in str(p) for w in words)]
    assert hit, [str(p) for p in ps]
    return hit[0]


# ------------------------------------------------------------------ good drafts

@pytest.mark.parametrize("pid", ["P1", "P2", "P5"])
def test_good_drafts_have_no_problems(pid):
    assert probs(draft(pid)) == []


@pytest.mark.parametrize("pid", ["P1", "P2", "P5"])
def test_filled_paper_is_valid_and_has_no_markers(pid):
    p = checkstep.run(draft(pid), PLANS[pid], WORLD)
    assert formats.validate(p, "paper") == []
    assert p["status"] == "ok" and p["problems"] == [] and p["repairs"] == []
    assert not re.search(r"⟦|⟧|\{N-|\{CITE|\{TAB", p["text"])


def regions(text):
    """(id, part, marked inner text) of every span, read with a plain regex (independent of checkstep's parser)."""
    return [(m.group(1), int(m.group(2)) if m.group(2) else None, m.group(3))
            for m in re.finditer(r"⟦([A-Z][A-Za-z0-9-]*)(?:#([12]))?⟧(.*?)⟦/\1(?:#\2)?⟧", text)]


@pytest.mark.parametrize("pid", ["P1", "P2", "P5"])
def test_every_span_is_the_filled_text_of_its_marked_region(pid):
    d = draft(pid)
    p = checkstep.run(d, PLANS[pid], WORLD)
    cite_no = {r["paper"]: r["number"] for r in p["references"]}
    table_no = {t["id"]: i + 1 for i, t in enumerate(d["tables"])}
    want = []
    for g in d["paragraphs"]:
        for fid, part, inner in regions(g["text"]):
            want.append((fid, part, g["id"], checkstep.render_inline(inner, d["numbers"], cite_no, table_no)))
    got = [(s["id"], s["part"], s["paragraph"], p["text"][s["start"]:s["end"]])
           for s in p["spans"] if s["form"] == "sentence"]
    assert got == want
    for s in p["spans"]:
        assert p["text"][s["start"]:s["end"]].strip()
    for n in p["numbers"]:
        assert p["text"][n["start"]:n["end"]] == d["numbers"][n["placeholder"]]["text"]
    for g in p["paragraphs"]:
        marked = para(d, g["id"])["text"]
        assert p["text"][g["start"]:g["end"]] == checkstep.render_inline(marked, d["numbers"], cite_no, table_no)


def test_p1_spans_exact():
    p = checkstep.run(draft(), PLANS["P1"], WORLD)
    t = {(s["id"], s["paragraph"]): p["text"][s["start"]:s["end"]] for s in p["spans"]}
    assert t[("R1", "res-1")] == "AdaptiveCache reached a p99 latency of 26.9 ms (± 2.2 ms over 5 runs)"
    assert t[("R2", "res-1")] == "the recency-based LRU policy needed 53.7 ms (± 3.2 ms) for the same requests"
    assert t[("C1", "abs-1")] == "we find that AdaptiveCache lowers p99 latency compared with LRU"
    assert t[("C1", "concl-1")] == "AdaptiveCache reduces p99 latency compared with LRU"
    r1 = next(s for s in p["spans"] if s["id"] == "R1")
    assert (r1["kind"], r1["level"], r1["questions"], r1["section"]) == ("fact", "explicit", ["q1"], "results")
    assert p["text"].startswith("# Paper 1 on caching\n\n## Abstract\n\n")
    assert "## References" not in p["text"]          # P1 cites nothing


def test_p2_citations_numbered_in_reading_order_with_reference_list():
    p = checkstep.run(draft("P2"), PLANS["P2"], WORLD)
    assert p["references"] == [{"number": 1, "paper": "P3"}, {"number": 2, "paper": "P1"}]
    assert "[1] A. Author3. Paper 3 on caching. FAST, 2018.\n" in p["text"]
    f2 = next(s for s in p["spans"] if s["id"] == "F2")
    assert p["text"][f2["start"]:f2["end"]] == "AdaptiveCache was first described by its authors [2]"
    parts = [(s["part"], s["section"]) for s in p["spans"] if s["id"] == "R4"]
    assert parts == [(1, "experimental_setup"), (2, "results")]


def test_p5_table_rows_and_references():
    p = checkstep.run(draft("P5"), PLANS["P5"], WORLD)
    rows = [s for s in p["spans"] if s["form"] == "table"]
    assert [(s["id"], s["table"], s["paragraph"]) for s in rows] == [("R9", "T1", "res-1"), ("R10", "T1", "res-1"),
                                                                     ("R11", "T1", "res-1")]
    assert p["text"][rows[0]["start"]:rows[0]["end"]] == "| AdaptiveCache | 1,683 | 108 |"
    assert p["text"][rows[2]["start"]:rows[2]["end"]] == "| ClockPro \\| CP | 1,281 | 49 |"
    assert "Table 1 lists the throughput" in p["text"] and "**Table 1.** Throughput" in p["text"]
    assert "| Policy | Throughput (req/s) | Std. dev. |\n|---|---|---|\n" in p["text"]
    assert any(n["placeholder"] == "N-1" and n["table"] == "T1" for n in p["numbers"])


def test_fill_refuses_a_draft_with_errors():
    with pytest.raises(ValueError, match="never closed"):
        checkstep.fill(edit(draft(), "res-1", "⟦/R1⟧", ""), PLANS["P1"], WORLD)


# ------------------------------------------------------------------ hand-made bad drafts (Phase 4 acceptance)

def test_missing_marker():
    d = edit(draft(), "res-1", "⟦R2⟧", "")
    d = edit(d, "res-1", "⟦/R2⟧", "")
    p = caught(d, "missing-span", "res-1", "fact R2", "paraphrased", "no ⟦R2⟧")
    assert p.where == "P1 › res-1"
    caught(d, "number-outside", "res-1", "{N-4}", "outside any span")


def test_missing_claim_span():
    d = edit(draft(), "concl-1", "⟦C1⟧", "")
    d = edit(d, "concl-1", "⟦/C1⟧", "")
    caught(d, "missing-span", "concl-1", "claim C1", "no ⟦C1⟧")


def test_unknown_id():
    d = edit(draft(), "intro-1", "Caches in front", "⟦R99⟧Caches in front")
    d = edit(d, "intro-1", "rare.", "rare.⟦/R99⟧")
    caught(d, "unknown-id", "intro-1", '"R99" is not a fact of the world')


def test_fact_of_another_paper():
    d = edit(draft(), "intro-1", "Caches in front", "⟦R3⟧Caches in front")
    d = edit(d, "intro-1", "rare.", "rare.⟦/R3⟧")
    caught(d, "unplanned-span", "intro-1", "R3 is not planned in this paper")


def test_fact_in_the_wrong_paragraph():
    d = edit(draft(), "res-1", "⟦R2⟧", "")
    d = edit(d, "res-1", "⟦/R2⟧", "")
    d = edit(d, "concl-1", "which makes", "⟦R2⟧LRU stays slower⟦/R2⟧, which makes")
    caught(d, "wrong-paragraph", "concl-1", "⟦R2⟧ belongs in paragraph res-1")


def test_repeated_span():
    d = edit(draft(), "res-1", "requests⟦/R2⟧.", "requests⟦/R2⟧. ⟦R1⟧AdaptiveCache was faster⟦/R1⟧.")
    caught(d, "repeated-span", "res-1", "⟦R1⟧ appears 2 times")


def test_number_outside_its_fact():
    d = edit(draft(), "res-1", "requests⟦/R2⟧", "requests⟦/R2⟧ after {N-3} runs")
    caught(d, "number-outside", "res-1", "{N-3}", "runs of R1", "outside any span")


def test_number_inside_another_fact():
    d = edit(draft(), "res-1", "(± {N-5} ms)", "(± {N-2} ms)")
    caught(d, "number-outside", "res-1", "{N-2}", "inside ⟦R2⟧", "only stand inside the ⟦R1⟧ span")
    caught(d, "unused-number", "res-1", "{N-5}", "never placed")


def test_undefined_number():
    d = edit(draft(), "res-1", "{N-5}", "{N-9}")
    caught(d, "unknown-number", "res-1", "{N-9} is not in the draft's numbers")


def test_invented_citation():
    d = edit(draft(), "intro-1", "rare.", "rare {CITE:P4}.")
    caught(d, "invented-citation", "intro-1", "{CITE:P4}", "does not cite P4", "no paper")


def test_citation_fact_must_cite_its_paper():
    d = edit(draft("P2"), "rw-1", " {CITE:P1}⟦/F2⟧", "⟦/F2⟧ {CITE:P1}")
    caught(d, "citation-fact", "rw-1", "citation fact F2 does not cite P1")


def test_unknown_table_reference():
    d = edit(draft(), "res-1", "requests⟦/R2⟧.", "requests⟦/R2⟧ ({TAB:T1}).")
    caught(d, "unknown-table", "res-1", "{TAB:T1}", "no table T1")


def test_typed_digit_in_a_fact_span():
    d = edit(draft(), "res-1", "over {N-3} runs", "over 5 runs")
    caught(d, "typed-number", "res-1", 'typed number "5"', "inside the span ⟦R1⟧", "placeholder")


def test_typed_digit_in_connecting_text_and_claims():
    d = edit(draft(), "intro-1", "the slowest one percent", "the slowest 1 percent")
    caught(d, "typed-number", "intro-1", 'typed number "1"', "connecting text")
    d = edit(draft(), "concl-1", "compared with LRU⟦/C1⟧", "by 50% compared with LRU⟦/C1⟧")
    caught(d, "typed-number", "concl-1", 'typed number "50"', "claim span ⟦C1⟧")


def test_entity_names_with_digits_are_not_typed_numbers():
    # "16-core server" (setup-1) is a world entity name; "p99" is not a standalone number
    assert "16-core server" in para(draft(), "setup-1")["text"]
    d = edit(draft(), "intro-1", "requests.", "requests on 16 cores.")       # an alias
    assert probs(d) == []


def test_unclosed_span():
    d = edit(draft(), "res-1", "⟦/R1⟧", "")
    caught(d, "span-structure", "res-1", "⟦R1⟧ is never closed")


def test_closing_without_opening():
    d = edit(draft(), "res-1", "⟦R1⟧", "")
    caught(d, "span-structure", "res-1", "⟦/R1⟧ closes a span that was never opened")
    caught(d, "missing-span", "res-1", "fact R1")


def test_nested_spans():
    d = edit(draft(), "res-1", "⟦/R1⟧, while ⟦R2⟧", ", while ⟦R2⟧")
    d = edit(d, "res-1", "requests⟦/R2⟧", "requests⟦/R2⟧⟦/R1⟧")
    caught(d, "span-structure", "res-1", "⟦R2⟧ opens inside ⟦R1⟧", "may not nest")


def test_overlapping_spans():
    d = edit(draft(), "res-1", "⟦/R1⟧, while ⟦R2⟧", ", while ⟦R2⟧")
    d = edit(d, "res-1", "for the same", "⟦/R1⟧for the same")
    caught(d, "span-structure", "res-1", "⟦/R1⟧ closes while ⟦R2⟧ is still open")


def test_empty_span():
    d = edit(draft(), "concl-1", "⟦C1⟧AdaptiveCache reduces p99 latency compared with LRU⟦/C1⟧",
             "AdaptiveCache reduces p99 latency compared with LRU⟦C1⟧ ⟦/C1⟧")
    caught(d, "empty-span", "concl-1", "⟦C1⟧ is empty")


def test_broken_marker():
    d = edit(draft(), "res-1", "{N-5}", "{N-five}")
    caught(d, "broken-marker", "res-1", '"{N-"')
    d = edit(draft(), "res-1", "⟦/R2⟧", "⟦/R2 ⟧")
    caught(d, "broken-marker", "res-1", '"⟦"')


def test_wrong_plan_hash():
    d = draft()
    d["plan_sha256"] = "0" * 64
    p = caught(d, "plan-hash", None, "plan_sha256 does not match")
    assert p.paragraph is None


def test_plan_changed_after_writing():
    plan = copy.deepcopy(PLANS["P1"])
    plan["author_claims"][0]["overclaims"] = True
    assert any(p.check == "plan-hash" for p in checkstep.problems(draft(), plan, WORLD))


def test_schema_error_stops_the_check():
    d = draft()
    d["paragraphs"][0]["attempt"] = 0
    ps = probs(d)
    assert [p.check for p in ps] == ["schema"] and "draft.schema.json" in ps[0].message


def test_paragraphs_must_follow_the_plan():
    d = draft()
    d["paragraphs"][1], d["paragraphs"][2] = d["paragraphs"][2], d["paragraphs"][1]
    caught(d, "paragraphs", None, "one paragraph per plan paragraph, in plan order")
    d = draft()
    del d["paragraphs"][1]
    caught(d, "paragraphs", None, "intro-1 (introduction)")


def test_distributed_part_in_the_wrong_paragraph():
    d = edit(draft("P2"), "setup-1", "⟦R4#1⟧", "")
    d = edit(d, "setup-1", "⟦/R4#1⟧", "")
    d = edit(d, "res-1", "⟦R4#2⟧the baseline", "⟦R4#1⟧the LRU baseline⟦/R4#1⟧ ⟦R4#2⟧the baseline")
    caught(d, "wrong-paragraph", "res-1", "⟦R4#1⟧ belongs in paragraph setup-1")
    caught(d, "missing-span", "setup-1", "fact R4 part 1", "no ⟦R4#1⟧")


def test_distributed_fact_without_part():
    d = edit(draft("P2"), "res-1", "⟦R4#2⟧", "⟦R4⟧")
    d = edit(d, "res-1", "⟦/R4#2⟧", "⟦/R4⟧")
    caught(d, "unplanned-span", "res-1", "R4 is distributed", "⟦R4#1⟧ and ⟦R4#2⟧")


def test_part_on_an_undistributed_fact():
    d = edit(draft(), "res-1", "⟦R1⟧", "⟦R1#1⟧")
    d = edit(d, "res-1", "⟦/R1⟧", "⟦/R1#1⟧")
    caught(d, "unplanned-span", "res-1", "R1 is not distributed")


def test_claim_in_an_unplanned_paragraph():
    d = edit(draft(), "intro-1", "Caches in front", "⟦C1⟧AdaptiveCache wins⟦/C1⟧. Caches in front")
    caught(d, "unplanned-span", "intro-1", "claim C1 is not planned in this paragraph", "abs-1, concl-1")


def test_table_row_written_as_span():
    d = edit(draft("P5"), "res-1", "{TAB:T1} lists", "⟦R9⟧AdaptiveCache leads⟦/R9⟧; {TAB:T1} lists")
    caught(d, "unplanned-span", "res-1", "R9 is a row of table T1")


def test_number_entries_agree_with_the_world():
    d = draft()
    d["numbers"]["N-1"]["value"] = 27.0
    d["numbers"]["N-1"]["text"] = "27.0"
    caught(d, "number-value", None, "N-1", "26.9")
    d = draft()
    d["numbers"]["N-1"]["text"] = "29.6"
    caught(d, "number-text", None, '"29.6"', "26.9")
    d = draft()
    d["numbers"]["N-3"]["field"] = "speed"
    caught(d, "number-field", None, 'no number field "speed"')
    d = draft()
    d["numbers"]["N-3"]["fact"] = "R3"
    caught(d, "number-fact", None, "R3", "does not place")


def test_tables_match_the_plan():
    d = draft("P5")
    d["tables"][0]["rows"].pop()
    caught(d, "table", None, "rows are [R9, R10] but the plan has [R9, R10, R11]")
    d = draft("P5")
    d["tables"][0]["paragraph"] = "res-2"
    caught(d, "table", None, "goes with paragraph res-1, not res-2")
    d = draft("P5")
    d["tables"] = []
    caught(d, "table", None, "the plan has table T1")
    caught(d, "unknown-table", "res-1", "{TAB:T1}")


def test_table_cells_use_their_rows_placeholders():
    d = draft("P5")
    d["tables"][0]["rows"][1]["cells"][1] = "{N-1}"
    caught(d, "number-outside", None, "{N-1} belongs to R9, not to this row's fact R10")
    caught(d, "table", None, "does not show the value of R10")
    d = draft("P5")
    d["tables"][0]["rows"][1]["cells"][2] = "52"
    caught(d, "typed-number", None, 'typed number "52"', "in a cell of table T1")


# ------------------------------------------------------------------ run with repair

def fixer(good):
    calls = []

    def repair(text, problems):
        calls.append((text, problems))
        return good[problems[0].paragraph]
    return repair, calls


def test_repair_fixes_the_failed_paragraph():
    d = edit(draft(), "res-1", "over {N-3} runs", "over 5 runs")
    d = edit(d, "concl-1", "⟦/C1⟧", "")
    good = {g["id"]: g["text"] for g in DRAFTS["P1"]["paragraphs"]}
    repair, calls = fixer(good)
    p = checkstep.run(d, PLANS["P1"], WORLD, repair)
    assert p["status"] == "ok" and formats.validate(p, "paper") == []
    assert sorted(p["repairs"]) == ["concl-1", "res-1"]
    assert len(calls) == 2
    for text, ps in calls:                             # each call sees only its own paragraph and problems
        gid = ps[0].paragraph
        assert text == para(d, gid)["text"] and all(q.paragraph == gid for q in ps)
    assert {g["id"]: g["attempt"] for g in p["paragraphs"]}["res-1"] == 2
    assert {g["id"]: g["attempt"] for g in p["paragraphs"]}["intro-1"] == 1
    assert d["paragraphs"][3]["attempt"] == 1          # the input draft is not changed


def test_repair_that_does_not_help_fails_the_paper():
    d = edit(draft(), "intro-1", "rare.", "rare {CITE:P4}.")
    calls = []

    def repair(text, problems):
        calls.append(text)
        return text
    p = checkstep.run(d, PLANS["P1"], WORLD, repair)
    assert len(calls) == 1 and p["status"] == "failed" and p["repairs"] == ["intro-1"]
    assert formats.validate(p, "paper") == []
    assert p["text"] == "" and p["spans"] == []
    assert p["problems"][0]["check"] == "invented-citation" and p["problems"][0]["paragraph"] == "intro-1"


def test_no_repair_for_problems_the_writer_cannot_fix():
    d = edit(draft(), "intro-1", "rare.", "rare {CITE:P4}.")
    d["plan_sha256"] = "0" * 64
    repair, calls = fixer({})
    p = checkstep.run(d, PLANS["P1"], WORLD, repair)
    assert p["status"] == "failed" and calls == [] and p["repairs"] == []
    assert {q["check"] for q in p["problems"]} == {"plan-hash", "invented-citation"}


def test_no_second_repair():
    d = edit(draft(), "intro-1", "rare.", "rare {CITE:P4}.")
    para(d, "intro-1")["attempt"] = 2
    repair, calls = fixer({})
    p = checkstep.run(d, PLANS["P1"], WORLD, repair)
    assert p["status"] == "failed" and calls == []


def test_without_repair_a_bad_draft_fails():
    p = checkstep.run(edit(draft(), "res-1", "⟦/R1⟧", ""), PLANS["P1"], WORLD)
    assert p["status"] == "failed" and formats.validate(p, "paper") == []
    assert any("⟦R1⟧ is never closed" in q["message"] for q in p["problems"])
