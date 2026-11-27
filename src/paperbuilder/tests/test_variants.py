"""Variants with fake models: one q1 study flips from improves to no_effect; only what holds that number changes."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from paperbuilder import build, config, formats, variants, write
from paperbuilder.schema import read_yaml

ROOT = Path(__file__).resolve().parents[3]
DATA = read_yaml((ROOT / "examples" / "caching-demo.yaml").read_text(encoding="utf-8"))
YES = {"subject": "yes", "measure": "yes", "value": "yes"}


def fake(role, system, user):
    """Reader: no claims. Verifier: yes to all, with the whole span as evidence."""
    if role == "reader":
        return '{"claims": []}'
    item = json.loads(user.split("## Your input")[1].split("```json")[1].split("```")[0])
    return json.dumps(YES | {"evidence": item["span"]})


class CountingWriter(write.FakeWriter):
    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []

    def write(self, request):
        self.seen.append((request.paper, request.paragraph))
        return super().write(request)


def settings(tmp_path):
    return config.settings({"cache_dir": str(tmp_path / "cache"), "roles": {
        "writer": {"provider": "fake"}, "verifier": {"provider": "fake", "model": "v"},
        "reader": {"provider": "fake", "model": "r"}}}, tmp_path)


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("variant")
    s = settings(tmp)
    build.build(copy.deepcopy(DATA), s, tmp / "base", fake=fake)
    return tmp, s


def flip_target(world, plans):
    """A q1 study that improves, in a paper whose claim is truthful: its AdaptiveCache result set to LRU's value."""
    claims = {pl["paper"]: c for pl in plans for c in pl["author_claims"] if c["question"] == "q1"}
    facts = [f for f in world["facts"] if f["kind"] == "result" and f["role"] == "evidence" and "q1" in f["questions"]]
    for a in facts:
        paper = world["studies"][a["study"]]["paper"]
        c = claims.get(paper)
        if a["about"]["approach"] != "AdaptiveCache" or not c or c["overclaims"] or \
                c["statement"]["direction"] != "improves":
            continue
        b = next(f for f in facts if f["study"] == a["study"] and f["about"]["approach"] == "LRU")
        return a, b, paper
    raise AssertionError("no improving q1 study with a truthful claim")


def test_one_study_flips_and_only_its_paragraphs_change(base):
    tmp, s = base
    b = tmp / "base"
    world, plans = json.loads((b / "world.json").read_text()), json.loads((b / "plans.json").read_text())
    a, other, paper = flip_target(world, plans)
    w = CountingWriter()
    out = tmp / "v1"
    v = variants.variant(copy.deepcopy(DATA), s, b, out, f"{a['id']}={other['value']}", fake=fake, writer=w)
    assert formats.validate(v, "variant") == []
    assert formats.validate(json.loads((out / "variant.json").read_text()), "variant") == []

    # the gold change: one study moves from improves to no_effect; q2 and q3 stay
    q1 = next(q for q in v["questions"] if q["question"] == "q1")
    assert q1["changed"]
    assert q1["after"]["studies"]["improves"] == q1["before"]["studies"]["improves"] - 1
    assert q1["after"]["studies"]["no_effect"] == q1["before"]["studies"]["no_effect"] + 1
    assert q1["gold_after"]["studies"] == q1["after"]["studies"]
    assert isinstance(q1["gold_after"]["pooled_change"]["value"], int)          # the input's precision: 0 decimals
    assert not any(q["changed"] for q in v["questions"] if q["question"] != "q1")
    nw = json.loads((out / "world.json").read_text())
    assert formats.validate(nw, "world") == []
    assert formats.recompute_in_world(nw, "q1")["studies"] == q1["after"]["studies"]

    # the paper's claim follows its own numbers
    assert [(c["paper"], c["after"]["direction"]) for c in v["claims_changed"]] == [(paper, "no_effect")]

    # only paragraphs holding the number (refilled) or the claim (rewritten) differ; writer called for claims only
    plan = next(pl for pl in plans if pl["paper"] == paper)
    built_on = {a["id"]} | {f["id"] for f in nw["facts"]                  # comparisons restate its number
                            if f["kind"] == "comparison" and a["id"] in f["results"]}
    holding = {g["id"] for sec in plan["sections"] for g in sec["paragraphs"]
               for pl in g["placements"] if pl["fact"] in built_on and pl.get("part") != 1}
    claim_paras = {g for c in plan["author_claims"] if c["question"] == "q1" for g in c["paragraphs"]}
    changed = {(x["paper"], x["paragraph"]) for x in v["paragraphs"]["text_changed"]}
    assert changed and changed <= {(paper, g) for g in holding | claim_paras}
    assert {(paper, g) for g in holding} <= changed
    # rewritten: the claim's paragraphs, and a comparison's paragraph when its words change (e.g. lower -> higher)
    cmp_paras = {g["id"] for sec in plan["sections"] for g in sec["paragraphs"]
                 for pl in g["placements"] if pl["fact"] in built_on - {a["id"]}}
    rewritten = sorted((x["paper"], x["paragraph"]) for x in v["paragraphs"]["rewritten"])
    assert sorted(w.seen) == rewritten
    assert {(paper, g) for g in claim_paras} <= set(rewritten) <= {(paper, g) for g in claim_paras | cmp_paras}
    assert v["writer_calls"] == len(rewritten)

    # every other paper is byte-identical; the changed paper's untouched paragraphs too
    for pl in plans:
        pid = pl["paper"]
        if pid != paper:
            assert (out / "papers" / f"{pid}.md").read_bytes() == (b / "papers" / f"{pid}.md").read_bytes(), pid
    # checked again: the paper itself, and papers that cite the changed result (their text stays the same)
    citing = {f["paper"] for f in world["facts"] if f["kind"] == "citation" and f.get("result") == a["id"]}
    assert paper in v["papers"]["affected"] and set(v["papers"]["affected"]) <= {paper} | citing
    assert set(v["papers"]["copied"]) == {pl["paper"] for pl in plans} - set(v["papers"]["affected"])
    bp = variants.paragraph_texts(json.loads((b / "papers" / f"{paper}.json").read_text()))
    np_ = variants.paragraph_texts(json.loads((out / "papers" / f"{paper}.json").read_text()))
    assert bp.keys() == np_.keys()
    for g, t in bp.items():
        if (paper, g) not in changed:
            assert np_[g] == t, g

    # the new value is verified where it is stated, and the report says what the variant is
    assert v["verification"]["verified"] and v["verification"]["spans"]
    assert all(r["states_new_value"] for r in v["verification"]["spans"])
    page = (out / "report.html").read_text()
    assert "Variant of" in page and f"{a['id']}" in page
    assert json.loads((out / "report.json").read_text())["variant"]["answers_changed"] == ["q1"]


def test_unchanged_variant_costs_no_writer_calls(base):
    """A change no question or claim notices (a q1 value nudged within its study's outcome) rewrites nothing."""
    tmp, s = base
    b = tmp / "base"
    world = json.loads((b / "world.json").read_text())
    r = next(f for f in world["facts"] if f["kind"] == "result" and f["role"] == "distractor")
    w = CountingWriter()
    new = round(r["value"] * 1.01, r.get("decimals") or 0) + (10 ** -(r.get("decimals") or 0))
    v = variants.variant(copy.deepcopy(DATA), s, b, tmp / "v2", f"{r['id']}={new}", fake=fake, writer=w)
    assert w.seen == [] and v["writer_calls"] == 0 and v["paragraphs"]["rewritten"] == []
    assert v["claims_changed"] == []
    assert v["verification"]["verified"]


@pytest.mark.parametrize("change, words", [
    ("F3=2", "a variant changes one result value only"),
    ("R1=abc", "is not a number"),
    ("R1=-4", "must be above 0"),
    ("R999=4", "is not a fact of the base world"),
    ("R1", "is not <fact-id>=<new value>"),
])
def test_bad_changes_are_refused_plainly(base, change, words):
    tmp, s = base
    with pytest.raises(variants.Refused, match="Fix:") as e:
        variants.variant(copy.deepcopy(DATA), s, tmp / "base", tmp / "bad", change, fake=fake)
    assert words in str(e.value)


def test_a_change_that_makes_an_overclaim_true_is_refused(base):
    tmp, s = base
    b = tmp / "base"
    world, plans = json.loads((b / "world.json").read_text()), json.loads((b / "plans.json").read_text())
    over = next(pl["paper"] for pl in plans for c in pl["author_claims"] if c["question"] == "q1" and c["overclaims"])
    st = next(sid for sid, x in world["studies"].items() if x["paper"] == over and x["question"] == "q1")
    a = next(f for f in world["facts"] if f["kind"] == "result" and f["study"] == st
             and f["about"]["approach"] == "AdaptiveCache")
    lru = next(f for f in world["facts"] if f["kind"] == "result" and f["study"] == st and f["about"]["approach"] == "LRU")
    with pytest.raises(variants.Refused, match="no longer overclaim"):
        variants.variant(copy.deepcopy(DATA), s, b, tmp / "v3", f"{a['id']}={round(lru['value'] / 3, 1)}", fake=fake)


def test_cli_variant(base, monkeypatch, capsys):
    from paperbuilder import cli
    tmp, s = base
    monkeypatch.setattr(variants, "variant", lambda *a, **k: (_ for _ in ()).throw(variants.Refused("nope. Fix: x")))
    monkeypatch.setattr(cli, "_load", lambda path, cfg: (copy.deepcopy(DATA), s))
    code = cli.main(["variant", str(ROOT / "examples" / "caching-demo.yaml"), "--change", "R1=5",
                     "--base", str(tmp / "base")])
    assert code == 1 and "Refused: nope" in capsys.readouterr().out


def test_summary_and_overclaim_numbers_follow_the_new_answer(tmp_path):
    """q1 not on evidence level: one truthful paper sums up all studies and one overclaim gives numbers (true + gap).
    Both are recomputed from the new answer, and the plans still pass plancheck (variants.fix_claims runs it)."""
    data = copy.deepcopy(DATA)
    next(q for q in data["questions"] if q["id"] == "q1")["evidence_level"] = False
    s = settings(tmp_path)
    build.build(copy.deepcopy(data), s, tmp_path / "base", fake=fake)
    world = json.loads((tmp_path / "base" / "world.json").read_text())
    plans = json.loads((tmp_path / "base" / "plans.json").read_text())
    with_numbers = [c for pl in plans for c in pl["author_claims"] if "studies" in c["statement"]]
    assert len(with_numbers) == 2 and {c["overclaims"] for c in with_numbers} == {True, False}
    a, other, paper = flip_target(world, plans)
    v = variants.variant(copy.deepcopy(data), s, tmp_path / "base", tmp_path / "v", f"{a['id']}={other['value']}",
                         fake=fake)
    q1 = next(q for q in v["questions"] if q["question"] == "q1")
    new_plans = json.loads((tmp_path / "v" / "plans.json").read_text())
    for c in (c for pl in new_plans for c in pl["author_claims"] if "studies" in c["statement"]):
        gs = (c.get("gap") or {}).get("studies") or {}
        assert {k: c["statement"]["studies"][k] - gs.get(k, 0) for k in gs or c["statement"]["studies"]} == \
            {k: q1["gold_after"]["studies"][k] for k in gs or c["statement"]["studies"]}
    assert v["verification"]["verified"]
