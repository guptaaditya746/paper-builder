"""Paper length (docs/length.md): pages in lint, the real-paper targets, the fill step and the plan's word targets."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from paperbuilder import build, fill, lengths, lint, plancheck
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
    assert fill.pages_of(world, data, "P1") == 9 and fill.pages_of(world, data, "P2") == 6


def test_six_pages_fill_the_plan_mostly_with_facts_and_keep_the_answers(six):
    data, st = six
    world, plans = st["world"], st["plans"]
    assert not [p for p in plancheck.check(world, plans, data) if p.level == "error"]
    for plan in plans:
        paras = [g for s in plan["sections"] for g in s["paragraphs"]]
        assert all(g.get("words") for g in paras)
        rows = sum(1 for g in paras for pl in g["placements"] if pl["form"] == "table")
        words = sum(g["words"] for g in paras) + 12 * rows            # a table row takes about a line
        free = sum(g["words"] for g in paras if not g["placements"])
        assert words >= 3000 and free / words < 0.3, (plan["paper"], words, free)
    assert any(s["name"] == "discussion" for p in plans for s in p["sections"])
    added = [f for f in world["facts"] if f["role"] == "background" and f["kind"] in ("comparison", "citation")]
    assert len(added) > 100


def test_without_pages_nothing_is_added():
    data = read_yaml(EXAMPLE.read_text(encoding="utf-8"))
    data["defaults"].pop("pages")
    st = build.plans_for(data)
    assert not any("words" in g for p in st["plans"] for s in p["sections"] for g in s["paragraphs"])
