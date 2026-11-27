"""Fill: true background facts until each paper has enough planned content for its length (docs/length.md).

add(world, data, seed) returns a new world. It runs after distract.add and before studies.add. A paper gets a length
in pages: the largest `pages` of the questions it serves, else defaults.pages; with no pages set it is left as is.

Budget. pages x words_per_page body words (lengths.budget), split into sections by the real CS shares. The sections
that code can fill with facts are related work (citations), experimental setup (entity fields), results (result
rows) and discussion (comparisons). The real method share (about half a real paper) cannot be filled with facts this
world has, so it moves to those sections by MOVED (most to the discussion of the paper's own results and to results). Free sections (introduction,
limitations, conclusion) stay free text. The words the fillable sections need, times MARKED_SHARE, divided by the
words one fact takes (WORDS), is the number of facts per kind each paper should have.

Facts added, all role "background", questions []:
- results in the paper's study made for no question (created when missing): every combination of the paper's own
  approaches, settings and measures first, then other entities of the world; each one through distract's guard
  (every answer recomputed; never matching any question's filter), so no answer changes;
- comparisons: two results of one study, same measure and setting, differing in one entity (change = a/b - 1, in %);
- citations: a result of a paper of the same or an earlier year, stance neutral (the cited paper joins `cites`);
- setup facts: a field value of an entity the paper's results name, once per paper.
Caps (MAX) keep a paper from turning into one long table.
"""
from __future__ import annotations

import copy
import itertools
import math
from typing import Any

from paperbuilder import facts as F
from paperbuilder import formats, lengths
from paperbuilder.distract import Builder, uses
from paperbuilder.schema import NUMERIC

MARKED_SHARE = 0.75        # of a fillable section's words: inside planned facts (the rest connects them)
WORDS = {"result": 14, "comparison": 24, "citation": 24, "setup": 16}   # words per fact (table rows are short)
FILLABLE = {"related_work": "citation", "experimental_setup": "setup", "results": "result", "discussion": "comparison"}
MAX = {"result": 64, "comparison": 32, "citation": 40, "setup": 12}     # added per paper, at most
# where the real method share goes: discussion of the paper's own results first (comparisons), then result rows
MOVED = {"discussion": 0.35, "results": 0.30, "related_work": 0.25, "experimental_setup": 0.10}


def pages_of(world: dict[str, Any], data: dict[str, Any], pid: str) -> float | None:
    per_q = {str(q.get("id")): q.get("pages") for q in data.get("questions", []) if isinstance(q, dict)}
    asked = [per_q[q] for q in world["papers"][pid].get("questions", []) if per_q.get(q)]
    return max(asked) if asked else (data.get("defaults") or {}).get("pages")


def wanted(pages: float, t: dict[str, Any] | None = None, words_per_page: int | None = None) -> dict[str, int]:
    """Facts per kind a paper of `pages` pages should hold."""
    t = t or lengths.targets()
    b = lengths.budget(pages, t, words_per_page)
    return {k: math.ceil((b[s] + b["method"] * MOVED[s]) * MARKED_SHARE / WORDS[k]) for s, k in FILLABLE.items()}


class _Filler(Builder):
    def have(self, pid: str) -> dict[str, int]:
        out = dict.fromkeys(WORDS, 0)
        for f in self.w["facts"]:
            if f["kind"] == "result" and self.w["studies"][f["study"]]["paper"] == pid:
                out["result"] += 1
            elif f["kind"] == "comparison" and self._paper(f) == pid:
                out["comparison"] += 1
            elif f["kind"] == "citation" and f["paper"] == pid:
                out["citation"] += 1
            elif f["kind"] == "setup" and f.get("paper") == pid:
                out["setup"] += 1
        return out

    def _paper(self, f: dict[str, Any]) -> str:
        r = next(x for x in self.w["facts"] if x["id"] == f["results"][0])
        return self.w["studies"][r["study"]]["paper"]

    def own_results(self, pid: str) -> list[dict[str, Any]]:
        sids = set(self.w["papers"][pid]["studies"])
        return [f for f in self.w["facts"] if f["kind"] == "result" and f["study"] in sids]

    # ---- results
    def results(self, pid: str, n: int) -> None:
        rng = self.rng("fill-results", pid)
        own = self.own_results(pid)
        kinds = list(self.ctx.schema.result_about)
        mine = {k: list(dict.fromkeys(str(r["about"][k]) for r in own if k in r["about"])) for k in kinds}
        pool = {k: mine[k] + [e for e in self.pool(k) if e not in mine[k]] for k in kinds}
        measures = list(dict.fromkeys([str(r["measure"]) for r in own] + self.measures()))
        combos = []
        for m in measures:
            for vals in itertools.product(*(pool[k][:4] for k in kinds)):
                own_score = sum(v in mine[k] for k, v in zip(kinds, vals)) + (m in [r["measure"] for r in own])
                combos.append((-own_score, rng.random(), m, vals))
        combos.sort()
        sid, study = self.free_study(pid, rng)
        added = tries = 0
        for _, _, m, vals in combos:
            if added >= n or tries > n * 6:
                break
            tries += 1
            about = dict(zip(kinds, vals))
            entities = [self.entity(k, e) for k, e in about.items()] + [self.entity(self.mk, m)]
            value, spread = self.number(rng, m)
            fact = {"id": self.fid(), "kind": "result", "role": "background", "questions": [], "study": sid,
                    "about": about, "measure": m, "value": value, "spread": spread,
                    "unit": str(self.measure_fields(m).get("unit", "")), "without": None}
            if self.offer(fact, study, entities,
                          keep=lambda r: not any(uses(self.sol, r, q, self.mk) for q in self.data["questions"])):
                added += 1
                study = None                     # created with the first kept result

    # ---- comparisons
    def comparisons(self, pid: str, n: int) -> None:
        rng = self.rng("fill-cmp", pid)
        done = {tuple(f["results"]) for f in self.w["facts"] if f["kind"] == "comparison"}
        pairs = []
        for a, b in itertools.permutations(self.own_results(pid), 2):
            diff = [k for k in a["about"] if a["about"][k] != b["about"].get(k)]
            if (a["study"] == b["study"] and a["measure"] == b["measure"] and len(diff) == 1
                    and a.get("without") == b.get("without") and b["value"] and (a["id"], b["id"]) not in done
                    and (b["id"], a["id"]) not in done):
                pairs.append((rng.random(), a, b))
        pairs.sort(key=lambda x: x[0])
        used: set[str] = set()
        for _, a, b in pairs:
            if n <= 0:
                break
            if a["id"] in used or b["id"] in used:
                continue
            dec = 1
            fact = {"id": self.fid(), "kind": "comparison", "role": "background", "questions": [],
                    "results": [a["id"], b["id"]],
                    "change": {"value": F.rounded((a["value"] / b["value"] - 1) * 100, dec), "unit": "%"}}
            if self.offer(fact):
                used |= {a["id"], b["id"]}
                n -= 1

    # ---- citations
    def citations(self, pid: str, n: int) -> None:
        p = self.w["papers"][pid]
        rng = self.rng("fill-cite", pid)
        stated = {f.get("result") for f in self.w["facts"] if f["kind"] == "citation" and f["paper"] == pid}
        cands = []
        for qid, q in self.w["papers"].items():
            if qid == pid or q["year"] > p["year"]:
                continue
            for r in self.own_results(qid):
                if r["id"] not in stated:
                    cands.append((-(qid in p["cites"]), rng.random(), qid, r["id"]))
        cands.sort()
        for _, _, qid, rid in cands[:n]:
            fact = {"id": self.fid(), "kind": "citation", "role": "background", "questions": [], "paper": pid,
                    "cites": qid, "result": rid, "stance": "neutral"}
            if self.offer(fact) and qid not in p["cites"]:
                p["cites"].append(qid)

    # ---- setup facts
    def setups(self, pid: str, n: int) -> None:
        named = []
        for r in self.own_results(pid):
            named += [str(v) for v in r["about"].values()]
        stated = {(f["entity"], f["field"]) for f in self.w["facts"] if f["kind"] == "setup"
                  and (f.get("paper") == pid or "paper" not in f)}
        for eid in dict.fromkeys(named):
            e = self.w["entities"].get(eid)
            if e is None:
                continue
            for fname, spec in self.ctx.kinds.get(e["kind"], {}).items():
                if n <= 0:
                    return
                if (eid, fname) in stated or not (spec.type in NUMERIC or spec.type == "choice"):
                    continue
                rng = self.rng("fill-setup", pid, eid, fname)
                fields = e["fields"]
                value = fields[fname] if fname in fields else self.field_value(rng, spec)
                fact = {"id": self.fid(), "kind": "setup", "role": "background", "questions": [], "entity": eid,
                        "field": fname, "value": value, "paper": pid}
                if self.offer(fact, field_set=None if fname in fields else (eid, fname, value)):
                    n -= 1


def add(world: dict[str, Any], data: dict[str, Any], seed: int) -> dict[str, Any]:
    pages = {pid: pages_of(world, data, pid) for pid in world["papers"]}
    if not any(pages.values()):
        return world
    t = lengths.targets()
    wpp = (data.get("defaults") or {}).get("words_per_page")
    b = _Filler(copy.deepcopy(world), data, seed)
    order = sorted(world["papers"], key=lambda p: (world["papers"][p]["year"], int(p[1:])))
    for pid in order:
        if not pages[pid]:
            continue
        want, have = wanted(pages[pid], t, wpp), b.have(pid)
        need = {k: min(MAX[k], max(0, want[k] - have[k])) for k in want}
        b.results(pid, need["result"])
        b.setups(pid, need["setup"])
    for pid in order:                     # after all results exist: comparisons and citations of them
        if not pages[pid]:
            continue
        want, have = wanted(pages[pid], t, wpp), b.have(pid)
        b.comparisons(pid, min(MAX["comparison"], max(0, want["comparison"] - have["comparison"])))
        b.citations(pid, min(MAX["citation"], max(0, want["citation"] - have["citation"])))
    errs, bad = formats.validate(b.w, "world"), formats.recheck(b.w, data)
    if errs or bad:
        raise AssertionError(f"fill broke the world: {errs[:5]} {bad}")
    return b.w

