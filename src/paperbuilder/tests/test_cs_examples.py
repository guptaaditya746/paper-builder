"""The CS example inputs (examples/cs-*.yaml, one per subfield and schema base) pass lint, solve and plans_for: all
eight ops, one question each, with no model calls."""
from __future__ import annotations

from pathlib import Path

import pytest

from paperbuilder import build, lint, solve
from paperbuilder.ops import BUILTIN
from paperbuilder.schema import read_yaml

EXAMPLES = sorted((Path(__file__).resolve().parents[3] / "examples").glob("cs-*.yaml"))


def test_there_is_one_example_per_subfield():
    assert [p.stem for p in EXAMPLES] == ["cs-algorithms", "cs-hci", "cs-security", "cs-softeng", "cs-systems"]


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
def test_example_lints_solves_and_plans(path):
    data = read_yaml(path.read_text(encoding="utf-8"))
    assert not [str(p) for p in lint.lint(data) if p.level == "error"]
    assert sorted(q["answer"]["op"] for q in data["questions"]) == sorted(BUILTIN)    # each op once
    [cmp] = [q for q in data["questions"] if q["answer"]["op"] == "compare"]
    assert cmp["evidence_level"] is True and cmp["overclaiming_papers"] >= 1
    _, out = solve.solve(data)
    assert [f"{o.question}: {o.message}" for o in out if not o.ok] == []
    st = build.plans_for(data)
    assert len(st["plans"]) == len(st["world"]["papers"])
    names = {e["name"] for e in st["world"]["entities"].values()}
    assert not [n for n in names if n.startswith("new:")]            # every solver-made entity got a real name
