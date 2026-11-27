"""Solve: turn each given answer into facts (studies, results, numbers) that make it true, then check every answer
by recomputing it from all facts together. Impossible inputs are rejected with a reason in plain words.

Each op does its own solving and recomputing (ops.py); this module holds what they share: picking the setting of a
result, entities, studies, random numbers per question, and the final check.
"""
from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from paperbuilder import facts, lint, ops
from paperbuilder.facts import Entity, Impossible, NotYet, Solution, Study

DEFAULT_RANGE = (1.0, 1000.0)      # result values of a measure without a range
RUNS = (3, 5, 10)
ATTEMPTS = 300


@dataclass
class Outcome:
    question: str
    op: str
    ok: bool
    message: str
    recomputed: dict[str, Any] = field(default_factory=dict)


class SolveCtx:
    def __init__(self, ctx: lint.Ctx, seed: int) -> None:
        self.ctx, self.seed, self.sol = ctx, seed, Solution()
        self.schema = ctx.schema
        self.mk = ctx.measure_kind

    # ---- randomness: one stream per question and attempt, so questions do not shift each other's numbers
    def rng(self, qid: str, attempt: int = 0) -> random.Random:
        return random.Random(f"{self.seed}:{qid}:{attempt}")

    # ---- entities
    def named(self, kind: str, name: Any) -> str:
        """The id of a named entity (its name), added to the solution on first use."""
        name = str(name)
        known = self.ctx.names(kind).get(name)
        fields = {k: v for k, v in (known or {}).items() if k != "name"}
        self.sol.add_entity(Entity(name, kind, name, fields, new=known is None))
        return name

    def new(self, kind: str, tag: str, fields: dict[str, Any] | None = None) -> str:
        """A new entity the world step will name (e.g. a workload no one named)."""
        eid = f"new:{kind}:{tag}"
        self.sol.add_entity(Entity(eid, kind, None, dict(fields or {}), new=True))
        return eid

    def setting(self, qid: str, about: dict[str, Any], skip: tuple[str, ...] = ()) -> dict[str, str]:
        """Entity per result kind: from about (a name, or field values -> a new entity with those values), else a new
        entity for this question. Kinds in `skip` are filled by the op."""
        out = {}
        for k in self.schema.result_about:
            if k in skip:
                continue
            want = about.get(k)
            if isinstance(want, dict):
                if set(want) <= {"all", "any"}:
                    raise NotYet("all / any in about")
                out[k] = self.new(k, qid, want)
            elif want is not None:
                out[k] = self.named(k, want)
            else:
                out[k] = self.new(k, qid)
        return out

    def measure(self, about: dict[str, Any]) -> tuple[str, dict[str, Any], tuple[float, float]]:
        name = str(about[self.mk])
        m = self.ctx.names(self.mk)[name]
        self.named(self.mk, name)
        r = m.get("range")
        return name, m, (float(r[0]), float(r[1])) if r else DEFAULT_RANGE

    def study(self, qid: str, about: dict[str, Any], rng: random.Random, sol: Solution | None = None) -> Study:
        f = dict(about.get("study") or {})
        lo, hi = self.ctx.defaults["years"]
        year = int(f.get("year", rng.randint(lo, hi)))
        runs = int(f.get("runs", rng.choice(RUNS)))
        return (sol or self.sol).add_study(qid, year, runs, about.get("paper"))


def log_uniform(rng: random.Random, lo: float, hi: float) -> float:
    return math.exp(rng.uniform(math.log(lo), math.log(hi)))


# ------------------------------------------------------------------ driver
def study_year_from_paper(q: dict[str, Any]) -> dict[str, Any]:
    """A study's year is its paper's year (by definition; lint rejects inputs that set them differently). The
    solvers read the year from about.study, so a year given only as about.paper.year is copied there."""
    about = q.get("about") or {}
    paper = about.get("paper")
    if not isinstance(paper, dict) or "year" not in paper:
        return q
    study = dict(about.get("study") or {}) if isinstance(about.get("study"), dict) else {}
    if "year" in study:
        return q
    return q | {"about": about | {"study": study | {"year": paper["year"]}}}


def solve(data: dict[str, Any]) -> tuple[Solution, list[Outcome]]:
    problems, ctx = lint.check(data)
    errors = [p for p in problems if p.level == "error"]
    if errors:
        raise Impossible("the input does not pass lint:\n" + "\n".join(map(str, errors)))
    sc = SolveCtx(ctx, int(data["seed"]))
    out: list[Outcome] = []
    for q in data["questions"]:
        op = ops.registry()[q["answer"]["op"]]
        try:
            op.solve(sc, study_year_from_paper(q))
            out.append(Outcome(q["id"], op.name, True, "solved"))
        except Impossible as e:
            out.append(Outcome(q["id"], op.name, False, str(e)))
        except NotYet as e:
            out.append(Outcome(q["id"], op.name, False, f"not solved yet ({e}); comes in a later phase"))
    # the final check: every solved answer, recomputed from all facts together, must equal the given answer
    for o, q in zip(out, data["questions"]):
        if not o.ok:
            continue
        op = ops.registry()[q["answer"]["op"]]
        got = op.recompute(sc, q, sc.sol)
        diff = op.differences(q["answer"], got)
        o.recomputed = got
        if diff:
            o.ok, o.message = False, "facts from other questions change this answer: " + "; ".join(diff)
        else:
            o.message = "recomputed answer equals the given answer"
    return sc.sol, out


def solve_file(path: str | Path) -> tuple[Solution, list[Outcome]]:
    from paperbuilder.schema import read_yaml
    return solve(read_yaml(Path(path).read_text(encoding="utf-8")))


def write(sol: Solution, outcomes: list[Outcome], dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    p = dest / "solution.json"
    p.write_text(json.dumps(sol.to_json() | {"questions": [o.__dict__ for o in outcomes]}, indent=1,
                            ensure_ascii=False), encoding="utf-8")
    return p


__all__ = ["solve", "solve_file", "write", "Impossible", "NotYet", "SolveCtx", "Outcome", "facts"]
