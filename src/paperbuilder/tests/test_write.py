"""The write step (write.py): drafts from plans with the fake writer, the code-made parts, and the prompt."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from paperbuilder import formats
from paperbuilder import write as W

DATA = Path(__file__).resolve().parent / "data"
PLANS = json.loads((DATA / "d-plans-caching-demo.json").read_text(encoding="utf-8"))
WORLD = json.loads((DATA / "world-caching-demo.json").read_text(encoding="utf-8"))

OPEN = re.compile(r"⟦([A-Z][A-Za-z0-9-]*(?:#[12])?)⟧")
TOKEN = re.compile(r"⟦(/?)([A-Z][A-Za-z0-9-]*(?:#[12])?)⟧")
PH = re.compile(r"\{N-[0-9]+\}")
CITE = re.compile(r"\{CITE:(P[0-9]+)\}")
TAB = re.compile(r"\{TAB:(T[0-9]+)\}")


def spans(text: str) -> list[tuple[str, int, int]]:
    """(marker, start, end) of every span; asserts markers are balanced and never nest or overlap."""
    out, open_ = [], None
    for m in TOKEN.finditer(text):
        close, mid = m.group(1) == "/", m.group(2)
        if not close:
            assert open_ is None, f"{mid} opens inside {open_[0] if open_ else ''}: {text}"
            open_ = (mid, m.end())
        else:
            assert open_ and open_[0] == mid, f"unbalanced ⟦/{mid}⟧ in {text}"
            out.append((mid, open_[1], m.start()))
            open_ = None
    assert open_ is None, f"⟦{open_}⟧ is never closed"
    return out


def check_text(text: str, numbers: dict, owner_of: dict[str, str], want: list[str], allowed_cites: set[str],
               names: list[str]) -> None:
    """The draft.md marker rules for one text: wanted markers exactly once and no others, every placeholder inside a
    span of its own fact or claim, only allowed citations, no typed digits in spans except inside entity names."""
    sp = spans(text)
    assert sorted(m for m, _, _ in sp) == sorted(want), (want, text)
    for m in PH.finditer(text):
        key = m.group(0)[1:-1]
        assert key in numbers, key
        inside = [mid for mid, a, b in sp if a <= m.start() and m.end() <= b]
        assert len(inside) == 1, f"{key} outside any span: {text}"
        assert owner_of.get(inside[0], inside[0].split("#")[0]) == numbers[key]["fact"], (key, inside, text)
    assert set(CITE.findall(text)) <= allowed_cites, text
    for mid, a, b in sp:
        body = PH.sub("", CITE.sub("", TAB.sub("", text[a:b])))
        for n in sorted(names, key=len, reverse=True):
            body = body.replace(n, "")
        assert not re.search(r"\d", body), f"typed digit in {mid}: {text[a:b]}"


def entity_names(world: dict) -> list[str]:
    return [n for e in world["entities"].values() for n in [e["name"], *e.get("aliases", [])]]


def check_draft(d: dict, plan: dict, world: dict) -> None:
    assert formats.validate(d, "draft") == []
    paper = world["papers"][plan["paper"]]
    allowed = set(paper["cites"])
    names = entity_names(world)
    claims = {}
    for c in plan["author_claims"]:
        for pid in c["paragraphs"]:
            claims.setdefault(pid, []).append(c["id"])
    paras = [(s["name"], p) for s in plan["sections"] for p in s["paragraphs"]]
    assert [(x["section"], x["id"]) for x in d["paragraphs"]] == [(s, p["id"]) for s, p in paras]
    facts = {f["id"]: f for f in world["facts"]}
    table_rows: dict[str, list[tuple[str, str]]] = {}
    for (_, p), x in zip(paras, d["paragraphs"]):
        want = [f"{pl['fact']}#{pl['part']}" if pl.get("part") else pl["fact"]
                for pl in p["placements"] if pl["form"] == "sentence"]
        check_text(x["text"], d["numbers"], {}, want + claims.get(p["id"], []), allowed, names)
        for pl in p["placements"]:
            if pl["form"] == "table":
                table_rows.setdefault(pl["table"], []).append((p["id"], pl["fact"]))
        for pl in p["placements"]:
            f = facts[pl["fact"]]
            if f["kind"] == "citation" and pl["form"] == "sentence":
                mid = f"{pl['fact']}#{pl['part']}" if pl.get("part") else pl["fact"]
                body = [x["text"][a:b] for m, a, b in spans(x["text"]) if m == mid][0]
                assert "{CITE:" + f["cites"] + "}" in body
        mine = {pl["table"] for pl in p["placements"] if pl["form"] == "table"}
        assert all(x["text"].count("{TAB:" + t + "}") == 1 for t in mine), x["text"]
        assert set(TAB.findall(x["text"])) == mine, x["text"]
    # tables match the table placements
    assert sorted(t["id"] for t in d["tables"]) == sorted(table_rows)
    for t in d["tables"]:
        rows = table_rows[t["id"]]
        assert {pid for pid, _ in rows} == {t["paragraph"]}
        assert [r["fact"] for r in t["rows"]] == [f for _, f in rows]
        spans(t["caption"])
        assert not PH.search(t["caption"])
        for r in t["rows"]:
            assert len(r["cells"]) == len(t["columns"])
            for c in r["cells"]:
                for m in PH.finditer(c):
                    assert d["numbers"][m.group(0)[1:-1]]["fact"] == r["fact"]
    # every number is used somewhere
    used = set(PH.findall(" ".join(x["text"] for x in d["paragraphs"]) +
                          " ".join(c for t in d["tables"] for r in t["rows"] for c in r["cells"])))
    assert used == {"{" + k + "}" for k in d["numbers"]}
    assert d["plan_sha256"] == W.plan_sha256(plan)


@pytest.mark.parametrize("plan", PLANS, ids=[p["paper"] for p in PLANS])
def test_fake_drafts_of_all_fixture_plans_follow_the_rules(plan):
    check_draft(W.draft(plan, WORLD, W.FakeWriter()), plan, WORLD)


def test_p1_matches_the_hand_made_draft_numbers_and_hash():
    want = json.loads((DATA / "draft-caching-demo-P1.json").read_text(encoding="utf-8"))
    d = W.draft(PLANS[0], WORLD, W.FakeWriter())
    assert d["numbers"] == want["numbers"]
    assert d["plan_sha256"] == want["plan_sha256"]
    assert d["writer"] == {"model": "fake", "prompt": "paragraph_v1"}


def test_distributed_parts_sit_in_their_own_paragraphs_and_part_1_has_no_numbers():
    d = W.draft(PLANS[1], WORLD, W.FakeWriter())
    by = {p["id"]: p["text"] for p in d["paragraphs"]}
    assert "⟦R4#1⟧" in by["setup-1"] and "⟦R4#2⟧" in by["res-1"]
    part1 = [by["setup-1"][a:b] for m, a, b in spans(by["setup-1"]) if m == "R4#1"][0]
    part2 = [by["res-1"][a:b] for m, a, b in spans(by["res-1"]) if m == "R4#2"][0]
    assert not PH.search(part1) and "LRU" in part1
    assert PH.search(part2) and "LRU" not in part2 and "experimental setup" in part2


def test_table_is_made_by_code():
    d = W.draft(PLANS[4], WORLD, W.FakeWriter())
    (t,) = d["tables"]
    assert t["id"] == "T1" and t["paragraph"] == "res-1"
    assert t["columns"] == ["Approach", "Throughput (req/s)", "SD", "Runs"]
    assert [r["cells"][0] for r in t["rows"]] == ["AdaptiveCache", "LRU", "ClockPro"]
    n = d["numbers"][t["rows"][0]["cells"][1][1:-1]]
    assert n == {"fact": "R9", "field": "value", "value": 1683.0, "text": "1683"}
    assert "read-heavy trace" in t["caption"] and "64 GB testbed" in t["caption"]


@pytest.mark.parametrize("x, text", [(26.9, "26.9"), (1683.0, "1683"), (5, "5"), (0.532, "0.532"),
                                     (2000000, "2,000,000"), (0.1 + 0.2, "0.3"), (12.40, "12.4"), (-18, "-18")])
def test_number_text(x, text):
    assert W.number_text(x) == text


def test_number_text_year_has_no_separator():
    assert W.number_text(2019, year=True) == "2019"


def _extended():
    """P1 with a comparison, a world author claim, a large setup count, a citation and a claim with numbers."""
    world = copy.deepcopy(WORLD)
    world["papers"]["P2"]["cites"] = ["P1"]
    world["entities"]["new:workload:q1"]["fields"]["requests"] = 2000000
    world["facts"] += [
        {"id": "F10", "kind": "comparison", "role": "background", "questions": [], "results": ["R1", "R2"],
         "change": {"value": -49.9, "unit": "%"}},
        {"id": "F11", "kind": "author_claim", "role": "background", "questions": [], "paper": "P1",
         "statement": {"op": "compare", "about": {"approach": "AdaptiveCache", "measure": "p99 latency"},
                       "against": {"approach": "LRU"}, "direction": "improves"}, "overclaims": False},
        {"id": "F12", "kind": "setup", "role": "background", "questions": [], "entity": "new:workload:q1",
         "field": "requests", "value": 2000000},
        {"id": "F13", "kind": "citation", "role": "background", "questions": [], "paper": "P2", "cites": "P1",
         "result": "R1", "stance": "agrees"},
    ]
    plan = copy.deepcopy(PLANS[1])
    plan["sections"][3]["paragraphs"][0]["placements"].append(
        {"fact": "F12", "form": "sentence", "level": "complex", "questions": []})
    plan["sections"][4]["paragraphs"][0]["placements"] += [
        {"fact": "F10", "form": "sentence", "level": "explicit", "questions": []},
        {"fact": "F11", "form": "sentence", "level": "paraphrased", "questions": []}]
    plan["sections"][2]["paragraphs"][0]["placements"].append(
        {"fact": "F13", "form": "sentence", "level": "explicit", "questions": []})
    plan["author_claims"][0]["statement"].update(
        {"studies": {"improves": 3, "no_effect": 1, "worsens": 0}, "pooled_change": {"value": -18, "unit": "%"}})
    plan["author_claims"][0]["paragraphs"] = ["abs-1", "concl-1"]
    return plan, world


def test_all_fact_kinds_and_claim_numbers():
    plan, world = _extended()
    d = W.draft(plan, world, W.FakeWriter())
    check_draft(d, plan, world)
    nums = d["numbers"]
    by_field = {(v["fact"], v["field"]): v for v in nums.values()}
    assert by_field[("F10", "change")]["text"] == "49.9"
    assert by_field[("F12", "value")]["text"] == "2,000,000"
    assert by_field[("C1", "pooled_change")]["value"] == 18
    assert by_field[("C1", "studies.improves")]["text"] == "3"
    texts = {p["id"]: p["text"] for p in d["paragraphs"]}
    assert "lower" in texts["res-1"] and "{CITE:P1}" in texts["rw-1"]
    # the claim's placeholders are the same in both paragraphs that state it
    claim_ph = [k for k, v in nums.items() if v["fact"] == "C1"]
    for pid in ("abs-1", "concl-1"):
        assert all("{" + k + "}" in texts[pid] for k in claim_ph)


def test_citation_to_a_paper_not_cited_is_an_error():
    plan, world = _extended()
    world["papers"]["P2"]["cites"] = ["P3"]
    world["facts"] = [f for f in world["facts"] if f["id"] != "F2"]
    plan["sections"][2]["paragraphs"][0]["placements"] = [
        x for x in plan["sections"][2]["paragraphs"][0]["placements"] if x["fact"] != "F2"]
    with pytest.raises(ValueError, match="does not cite"):
        W.draft(plan, world, W.FakeWriter())


def test_writer_output_breaking_the_schema_is_an_error():
    class Empty:
        model, prompt = "empty", W.PROMPT

        def write(self, request):
            return ""
    with pytest.raises(ValueError, match="draft P1"):
        W.draft(PLANS[0], WORLD, Empty())


def test_style_settings_reach_the_requests():
    reqs, _, _ = W.requests(PLANS[0], WORLD, {"sentence_words": [10, 20]})
    assert all(r.style == {"sentence_words": [10, 20], "cites_per_100_words": 1.0} for r in reqs)
    reqs, _, _ = W.requests(PLANS[0], WORLD)
    assert reqs[0].style == W.DEFAULT_STYLE
    with pytest.raises(ValueError, match="unknown write setting"):
        W.requests(PLANS[0], WORLD, {"words": 3})
    with pytest.raises(ValueError, match="sentence_words"):
        W.requests(PLANS[0], WORLD, {"sentence_words": [30, 10]})


def test_request_round_trips_through_json():
    plan, world = _extended()
    for r in W.requests(plan, world)[0]:
        assert W.ParagraphRequest.from_json(json.loads(json.dumps(r.to_json()))) == r


def _leaves(x):
    if isinstance(x, dict):
        for v in x.values():
            yield from _leaves(v)
    elif isinstance(x, list):
        for v in x:
            yield from _leaves(v)
    else:
        yield x


def test_render_prompt_holds_every_field_and_three_examples():
    plan, world = _extended()
    for r in W.requests(plan, world)[0]:
        prompt = W.render_prompt(r)
        assert "{{" not in prompt
        for rule in r.rules:
            assert rule in prompt
        req = r.to_json()
        req.pop("rules")
        for key in req:
            assert f'"{key}"' in prompt
        for leaf in _leaves(req):
            assert json.dumps(leaf, ensure_ascii=False) in prompt, leaf
        for n in (1, 2, 3):
            assert f"## Example {n} " in prompt


def _examples():
    t = W.PROMPT_FILE.read_text(encoding="utf-8")
    ins = re.findall(r"Input:\n\n```json\n(.*?)\n```", t, re.S)
    outs = re.findall(r"Output:\n\n```text\n(.*?)\n```", t, re.S)
    assert len(ins) == len(outs) == 3
    return [(json.loads(i), o) for i, o in zip(ins, outs)]


@pytest.mark.parametrize("n", [0, 1, 2])
def test_prompt_examples_match_the_request_and_follow_the_rules(n):
    inp, out = _examples()[n]
    req = W.ParagraphRequest.from_json({**inp, "rules": list(W.RULES)})
    assert set(inp) == set(req.to_json()) - {"rules"}
    numbers = {p[1:-1]: {"fact": f.fact} for f in req.facts for p in f.numbers}
    numbers.update({p[1:-1]: {"fact": c.id} for c in req.claims for p in c.numbers})
    allowed = {c.paper for c in req.citations}
    names = ["TPC-H", "8-core VM", "YCSB-E"]
    check_text(out, numbers, {}, [f.marker for f in req.facts] + [c.id for c in req.claims], allowed, names)
    for f in req.facts:
        assert all(out.count(p) == 1 for p in f.numbers)
        body = [out[a:b] for m, a, b in spans(out) if m == f.marker][0]
        assert all(c in body for c in f.citations)
        if f.part == 2:
            assert f.subject not in body
    for t in req.tables:
        assert out.count(t.ref) == 1


def test_fake_writer_is_valid_for_the_prompt_examples():
    for inp, _ in _examples():
        req = W.ParagraphRequest.from_json({**inp, "rules": list(W.RULES)})
        text = W.FakeWriter().write(req)
        numbers = {p[1:-1]: {"fact": f.fact} for f in req.facts for p in f.numbers}
        check_text(text, numbers, {}, [f.marker for f in req.facts], {c.paper for c in req.citations},
                   ["TPC-H", "8-core VM", "YCSB-E"])


def test_deterministic_and_draft_files(tmp_path):
    a = W.draft_all(PLANS, WORLD, W.FakeWriter())
    b = W.draft_all(copy.deepcopy(PLANS), copy.deepcopy(WORLD), W.FakeWriter())
    assert a == b
    paths = W.draft_files(DATA / "d-plans-caching-demo.json", DATA / "world-caching-demo.json", tmp_path / "one")
    again = W.draft_files(DATA / "d-plans-caching-demo.json", DATA / "world-caching-demo.json", tmp_path / "two")
    assert [p.name for p in paths] == [f"draft-caching-demo-P{i}.json" for i in range(1, 11)]
    assert [p.read_bytes() for p in paths] == [p.read_bytes() for p in again]
    assert json.loads(paths[0].read_text(encoding="utf-8")) == a[0]


def test_request_json_is_valid_json_of_the_request_without_rules():
    plan, world = _extended()
    for r in W.requests(plan, world)[0]:
        d = r.to_json()
        d.pop("rules")
        assert json.loads(W.request_json(r)) == d
