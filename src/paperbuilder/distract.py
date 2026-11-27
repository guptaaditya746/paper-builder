"""Distractors and background facts: the step after the world step (docs/distractors.md).

add(world, data, seed) returns a new world.json with
- distractors: true near-miss result facts aimed at one question each (role "distractor", near_miss_of, differs_in);
- background facts: true result and setup facts that no question uses, until a share defaults.background_share of
  all statements is background.

Near-miss rule. A question fixes some *dimensions*: every key of its `about` (a result kind such as workload, the
measure, `without`, and each field of `study` and `paper`, written study.year, paper.venue). A compare question has
two filters, its about side and its other side (about with the `against` keys replaced). A distractor is one result
fact that, for at least one filter, fails in exactly one dimension and matches all the others, and that fully matches
no filter. `differs_in` names that one dimension. Distractors are made from a *base*: one of the question's evidence
results (or, when the question has none, e.g. an absent question, a result that would answer it), copied with
exactly one dimension changed: another entity of that kind, another measure (with a new value in its range), another
component left out, or a study whose year (or other study / paper field) differs. Dimensions the question does not
fix (e.g. the condition of a compare question that names none) are not dimensions: a result that changes only them
would still match the question, so it is evidence or noise, not a near miss. Every candidate is checked against the
rule above and against the answers (below) before it is kept.

Answers hold (world.json rule 5). Each candidate fact is applied to a Solution read from the world, every question is
recomputed exactly as formats.recheck does, and the candidate is dropped when any answer changes. Questions whose op
has no recompute yet (NotYet) cannot be checked that way, so a candidate that fully matches such a question's filter
is dropped too. At the end formats.validate and formats.recheck are run on the result; a failure raises.

Statements. Every fact in world["facts"] counts as one statement, whatever its kind (result, setup, citation,
author_claim, comparison). The background share is (facts with role background) / (all facts), counted after the
distractors are added; background facts are added until it is at least defaults.background_share.

Background facts are
- results on a measure no question asks about (any measure if all are asked), about entities no question names
  (preferred), in a study no question was made for; never matching any question's filter;
- setup facts: one entity field value (number, count, fraction, year or choice fields of the schema), the value the
  entity already has, or a new one inside the field's range (then also written into the entity's fields).

Numbers: values inside the measure's range (solve.DEFAULT_RANGE when it has none), shown with facts.report_decimals,
spreads 2-10% of the value (ops.sd_for). A value near a base value stays within 15% of it.

Placement: a new result goes into a study made for no question (question null). Papers are tried in this order: the
question's papers that hold no study for that question, then the other papers, each group by fewest facts added here,
ties in seeded order. A paper gets at most one such study; a new one is S<n> continuing the numbering, with the
paper's year and 3, 5 or 10 runs.

Entities: an entity already in the world is used first, then one named in the input (or its base schema), added with
aliases []. Only when a kind has no other entity is one invented: id new:<kind>:c<n>, name "<Kind> <Letter>" (e.g.
"Workload B"), the first letter whose name clashes with no name or alias in the world. New facts get ids F<n>.
"""
from __future__ import annotations

import copy
import math
import random
import re
import warnings
from collections import Counter
from typing import Any

from paperbuilder import facts as F
from paperbuilder import formats, lint, ops
from paperbuilder.schema import BUILTIN_KINDS, NUMERIC, WITHOUT
from paperbuilder.solve import DEFAULT_RANGE, RUNS, SolveCtx

TRIES_PER_FACT = 60          # candidates tried per wanted fact before giving up on it
NEAR = 0.15                  # a changed value stays within 15% of its base value
SETUP_SHARE = 0.3            # chance that a background fact is a setup fact (while setup candidates remain)


def add(world: dict[str, Any], data: dict[str, Any], seed: int) -> dict[str, Any]:
    """A new world with distractors and background facts added (the input world is not changed)."""
    errs = formats.validate(world, "world")
    if errs:
        raise ValueError("the input world does not follow its schema: " + "; ".join(errs[:5]))
    bad = formats.recheck(world, data)
    if bad:
        raise ValueError(f"the input world does not hold its answers: {bad}")
    b = Builder(copy.deepcopy(world), data, seed)
    b.distractors()
    b.background()
    errs, bad = formats.validate(b.w, "world"), formats.recheck(b.w, data)
    if errs or bad:                     # cannot happen: every fact was checked; kept as the hard invariant
        raise AssertionError(f"distract broke the world: {errs[:5]} {bad}")
    return b.w


# ------------------------------------------------------------------ the near-miss rule
def filters(q: dict[str, Any]) -> list[dict[str, Any]]:
    """The filters a result must match to be used by q: about, and for compare also the other side."""
    about = dict(q["about"])
    if q["answer"]["op"] == "compare":
        return [about, about | dict(q["answer"]["against"])]
    return [about]


def dims(filt: dict[str, Any]) -> list[str]:
    """The dimensions a filter fixes: kinds, the measure, without, study.<field>, paper.<field>."""
    out = []
    for k, v in filt.items():
        if k in ("study", "paper") and isinstance(v, dict):
            out += [f"{k}.{f}" for f in v]
        else:
            out.append(k)
    return out


def failed(sol: F.Solution, r: F.Result, filt: dict[str, Any], mk: str) -> set[str]:
    """The dimensions of filt that r does not match (as facts.result_matches reads them, one key at a time)."""
    st = sol.studies[r.study]
    out = set()
    for k, want in filt.items():
        if k == "study":
            out |= {f"study.{f}" for f, v in want.items() if str(getattr(st, f, None)) != str(v)}
        elif k == "paper":
            out |= {f"paper.{f}" for f, v in want.items() if str(st.paper.get(f)) != str(v)}
        elif k == mk:
            if r.measure != str(want):
                out.add(k)
        elif k == WITHOUT:
            if r.without != str(want):
                out.add(k)
        elif not F.entity_matches(sol, r.about.get(k), want, {}):
            out.add(k)
    if WITHOUT not in filt and r.without is not None:
        out.add(WITHOUT)
    return out


def near_miss(sol: F.Solution, r: F.Result, q: dict[str, Any], mk: str) -> str | None:
    """The one dimension in which r misses q (the rule in the module docstring), or None if r is no near miss."""
    try:
        fs = [failed(sol, r, f, mk) for f in filters(q)]
    except NotImplementedError:          # all / any in about: not read yet, so not judged
        return None
    if any(not f for f in fs):
        return None
    ones = sorted({next(iter(f)) for f in fs if len(f) == 1})
    return ones[0] if len(ones) == 1 else None


def uses(sol: F.Solution, r: F.Result, q: dict[str, Any], mk: str) -> bool:
    """Does r fully match one of q's filters (so q would read it)? Unreadable filters count as a match."""
    try:
        return any(not failed(sol, r, f, mk) for f in filters(q))
    except NotImplementedError:
        return True


# ------------------------------------------------------------------ builder
class Builder:
    def __init__(self, w: dict[str, Any], data: dict[str, Any], seed: int) -> None:
        self.w, self.data, self.seed = w, data, seed
        _, self.ctx = lint.check(data)
        self.mk = self.ctx.measure_kind
        self.sc = SolveCtx(self.ctx, int(data["seed"]))
        self.sol = formats.solution_from_world(w)
        self.wq = {str(q["id"]): q for q in w["questions"]}
        self.unread = []                 # questions whose op cannot recompute yet
        for q in data["questions"]:
            op = ops.registry()[q["answer"]["op"]]
            try:
                op.recompute(self.sc, q, self.sol)
            except F.NotYet:
                self.unread.append(q)
        self.added = Counter()           # facts added here per paper
        self.fnum = max([int(m[1]) for f in w["facts"] if (m := re.fullmatch(r"F(\d+)", f["id"]))], default=0)
        self.snum = max([int(m[1]) for s in w["studies"] if (m := re.fullmatch(r"S(\d+)", s))], default=0)

    def rng(self, *tag: Any) -> random.Random:
        return random.Random(":".join(map(str, (self.seed, "distract") + tag)))

    # ---- the guard: every answer recomputed, exactly as formats.recheck does
    def holds(self) -> bool:
        for q in self.data["questions"]:
            op = ops.registry()[q["answer"]["op"]]
            try:
                if op.differences(q["answer"], op.recompute(self.sc, q, self.sol)):
                    return False
            except F.NotYet:
                continue
        return True

    def offer(self, fact: dict[str, Any], study: dict[str, Any] | None = None,
              entities: list[dict[str, Any]] = (), field_set: tuple[str, str, Any] | None = None,
              keep=lambda r: True) -> bool:
        """Try one new fact (with the new study, entities or entity field value it needs). It is kept only when
        keep(result) holds and every answer still holds; otherwise nothing changes. Returns whether it was kept."""
        sol = self.sol
        entities = list(entities)
        if fact["kind"] == "result":            # every entity a result names is in the world
            named = [*fact["about"].items(), (self.mk, fact["measure"])]
            named += [("component", fact["without"])] if fact["without"] is not None else []
            have = {e["id"] for e in entities}
            entities += [self.entity(k, i) for k, i in named if i not in self.w["entities"] and i not in have]
        new_ids = [e["id"] for e in entities if e["id"] not in sol.entities]
        for e in entities:
            sol.entities.setdefault(e["id"], F.Entity(e["id"], e["kind"], e["name"], dict(e["fields"]), e["new"]))
        if study is not None:
            p = self.w["papers"][study["paper"]]
            sol.studies[study["id"]] = F.Study(study["id"], "", study["year"], study["runs"],
                                               {"venue": p.get("venue"), "year": p.get("year")})
        old_field = None
        if field_set is not None:
            eid, fname, value = field_set
            old_field = (fname in sol.entities[eid].fields, sol.entities[eid].fields.get(fname))
            sol.entities[eid].fields[fname] = value
        r = None
        if fact["kind"] == "result":
            r = F.Result(fact["id"], fact["study"], dict(fact["about"]), fact["measure"], fact["value"],
                         fact["spread"], fact["unit"], fact["without"], [])
            sol.results.append(r)
        ok = (r is None or (keep(r) and not self.dup(r) and not any(uses(sol, r, q, self.mk) for q in self.unread))) \
            and self.holds()
        if not ok:                                  # undo
            if r is not None:
                sol.results.pop()
            if field_set is not None:
                had, v = old_field
                if had:
                    sol.entities[field_set[0]].fields[field_set[1]] = v
                else:
                    del sol.entities[field_set[0]].fields[field_set[1]]
            if study is not None:
                del sol.studies[study["id"]]
            for i in new_ids:
                del sol.entities[i]
            return False
        for e in entities:                          # keep
            self.w["entities"].setdefault(e["id"], copy.deepcopy(e))
        if study is not None:
            self.w["studies"][study["id"]] = study
            self.w["papers"][study["paper"]]["studies"].append(study["id"])
            self.snum += 1
        if field_set is not None:
            self.w["entities"][field_set[0]]["fields"][field_set[1]] = field_set[2]
        self.w["facts"].append(fact)
        self.fnum += 1
        if fact["kind"] == "result":
            self.added[self.w["studies"][fact["study"]]["paper"]] += 1
        return True

    def dup(self, r: F.Result) -> bool:
        """Another result already reports this setting in this study (it would be a second, clashing number)."""
        return any(o is not r and o.study == r.study and o.about == r.about and o.measure == r.measure
                   and o.without == r.without for o in self.sol.results)

    def fid(self) -> str:
        return f"F{self.fnum + 1}"

    # ---- studies and papers
    def free_study(self, pid: str, rng: random.Random) -> tuple[str, dict[str, Any] | None]:
        """The paper's study made for no question: (id, None) if it exists, else (new id, the new study)."""
        for sid in self.w["papers"][pid]["studies"]:
            if self.w["studies"][sid]["question"] is None:
                return sid, None
        sid = f"S{self.snum + 1}"
        return sid, {"id": sid, "paper": pid, "year": self.w["papers"][pid]["year"], "runs": rng.choice(RUNS),
                     "question": None}

    def paper_order(self, rng: random.Random, qid: str | None) -> list[str]:
        """The question's papers without a study for it first, then the others; fewest facts added first."""
        pids = list(self.w["papers"])
        rng.shuffle(pids)
        q_papers = set(self.wq[qid]["papers"]) if qid else set()

        def has_q_study(pid):
            return any(self.w["studies"][s]["question"] == qid for s in self.w["papers"][pid]["studies"])
        first = [p for p in pids if p in q_papers and not has_q_study(p)]
        rest = [p for p in pids if p not in first]
        return sorted(first, key=lambda p: self.added[p]) + sorted(rest, key=lambda p: self.added[p])

    def study_fits(self, pid: str, filt: dict[str, Any], dim: str) -> bool:
        """Does a study in this paper match the filter's study and paper fields (and miss the one that is dim)?"""
        p = self.w["papers"][pid]
        for k in ("study", "paper"):
            for f, v in (filt.get(k) or {}).items():
                have = p.get(f) if (k == "paper" or f == "year") else None
                if k == "study" and f != "year":
                    return False                       # other study fields (runs) are not placed here
                if (str(have) == str(v)) == (f"{k}.{f}" == dim):
                    return False
        return True

    # ---- entities, measures and numbers
    def measure_fields(self, name: str) -> dict[str, Any]:
        e = self.w["entities"].get(name)
        return dict(e["fields"]) if e else dict(self.ctx.names(self.mk).get(name, {}))

    def range_of(self, name: str) -> tuple[float, float]:
        r = self.measure_fields(name).get("range")
        return (float(r[0]), float(r[1])) if r else DEFAULT_RANGE

    def measures(self) -> list[str]:
        out = [eid for eid, e in self.w["entities"].items() if e["kind"] == self.mk]
        return out + [n for n in self.ctx.names(self.mk) if n not in out]

    def entity(self, kind: str, name: str) -> dict[str, Any]:
        """The world entity, or the input's (aliases [])."""
        if name in self.w["entities"]:
            return self.w["entities"][name]
        fields = {k: v for k, v in self.ctx.names(kind).get(name, {}).items() if k != "name"}
        return {"id": name, "kind": kind, "name": name, "aliases": [], "fields": fields, "new": False}

    def pool(self, kind: str) -> list[str]:
        """Entities of a kind: the world's, then the input's."""
        out = [eid for eid, e in self.w["entities"].items() if e["kind"] == kind]
        return out + [n for n in self.ctx.names(kind) if n not in out]

    def invent(self, kind: str) -> dict[str, Any]:
        """A new entity with a simple, non-clashing name '<Kind> <Letter>'."""
        taken = {s.lower() for e in self.w["entities"].values() for s in [e["name"], *e["aliases"]]}
        n = sum(1 for e in self.w["entities"] if e.startswith(f"new:{kind}:c")) + 1
        for i in range(1, 26 * 26):
            letter = chr(65 + i % 26) + (str(i // 26 + 1) if i >= 26 else "")
            name = f"{kind.capitalize()} {letter}"
            if name.lower() not in taken and not any(name.lower() in t or t in name.lower() for t in taken if t):
                return {"id": f"new:{kind}:c{n}", "kind": kind, "name": name, "aliases": [], "fields": {}, "new": True}
        raise RuntimeError(f"no free name for a new {kind}")

    def number(self, rng: random.Random, measure: str, near: float | None = None) -> tuple[float, float]:
        """(value, spread) inside the measure's range: near a base value, or anywhere in the middle of the range."""
        lo, hi = self.range_of(measure)
        if near is not None:
            v = near * (1 + rng.choice((-1, 1)) * rng.uniform(0.03, NEAR))
        else:
            a, b = math.log(lo), math.log(hi)
            v = math.exp(rng.uniform(a + 0.2 * (b - a), a + 0.8 * (b - a)))
        v = min(max(v, lo), hi)
        d = F.report_decimals(v)
        v = F.rounded(v, d)
        if v <= 0 or not lo <= v <= hi:
            d += 1
            v = F.rounded(min(max(v, lo), hi), d)
        return v, ops.sd_for(rng, v, d)

    # ---- distractors
    def bases(self, q: dict[str, Any], rng: random.Random) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """(base, filter) pairs: the question's evidence results with the filter each fully matches, or, without
        evidence, a result that would answer the question (study fields come from placement)."""
        out = []
        qid = str(q["id"])
        for f in self.w["facts"]:
            if f["kind"] == "result" and qid in f["questions"]:
                r = next(x for x in self.sol.results if x.id == f["id"])
                for filt in filters(q):
                    try:
                        if not failed(self.sol, r, filt, self.mk):
                            out.append((f, filt))
                            break
                    except NotImplementedError:
                        break
        if out:
            return out
        about = q["about"]
        others = [f for f in self.w["facts"] if f["kind"] == "result"]
        model = rng.choice(others)["about"] if others else {}
        setting = {}
        for k in self.ctx.schema.result_about:
            want = about.get(k)
            if isinstance(want, (str, int, float)):
                setting[k] = str(want)
            elif isinstance(want, dict):
                return []                                   # field filters: no base made (documented)
            elif k in model:
                setting[k] = model[k]
            else:
                pool = self.pool(k)
                if not pool:
                    return []
                setting[k] = rng.choice(pool)
        measure = str(about[self.mk]) if self.mk in about else rng.choice(self.measures())
        base = {"about": setting, "measure": measure, "value": None, "without": about.get(WITHOUT)}
        return [(base, f) for f in filters(q)[:1]]

    def distractors(self) -> None:
        dflt = int(self.ctx.defaults["distractors_per_question"])
        for q in self.data["questions"]:
            qid = str(q["id"])
            want = int(q.get("distractors_per_question", dflt))
            rng = self.rng(qid)
            bases = self.bases(q, rng)
            if not bases or want <= 0:
                if want > 0:
                    warnings.warn(f"{qid}: no base to make distractors from", stacklevel=2)
                continue
            got, tries = 0, 0
            used_dims: Counter = Counter()
            while got < want and tries < TRIES_PER_FACT * want:
                tries += 1
                base, filt = rng.choice(bases)
                ds = dims(filt)
                rng.shuffle(ds)
                dim = min(ds, key=lambda d: used_dims[d])     # spread the distractors over the dimensions
                if self.distractor(q, base, filt, dim, rng):
                    got += 1
                    used_dims[dim] += 1
            if got < want:
                warnings.warn(f"{qid}: only {got} of {want} distractors fit the near-miss rule and the answers",
                              stacklevel=2)

    def distractor(self, q: dict[str, Any], base: dict[str, Any], filt: dict[str, Any], dim: str,
                   rng: random.Random) -> bool:
        qid = str(q["id"])
        about, measure, without = dict(base["about"]), str(base["measure"]), base.get("without")
        entities: list[dict[str, Any]] = []
        near = base.get("value")
        wants = [f.get(dim) for f in filters(q)]
        if dim == self.mk:
            alts = [m for m in self.measures() if m not in map(str, wants)]
            if not alts:
                return False
            measure, near = rng.choice(alts), None
            entities.append(self.entity(self.mk, measure))
        elif dim == WITHOUT:
            alts = [c for c in self.pool("component") if c not in map(str, wants)]
            if not alts:
                return False
            without = rng.choice(alts)
            entities.append(self.entity("component", without))
        elif dim in self.ctx.schema.result_about:
            alts = [e for e in self.pool(dim) if not any(self.matches_entity(dim, e, x) for x in wants)]
            if alts:
                e = self.entity(dim, rng.choice(alts))
            else:
                e = self.invent(dim)
            about[dim] = e["id"]
            entities.append(e)
        elif not dim.startswith(("study.", "paper.")):
            return False
        mf = self.measure_fields(measure)
        unit = str(mf.get("unit", base.get("unit", "")))
        value, spread = self.number(rng, measure, near)
        for pid in self.paper_order(rng, qid):
            if not self.study_fits(pid, filt, dim):
                continue
            sid, study = self.free_study(pid, rng)
            fact = {"id": self.fid(), "kind": "result", "role": "distractor", "questions": [], "near_miss_of": qid,
                    "differs_in": [dim], "study": sid, "about": about, "measure": measure, "value": value,
                    "spread": spread, "unit": unit, "without": without}
            if self.offer(fact, study, entities, keep=lambda r: near_miss(self.sol, r, q, self.mk) == dim):
                return True
        return False

    def matches_entity(self, kind: str, eid: str, want: Any) -> bool:
        if want is None:
            return False
        if isinstance(want, dict):
            fields = self.entity(kind, eid)["fields"]
            if set(want) <= {"all", "any"}:
                return True
            return all(k in fields and str(fields[k]) == str(v) for k, v in want.items())
        return eid == str(want)

    # ---- background
    def share(self) -> tuple[int, int]:
        return sum(1 for f in self.w["facts"] if f["role"] == "background"), len(self.w["facts"])

    def needed(self) -> int:
        s = float(self.ctx.defaults["background_share"])
        if s >= 1:
            raise ValueError("background_share must be below 1")
        bg, total = self.share()
        return max(0, math.ceil((s * total - bg) / (1 - s) - 1e-9))

    def background(self) -> None:
        rng = self.rng("background")
        asked_m = {str(q["about"].get(self.mk)) for q in self.data["questions"]}
        named = {str(v) for q in self.data["questions"] for v in [*q["about"].values(),
                                                                *q["answer"].get("against", {}).values()]
                 if isinstance(v, (str, int, float))}
        named |= {str(q["answer"]["item"]) for q in self.data["questions"] if "item" in q["answer"]}
        measures = [m for m in self.measures() if m not in asked_m] or self.measures()
        setups = self.setup_candidates()
        rng.shuffle(setups)
        fails = 0
        while self.needed() > 0 and fails < TRIES_PER_FACT:
            if setups and rng.random() < SETUP_SHARE:
                ok = self.background_setup(setups.pop())
            else:
                ok = self.background_result(rng, measures, named)
            fails = 0 if ok else fails + 1
        if self.needed() > 0:
            warnings.warn(f"background share not reached: {self.share()}", stacklevel=2)

    def background_result(self, rng: random.Random, measures: list[str], named: set[str]) -> bool:
        about = {}
        for k in self.ctx.schema.result_about:
            pool = self.pool(k)
            pref = [e for e in pool if e not in named] or pool
            if not pref:
                return False
            about[k] = rng.choice(pref)
        measure = rng.choice(measures)
        entities = [self.entity(k, e) for k, e in about.items()] + [self.entity(self.mk, measure)]
        value, spread = self.number(rng, measure)
        unit = str(self.measure_fields(measure).get("unit", ""))
        pid = self.paper_order(rng, None)[0]
        sid, study = self.free_study(pid, rng)
        fact = {"id": self.fid(), "kind": "result", "role": "background", "questions": [], "study": sid,
                "about": about, "measure": measure, "value": value, "spread": spread, "unit": unit, "without": None}
        return self.offer(fact, study, entities,
                          keep=lambda r: not any(uses(self.sol, r, q, self.mk) for q in self.data["questions"]))

    def setup_candidates(self) -> list[tuple[str, str, Any]]:
        """(entity id, field, field spec) for each entity field no setup fact states yet."""
        stated = {(f["entity"], f["field"]) for f in self.w["facts"] if f["kind"] == "setup"}
        out = []
        for eid, e in self.w["entities"].items():
            if e["kind"] in (self.mk, *BUILTIN_KINDS):
                continue
            for fname, spec in self.ctx.kinds.get(e["kind"], {}).items():
                if (eid, fname) not in stated and (spec.type in NUMERIC or spec.type == "choice"):
                    out.append((eid, fname, spec))
        return out

    def background_setup(self, cand: tuple[str, str, Any]) -> bool:
        eid, fname, spec = cand
        rng = self.rng("setup", eid, fname)
        fields = self.w["entities"][eid]["fields"]
        value = fields[fname] if fname in fields else self.field_value(rng, spec)
        fact = {"id": self.fid(), "kind": "setup", "role": "background", "questions": [], "entity": eid,
                "field": fname, "value": value}
        return self.offer(fact, field_set=None if fname in fields else (eid, fname, value))

    def field_value(self, rng: random.Random, spec: Any) -> Any:
        if spec.type == "choice":
            return rng.choice(spec.choices)
        if spec.type == "fraction":
            return round(rng.uniform(0.05, 0.95), 2)
        if spec.type == "year":
            lo, hi = spec.range or self.ctx.defaults["years"]
            return rng.randint(int(lo), int(hi))
        lo, hi = spec.range or (2.0, 1000.0)
        v = math.exp(rng.uniform(math.log(max(lo, 1e-9)), math.log(hi)))
        if spec.type == "count":
            v = int(F.rounded(v, -int(max(0, math.floor(math.log10(v)) - 1))))   # two significant digits
            return min(max(v, int(math.ceil(lo))), int(hi))
        return F.rounded(v, F.report_decimals(v, 2))
