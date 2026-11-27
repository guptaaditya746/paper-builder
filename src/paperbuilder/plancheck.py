"""Plan check: do the plans (one per paper) place every fact where it may go? Code only; rules in docs/plan.md.

check(world, plans, data) returns lint-style problems (level, where, message, fix). Errors stop the build; the
difficulty mix is only a warning. The other rules run only when every plan follows plan.schema.json, because they
read its fields.

What "a paper states the final answer" means (evidence-level questions):
- the op recomputed from that paper's placed results alone gives the whole given answer (compare: the counts of
  improving / no-effect / worsening studies and the pooled change, so the paper holds every study of the question;
  best: the item and its margin over the second, so the paper holds both the item and the second);
- ops without a recompute yet (trend, list, count, conflict): the paper holds every evidence fact of the question;
- compare: an author claim for the question giving `studies` or `pooled_change`, or a placed comparison fact of two
  of the question's results whose change equals the given pooled change;
- best: an author claim for the question naming the answer's item as the best over everything known (over: all).
"""
from __future__ import annotations

import copy
from collections import defaultdict
from typing import Any

from paperbuilder import facts as F
from paperbuilder import formats, lint, ops
from paperbuilder.lint import Problem
from paperbuilder.solve import SolveCtx

SECTIONS = ("abstract", "introduction", "related_work", "method", "experimental_setup", "results", "ablation",
            "discussion", "limitations", "conclusion")
LEVELS = lint.DIFFICULTY
LEVEL_SLACK = 0.10       # level mix: allowed gap per level is max(1 fact, 10% of the question's facts)


class _Out:
    def __init__(self) -> None:
        self.problems: list[Problem] = []

    def error(self, where: str, message: str, fix: str = "") -> None:
        self.problems.append(Problem("error", where, message, fix))

    def warn(self, where: str, message: str, fix: str = "") -> None:
        self.problems.append(Problem("warning", where, message, fix))


def check(world: dict[str, Any], plans: list[dict[str, Any]], data: dict[str, Any]) -> list[Problem]:
    out = _Out()
    for i, p in enumerate(plans):
        name = p.get("paper", i) if isinstance(p, dict) else i
        for e in formats.validate(p, "plan"):
            out.error(f"plans › {name}", f"does not follow plan.schema.json: {e}",
                      "see docs/plan.md for the plan format")
    if out.problems:
        return out.problems
    _Checker(world, plans, data, out).run()
    return out.problems


def paper_of(world: dict[str, Any], fact: dict[str, Any]) -> str | None:
    """The only paper a fact may be placed in, or None when any paper may state it (setup facts)."""
    kind = fact["kind"]
    if kind == "result":
        st = world["studies"].get(fact["study"])
        return st and st["paper"]
    if kind == "comparison":
        r = next((f for f in world["facts"] if f["id"] == fact["results"][0]), None)
        return r and paper_of(world, r)
    if kind in ("citation", "author_claim"):
        return fact["paper"]
    return None


class _Checker:
    def __init__(self, world: dict[str, Any], plans: list[dict[str, Any]], data: dict[str, Any], out: _Out) -> None:
        self.w, self.plans, self.data, self.out = world, plans, data, out
        self.facts = {f["id"]: f for f in world["facts"]}
        self.qs = {q["id"]: q for q in world["questions"]}
        self.input_qs = {str(q["id"]): q for q in data.get("questions", []) if isinstance(q, dict)}
        _, ctx = lint.check(data)
        self.ctx = ctx
        self.sc = SolveCtx(ctx, int(data.get("seed", 0)))
        self.sol = formats.solution_from_world(world)
        # filled by _placements: fact id -> [(paper, section, paragraph id, placement)]
        self.placed: dict[str, list[tuple[str, str, str, dict[str, Any]]]] = defaultdict(list)
        self.claims: dict[str, list[dict[str, Any]]] = defaultdict(list)     # paper -> claims (plan + world facts)

    def run(self) -> None:
        good = self._papers()
        for p in good:
            self._structure(p)
            self._placements(p)
        self._once()
        self._tables()
        self._claims()
        self._overclaim_counts()
        self._evidence_level()
        self._levels()

    # ---------------------------------------------------------------- papers and structure
    def _papers(self) -> list[dict[str, Any]]:
        seen: set[str] = set()
        good = []
        for p in self.plans:
            pid = p["paper"]
            if pid not in self.w["papers"]:
                self.out.error(f"plans › {pid}", f"{pid} is not a paper of the world",
                               f"plan only the world's papers: {', '.join(self.w['papers'])}")
            elif pid in seen:
                self.out.error(f"plans › {pid}", f"{pid} has more than one plan", "keep one plan per paper")
            else:
                seen.add(pid)
                good.append(p)
        for pid in self.w["papers"]:
            if pid not in seen:
                self.out.error(f"plans › {pid}", f"paper {pid} has no plan", "add one plan for every paper")
        return good

    def _structure(self, p: dict[str, Any]) -> None:
        pid = p["paper"]
        names = [s["name"] for s in p["sections"]]
        if len(set(names)) != len(names):
            self.out.error(f"plans › {pid} › sections", "a section appears twice",
                           "merge its paragraphs into one section")
        elif names != sorted(names, key=SECTIONS.index):
            self.out.error(f"plans › {pid} › sections", f"sections are out of order: {', '.join(names)}",
                           f"keep the order {', '.join(SECTIONS)}")
        pids = [g["id"] for s in p["sections"] for g in s["paragraphs"]]
        for d in sorted({x for x in pids if pids.count(x) > 1}):
            self.out.error(f"plans › {pid} › {d}", f"paragraph id {d} is used twice", "give each paragraph its own id")
        cids = [c["id"] for c in p["author_claims"]]
        for d in sorted({x for x in cids if cids.count(x) > 1}):
            self.out.error(f"plans › {pid} › author_claims › {d}", f"claim id {d} is used twice",
                           "give each claim its own id")
        for c in p["author_claims"]:
            for g in c["paragraphs"]:
                if g not in pids:
                    self.out.error(f"plans › {pid} › author_claims › {c['id']}", f"paragraph {g} is not in this plan",
                                   f"use one of: {', '.join(pids)}")

    def _placements(self, p: dict[str, Any]) -> None:
        pid = p["paper"]
        for s in p["sections"]:
            for g in s["paragraphs"]:
                for pl in g["placements"]:
                    where = f"plans › {pid} › {s['name']} › {g['id']} › {pl['fact']}"
                    f = self.facts.get(pl["fact"])
                    if f is None:
                        self.out.error(where, f"{pl['fact']} is not a fact of the world",
                                       lint.did_you_mean(pl["fact"], self.facts) or "use fact ids from world.json")
                        continue
                    for q in pl["questions"]:
                        if q not in self.qs:
                            self.out.error(where, f"{q} is not a question of the world",
                                           f"use one of: {', '.join(self.qs)}")
                    if sorted(pl["questions"]) != sorted(f["questions"]):
                        self.out.error(where, f"lists questions {pl['questions']}, but the fact serves "
                                       f"{f['questions']}", "copy the fact's questions from world.json")
                    home = paper_of(self.w, f)
                    if home is not None and home != pid:
                        self.out.error(where, f"{f['id']} ({f['kind']}) belongs to paper {home}, not {pid}",
                                       f"place it in {home}")
                    self.placed[f["id"]].append((pid, s["name"], g["id"], pl))
        for c in p["author_claims"]:
            self.claims[pid].append({"where": f"plans › {pid} › author_claims › {c['id']}", **c})

    # ---------------------------------------------------------------- exactly once, distributed
    def _once(self) -> None:
        for fid, f in self.facts.items():
            pls = self.placed.get(fid, [])
            where = f"facts › {fid}"
            dist = [x for x in pls if x[3]["level"] == "distributed"]
            if dist:
                self._distributed(fid, pls, dist)
            elif f["role"] == "evidence" and not pls:
                self.out.error(where, f"evidence fact {fid} (for {', '.join(f['questions'])}) is placed nowhere",
                               f"place it once, in {paper_of(self.w, f) or 'one paper'}")
            elif len(pls) > 1:
                at = "; ".join(f"{p} › {g}" for p, _, g, _ in pls)
                self.out.error(where, f"{fid} is placed {len(pls)} times ({at})", "place it exactly once")
            if f["kind"] == "author_claim" and pls and f["role"] == "evidence":
                for q in f["questions"]:
                    self.claims[pls[0][0]].append({"where": where, "id": fid, "question": q,
                                                   "statement": f["statement"], "overclaims": f["overclaims"]})

    def _distributed(self, fid: str, pls: list, dist: list) -> None:
        where = f"facts › {fid}"
        if len(dist) != len(pls) or len(pls) != 2:
            self.out.error(where, f"a distributed fact needs exactly two placements, both distributed; {fid} has "
                           f"{len(pls)} placement(s), {len(dist)} distributed", "give it part 1 and part 2, once each")
            return
        (p1, s1, _, a), (p2, s2, _, b) = pls
        if {a["part"], b["part"]} != {1, 2}:
            self.out.error(where, f"the two parts of {fid} are both part {a['part']}", "number them 1 and 2")
        if p1 != p2:
            self.out.error(where, f"the two parts of {fid} are in different papers ({p1}, {p2})",
                           "put both parts in the same paper")
        elif s1 == s2:
            self.out.error(where, f"both parts of {fid} are in the section {s1}",
                           "move one part to another section of the paper")

    # ---------------------------------------------------------------- tables
    def _tables(self) -> None:
        rows: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = defaultdict(list)
        for fid, pls in self.placed.items():
            f = self.facts[fid]
            for paper, _, g, pl in pls:
                if pl["form"] != "table":
                    continue
                if f["kind"] != "result":
                    self.out.error(f"plans › {paper} › {g} › {fid}", f"{fid} is a {f['kind']} fact; only result "
                                   "facts go in tables", "set form: sentence")
                    continue
                rows[(paper, pl["table"])].append((g, f))
        for (paper, t), rs in rows.items():
            where = f"plans › {paper} › {t}"
            studies = sorted({f["study"] for _, f in rs})
            if len(studies) > 1:
                self.out.error(where, f"table {t} mixes results of studies {', '.join(studies)}",
                               "use one table per study")
            paras = sorted({g for g, _ in rs})
            if len(paras) > 1:
                self.out.error(where, f"the rows of table {t} are split over paragraphs {', '.join(paras)}",
                               "put all rows of a table in one paragraph")

    # ---------------------------------------------------------------- author claims
    def _sub(self, paper: str) -> F.Solution:
        """The world's solution with only the results placed in this paper."""
        ids = {fid for fid, pls in self.placed.items() if any(p == paper for p, *_ in pls)}
        sub = copy.copy(self.sol)
        sub.results = [r for r in self.sol.results if r.id in ids]
        return sub

    def _recompute(self, q: dict[str, Any], sol: F.Solution) -> dict[str, Any] | None:
        try:
            return ops.registry()[q["answer"]["op"]].recompute(self.sc, q, sol)
        except F.NotYet:
            return None

    def _claims(self) -> None:
        for paper, cs in self.claims.items():
            for c in cs:
                q = self.qs.get(c["question"])
                if q is None:
                    self.out.error(c["where"], f"{c['question']} is not a question of the world",
                                   f"use one of: {', '.join(self.qs)}")
                    continue
                op = q["answer"]["op"]
                st = c["statement"]
                if not isinstance(st, dict) or st.get("op") != op or op not in ("compare", "best"):
                    self.out.error(c["where"], f"the claim's statement must be a {op} statement, and claims are "
                                   "made only for compare and best questions", "match the statement's op to the "
                                   "question, or drop the claim")
                    continue
                if paper not in q["papers"]:
                    self.out.error(c["where"], f"{paper} is not one of {q['id']}'s papers ({', '.join(q['papers'])})",
                                   "make claims only in the question's papers")
                    continue
                if op == "compare":
                    self._compare_claim(paper, q, c)
                else:
                    self._best_claim(paper, q, c)

    def _verdict(self, c: dict[str, Any], supported: bool, overstates: bool, own: str) -> None:
        if c["overclaims"] and not overstates:
            self.out.error(c["where"], f"marked as an overclaim, but it does not overstate the paper's own numbers "
                           f"({own})", "state more than the numbers show, or set overclaims: false")
        elif not c["overclaims"] and not supported:
            self.out.error(c["where"], f"says more or other than the paper's own numbers show ({own})",
                           "make it match the numbers, or set overclaims: true if that is intended")

    def _compare_claim(self, paper: str, q: dict[str, Any], c: dict[str, Any]) -> None:
        st = c["statement"]
        got = self._recompute(q, self._sub(paper)) or {}
        own = got.get("direction")
        d = st.get("direction")
        self._verdict(c, own == d, own != d and d != "no_effect",
                      f"its own studies show {own}" if own else "it reports no numbers for this question")
        self._claim_numbers(q, c)

    def _claim_numbers(self, q: dict[str, Any], c: dict[str, Any]) -> None:
        """A compare claim's study counts and pooled change: claimed = the question's true answer + gap. Only an
        overclaim may have a gap, and its gap must overstate (more improving studies, a pooled change further
        toward the better side)."""
        st, ans = c["statement"], q["answer"]
        gap = c.get("gap") or {}
        gs = {k: int((gap.get("studies") or {}).get(k, 0)) for k in ops.DIRECTIONS}
        gp = float(gap.get("pooled_change", 0))
        if (any(gs.values()) or gp) and not c["overclaims"]:
            self.out.error(c["where"], f"has a gap {gap} but is not an overclaim; a truthful claim gives the true "
                           "numbers", "remove the gap, or set overclaims: true")
            return
        if sum(gs.values()):
            self.out.error(c["where"], f"its study-count gap {gs} does not add up to 0", "move studies between "
                           "outcomes only")
        if gap.get("studies") and "studies" not in st or "pooled_change" in gap and "pooled_change" not in st:
            self.out.error(c["where"], f"has a gap for numbers the statement does not give ({gap})",
                           "give the numbers in the statement, or drop their gap")
        if "studies" in st:
            want = {k: int(ans["studies"].get(k, 0)) + gs[k] for k in ops.DIRECTIONS}
            if {k: int(st["studies"].get(k, 0)) for k in ops.DIRECTIONS} != want:
                self.out.error(c["where"], f"gives study counts {st['studies']}, but the world's counts plus the gap "
                               f"are {want}", "use the question's study counts (plus the gap for an overclaim)")
            if gs["improves"] < 0:
                self.out.error(c["where"], f"its study-count gap {gs} claims fewer improving studies; an overclaim "
                               "claims more", "move studies toward improves")
        if "pooled_change" in st:
            want_p = float(ans["pooled_change"]["value"]) + gp
            if not ops.same_number(st["pooled_change"]["value"], want_p):
                self.out.error(c["where"], f"gives a pooled change of {st['pooled_change']['value']}%, but the "
                               f"world's {ans['pooled_change']['value']}% plus the gap is {want_p:g}%",
                               "use the question's pooled change (plus the gap for an overclaim)")
            better = self._better(q)
            if gp and better and (gp > 0) != (better == "higher"):
                self.out.error(c["where"], f"its pooled-change gap {gp:+g} points toward the worse side for a "
                               f"measure where {better} is better; an overclaim overstates", "flip the gap's sign")

    def _better(self, q: dict[str, Any]) -> str | None:
        mk = self.w["schema"]["measure_kind"]
        e = self.w["entities"].get(str(q["about"].get(mk)))
        return (e or {}).get("fields", {}).get("better")

    def _best_claim(self, paper: str, q: dict[str, Any], c: dict[str, Any]) -> None:
        st = c["statement"]
        among = q["answer"]["among"]
        known = {e["name"] for e in self.w["entities"].values() if e["kind"] == among}
        if st["item"] not in known:
            self.out.error(c["where"], f"{st['item']} is not a named {among} of the world",
                           lint.did_you_mean(st["item"], known) or f"use one of: {', '.join(sorted(known))}")
            return
        sol = self._sub(paper) if st["over"] == "own" else self.sol
        best = (self._recompute(q, sol) or {}).get("item")
        scope = "its own results" if st["over"] == "own" else "all results of the world"
        own = f"the best in {scope} is {best}" if best else f"{scope} rank fewer than two items"
        ok = best == st["item"]
        self._verdict(c, ok, not ok, own)

    def _overclaim_counts(self) -> None:
        for qid, q in self.qs.items():
            want = int(q.get("overclaiming_papers") or 0)
            got = sorted({p for p, cs in self.claims.items() for c in cs if c["question"] == qid and c["overclaims"]})
            if len(got) != want:
                self.out.error(f"questions › {qid}", f"{len(got)} paper(s) overclaim on {qid} "
                               f"({', '.join(got) or 'none'}), but overclaiming_papers is {want}",
                               f"give exactly {want} of {', '.join(q['papers'])} a claim with overclaims: true")

    # ---------------------------------------------------------------- evidence level
    def _evidence_level(self) -> None:
        papers = sorted({p for pls in self.placed.values() for p, *_ in pls} | set(self.claims))
        for qid, q in self.qs.items():
            if q.get("evidence_level") is not True:
                continue
            for p in papers:
                why = self._states_answer(p, q)
                if why:
                    self.out.error(f"questions › {qid} › {p}", f"{qid} needs evidence from several papers, but {p} "
                                   f"states its final answer alone: {why}",
                                   "move some of these facts to other papers, or drop the summarising claim")

    def _states_answer(self, paper: str, q: dict[str, Any]) -> str:
        """Every way this paper states q's final answer, joined in words; empty when it does not."""
        ans, qid = q["answer"], q["id"]
        why = []
        got = self._recompute(q, self._sub(paper))
        if got is None:
            if q["facts"] and all(any(x[0] == paper for x in self.placed.get(f, [])) for f in q["facts"]):
                why.append("it holds every evidence fact of the question")
        elif not ops.registry()[ans["op"]].differences(ans, got):
            why.append("its own results give the whole answer")
        for c in self.claims.get(paper, []):
            if c["question"] != qid or not isinstance(c["statement"], dict):
                continue
            st = c["statement"]
            if ans["op"] == "compare" and ("studies" in st or "pooled_change" in st):
                why.append(f"claim {c['id']} sums up all studies")
            if ans["op"] == "best" and st.get("over") == "all" and st.get("item") == str(ans["item"]):
                why.append(f"claim {c['id']} names {ans['item']} as the best known")
        if ans["op"] == "compare":
            for fid, pls in self.placed.items():
                f = self.facts[fid]
                if (f["kind"] == "comparison" and any(p == paper for p, *_ in pls)
                        and set(f["results"]) <= set(q["facts"])
                        and ops.same_number(ans["pooled_change"]["value"], f["change"]["value"])):
                    why.append(f"comparison {fid} gives the pooled change")
        return "; ".join(why)

    # ---------------------------------------------------------------- difficulty mix
    def _levels(self) -> None:
        for qid, q in self.qs.items():
            mix = self.input_qs.get(qid, {}).get("difficulty") or self.ctx.defaults["difficulty"]
            levels = [self.placed[f][0][3]["level"] for f in q["facts"] if self.placed.get(f)]
            n = len(levels)
            if not n:
                continue
            slack = max(1.0, LEVEL_SLACK * n)
            for lv in LEVELS:
                want, got = float(mix.get(lv, 0)) * n, levels.count(lv)
                if abs(got - want) > slack:
                    self.out.warn(f"questions › {qid} › difficulty › {lv}",
                                  f"{got} of {n} evidence facts are {lv}; the mix asks for about {want:g} "
                                  f"(allowed: {max(0.0, want - slack):g} to {want + slack:g})",
                                  f"{'raise' if got < want else 'lower'} the number of {lv} placements")
