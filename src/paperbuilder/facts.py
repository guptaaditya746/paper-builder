"""The facts a solution is made of, and the shared rules for reading them back.

A Solution holds entities, studies and results. Ops (ops.py) write facts into it when solving and read them back when
recomputing; both directions use the matching and number rules here, so they cannot drift apart.

Rules (documented in docs/ops.md):
- A result matches `about` when every key in about holds: a kind's name or field values, the measure, the study's
  fields, and `without` (a result with `without` matches only an about that names the same component).
- A study's change on one comparison is the log ratio y = ln(about side / other side). Its standard error comes
  from the reported spreads (standard deviations) and runs: se = sqrt((sd_a/m_a)^2/runs + (sd_b/m_b)^2/runs).
- improves / worsens: the 95% interval y ± 1.96 se lies wholly on the better / worse side of 0; otherwise no_effect.
- Pooled change: inverse-variance pool of the studies' log ratios (quant.pooled), as a percent: (e^m - 1) * 100.
  Only results of the same measure, unit and setting are pooled.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any

from paperbuilder import quant

Z = quant.Z


class Impossible(Exception):
    """The answer cannot be made true; the message says why in plain words, and how to fix it."""


class NotYet(Exception):
    """The op has no solver yet."""


@dataclass
class Entity:
    id: str
    kind: str
    name: str | None                   # None: the world step invents it
    fields: dict[str, Any] = field(default_factory=dict)
    new: bool = False                  # made by the solver, not listed by the user


@dataclass
class Study:
    id: str
    question: str
    year: int
    runs: int
    paper: dict[str, Any] = field(default_factory=dict)    # fields the study's paper must have (from about.paper)


@dataclass
class Result:
    id: str
    study: str
    about: dict[str, str]              # kind -> entity id
    measure: str                       # measure entity id
    value: float
    spread: float                      # standard deviation over runs
    unit: str
    without: str | None = None         # component left out (ablation)
    questions: list[str] = field(default_factory=list)
    decimals: int | None = None        # decimals papers print value and spread with (None: the value's own)


@dataclass
class Solution:
    entities: dict[str, Entity] = field(default_factory=dict)
    studies: dict[str, Study] = field(default_factory=dict)
    results: list[Result] = field(default_factory=list)

    def add_entity(self, e: Entity) -> Entity:
        self.entities.setdefault(e.id, e)
        return self.entities[e.id]

    def add_study(self, question: str, year: int, runs: int, paper: dict[str, Any] | None = None) -> Study:
        s = Study(f"S{len(self.studies) + 1}", question, year, runs, dict(paper or {}))
        self.studies[s.id] = s
        return s

    def add_result(self, **kw: Any) -> Result:
        r = Result(id=f"R{len(self.results) + 1}", **kw)
        self.results.append(r)
        return r

    def to_json(self) -> dict[str, Any]:
        return {"entities": {k: asdict(v) for k, v in self.entities.items()},
                "studies": {k: asdict(v) for k, v in self.studies.items()},
                "results": [asdict(r) for r in self.results]}


# ------------------------------------------------------------------ numbers
def decimals_of(x: Any) -> int:
    """Decimals a number was written with: -18 -> 0, -18.5 -> 1, and 18.50 -> 2 when it comes from the input file
    (schema.Written keeps the text) or is given as the string "18.50"."""
    e = Decimal(getattr(x, "text", None) or str(x)).as_tuple().exponent
    return max(0, -e) if isinstance(e, int) else 0


def report_decimals(x: float, sig: int = 3) -> int:
    """Decimals that show about `sig` significant digits, as papers report: 12.4, 0.532, 1840."""
    if x == 0:
        return 0
    return max(0, sig - 1 - math.floor(math.log10(abs(x))))


def answer_decimals(answer: dict[str, Any]) -> dict[str, int]:
    """The precision of each number in a given answer, as written: {"pooled_change.value": 0, "values.1.value": 2}.
    Papers report these numbers at this precision and gold uses it; gold also keeps the exact value."""
    out: dict[str, int] = {}

    def walk(x: Any, path: str) -> None:
        if isinstance(x, dict):
            for k, v in x.items():
                walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(x, list):
            for i, v in enumerate(x):
                walk(v, f"{path}.{i}")
        elif isinstance(x, (int, float)) and not isinstance(x, bool):
            out[path] = decimals_of(x)
    walk({k: v for k, v in answer.items() if k not in ("op", "studies", "n", "from", "to")}, "")
    return out


def rounded(x: float, d: int) -> float:
    v = round(x + 0.0, d)
    return float(int(v)) if d == 0 else v


def log_ratio(a: Result, b: Result, runs: int) -> tuple[float, float]:
    """(y, se) of a against b, from the reported numbers."""
    y = math.log(a.value / b.value)
    se = math.sqrt(((a.spread / a.value) ** 2 + (b.spread / b.value) ** 2) / runs)
    return y, se


def outcome(y: float, se: float, better: str) -> str:
    """improves / no_effect / worsens for the about side, by the measure's direction."""
    sign = -1 if better == "lower" else 1
    lo, hi = y - Z * se, y + Z * se
    if sign * lo > 0 and sign * hi > 0:
        return "improves"
    if sign * lo < 0 and sign * hi < 0:
        return "worsens"
    return "no_effect"


def pooled_percent(pairs: list[tuple[float, float, Any]]) -> float:
    """Pooled change in % from (y, se, setting key) per study. One study: its own change."""
    if len(pairs) == 1:
        return (math.exp(pairs[0][0]) - 1) * 100
    rows = [{"estimate": math.exp(y), "ci_low": math.exp(y - Z * se), "ci_high": math.exp(y + Z * se), "key": k}
            for y, se, k in pairs]
    return (quant.pooled(rows, {"scale": "ratio", "decimals": 10})["estimate"] - 1) * 100


# ------------------------------------------------------------------ matching
def entity_matches(sol: Solution, eid: str | None, want: Any, ref_ids: dict[str, str]) -> bool:
    """want: a name (resolved through ref_ids: name -> entity id) or {field: value}."""
    if eid is None:
        return False
    if isinstance(want, dict):
        if set(want) <= {"all", "any"} and want:
            raise NotImplementedError("all / any in about are solved in a later phase")
        f = sol.entities[eid].fields
        return all(k in f and str(f[k]) == str(v) for k, v in want.items())
    return eid == ref_ids.get(str(want), str(want))


def result_matches(sol: Solution, r: Result, about: dict[str, Any], measure_kind: str,
                   ref_ids: dict[str, str] | None = None) -> bool:
    ref_ids = ref_ids or {}
    st = sol.studies[r.study]
    if "without" not in about and r.without is not None:
        return False
    for k, want in about.items():
        if k == measure_kind:
            ok = r.measure == ref_ids.get(str(want), str(want))
        elif k == "study":
            ok = all(str(getattr(st, f, None)) == str(v) for f, v in want.items())
        elif k == "paper":
            ok = all(str(st.paper.get(f)) == str(v) for f, v in want.items())
        elif k == "without":
            ok = r.without == ref_ids.get(str(want), str(want))
        else:
            ok = entity_matches(sol, r.about.get(k), want, ref_ids)
        if not ok:
            return False
    return True
