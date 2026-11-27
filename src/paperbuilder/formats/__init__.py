"""File formats (JSON Schemas in this folder) and the checks every step shares.

- validate(obj, "solution" | "world"): schema errors in plain words (empty list = valid).
- solution_from_world(world): the world's entities, studies and result facts as a facts.Solution, so ops.recompute
  reads a world exactly as it reads a solution.
- recheck(world, data): every solved question recomputed from all the world's results; {question id: differences}.
  Any step that adds facts (distractors, background, variants) must leave this empty.
"""
from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

import jsonschema

from paperbuilder import facts as F

HERE = Path(__file__).resolve().parent


@cache
def schema(name: str) -> dict[str, Any]:
    return json.loads((HERE / f"{name}.schema.json").read_text(encoding="utf-8"))


def validate(obj: Any, name: str) -> list[str]:
    v = jsonschema.Draft202012Validator(schema(name))
    return [f"{'/'.join(map(str, e.absolute_path)) or '(top)'}: {e.message}"
            for e in sorted(v.iter_errors(obj), key=lambda e: list(map(str, e.absolute_path)))]


def solution_from_world(world: dict[str, Any]) -> F.Solution:
    sol = F.Solution()
    for eid, e in world["entities"].items():
        sol.entities[eid] = F.Entity(eid, e["kind"], e["name"], dict(e["fields"]), e["new"])
    for sid, s in world["studies"].items():
        paper = world["papers"].get(s["paper"], {})
        sol.studies[sid] = F.Study(sid, s["question"] or "", s["year"], s["runs"],
                                   {"venue": paper.get("venue"), "year": paper.get("year")})
    for f in world["facts"]:
        if f["kind"] == "result":
            sol.results.append(F.Result(f["id"], f["study"], dict(f["about"]), f["measure"], f["value"], f["spread"],
                                        f["unit"], f.get("without"), list(f["questions"])))
    return sol


def recheck(world: dict[str, Any], data: dict[str, Any]) -> dict[str, list[str]]:
    """Recompute every question of the input from the world's results. Questions whose op has no solver yet are
    skipped. Returns {question id: differences} for the questions that no longer hold."""
    from paperbuilder import lint, ops
    from paperbuilder.solve import SolveCtx
    _, ctx = lint.check(data)
    sc = SolveCtx(ctx, int(data["seed"]))
    sol = solution_from_world(world)
    out = {}
    for q in data["questions"]:
        op = ops.registry()[q["answer"]["op"]]
        try:
            diff = op.differences(q["answer"], op.recompute(sc, q, sol))
        except F.NotYet:
            continue
        if diff:
            out[str(q["id"])] = diff
    return out
