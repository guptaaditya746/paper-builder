"""Paper length (docs/length.md): pages in lint, the real-paper targets, the fill step and the plan's word targets."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from paperbuilder import build, lengths, lint, plancheck, write
from paperbuilder.schema import read_yaml

EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "caching-demo.yaml"


@pytest.fixture(scope="module")
def six():
    data = read_yaml(EXAMPLE.read_text(encoding="utf-8"))
    assert data["defaults"]["pages"] == 6
    return data, build.plans_for(copy.deepcopy(data))


def test_lint_checks_pages_per_dataset_and_per_question():
    data = read_yaml(EXAMPLE.read_text(encoding="utf-8"))
    data["defaults"]["pages"] = 0
    data["questions"][0]["pages"] = "six"
    errs = [p.where for p in lint.check(data)[0] if p.level == "error"]
    assert any("pages" in w and "defaults" in w for w in errs) and any("q1" in w and "pages" in w for w in errs)


def test_targets_come_from_real_papers_and_the_budget_adds_up():
    t = lengths.targets()
    assert t["papers"] >= 200 and 50 <= t["sections"]["results"]["paragraph_words"] <= 120
    b = lengths.budget(6, t)
    assert abs(sum(v for k, v in b.items() if k != "abstract") - 6 * t["words_per_page"]) <= 10


def test_pages_of_takes_the_largest_question_override():
    data = read_yaml(EXAMPLE.read_text(encoding="utf-8"))
    data["questions"][2]["pages"] = 9
    world = {"papers": {"P1": {"questions": ["q1", "q3"]}, "P2": {"questions": ["q1"]}}}
    assert lengths.pages_of(world, data, "P1") == 9 and lengths.pages_of(world, data, "P2") == 6


def test_six_pages_give_each_section_its_budget_with_the_planted_facts_kept(six):
    data, st = six
    world, plans = st["world"], st["plans"]
    assert not [p for p in plancheck.check(world, plans, data) if p.level == "error"]
    natural = build.plans_for({**copy.deepcopy(data), "defaults": {k: v for k, v in data["defaults"].items()
                                                                     if k != "pages"}})
    placed = lambda ps: sorted((p["paper"], x["fact"], x.get("part")) for p in ps for s in p["sections"]  # noqa: E731
                               for g in s["paragraphs"] for x in g["placements"])
    assert placed(plans) == placed(natural["plans"])            # no extra planned content
    assert len(world["facts"]) == len(natural["world"]["facts"])
    for plan in plans:
        paras = [g for s in plan["sections"] for g in s["paragraphs"]]
        rows = sum(1 for g in paras for x in g["placements"] if x["form"] == "table")
        body = sum(g["words"] for s in plan["sections"] if s["name"] != "abstract" for g in s["paragraphs"]) + 12 * rows
        assert abs(body - 6 * 750) < 400, (plan["paper"], body)


def test_free_paragraphs_get_the_free_prose_rule_and_the_papers_names(six):
    _, st = six
    plan = st["plans"][0]
    reqs, _, _ = write.requests(plan, st["world"])
    free = [r for r in reqs if not (r.facts or r.claims or r.tables) and r.section == "method"]
    assert free and all(r.style["words"] > 0 and r.style["names"] for r in free)
    assert any("how the paper's approach works" in rule for rule in free[0].rules)


def test_without_pages_nothing_is_added():
    data = read_yaml(EXAMPLE.read_text(encoding="utf-8"))
    data["defaults"].pop("pages")
    st = build.plans_for(data)
    assert not any("words" in g for p in st["plans"] for s in p["sections"] for g in s["paragraphs"])


def test_free_method_and_setup_paragraphs_get_the_study_as_context(six):
    _, st = six
    plan = next(p for p in st["plans"] if st["world"]["papers"][p["paper"]]["studies"])
    reqs, _, _ = write.requests(plan, st["world"])
    free = [r for r in reqs if not (r.facts or r.claims or r.tables)]
    ctx = [r for r in free if r.section in ("method", "experimental_setup")]
    assert ctx and all(r.style["study"][0]["kind"] and write.STUDY_RULE in r.rules for r in ctx)
    assert not any("study" in r.style for r in free if r.section not in ("method", "experimental_setup"))
