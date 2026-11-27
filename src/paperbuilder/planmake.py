"""Plan maker (step 4): one plan per paper of world.json, made by code. The choices are explained in docs/planmake.md.

make(world, data, seed) returns the plans; plancheck.check(world, plans, data) gives no errors for them, or make
raises ValueError with the reason and a fix. Same world, input and seed give the same plans.

Order of work:
  1 home     every fact gets its paper (results: their study's paper; citations, author claims: their own paper;
             setup facts: a paper whose results use the entity) and its natural section.
  2 claims   author claims for compare and best questions, with exactly overclaiming_papers overclaims.
  3 levels   difficulty levels per evidence fact, to meet each question's mix (levels a fact may take: ALLOWED).
  4 tables   result tables: one study's results in one section, TABLE_AT or more rows (3 rows: half the time).
  5 layout   sections in the fixed order, paragraphs of at most MAX_SENTENCES sentences or one table.
  6 check    plancheck must give no errors; otherwise ValueError (the world itself makes a rule impossible).
"""
from __future__ import annotations

import copy
import json
import math
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

from paperbuilder import facts as F
from paperbuilder import fill, formats, lengths, lint, ops, plancheck
from paperbuilder.schema import read_yaml
from paperbuilder.solve import SolveCtx

MAX_SENTENCES = 4        # sentence placements per paragraph (the writer writes one paragraph per model call)
MAX_ROWS = 8             # rows per table; a study with more rows gets several tables, each in its own paragraph
MIN_ROWS = 3             # fewer rows than this stay sentences
TABLE_AT = 4             # one study's results in one section: from 4 rows always a table, with 3 rows half the time
INTRO_CITE_SHARE = 0.25  # share of a paper's citations stated in the introduction (the rest: related work)
LIMITATIONS_SHARE = 0.5  # papers with studies that get a (connecting-text) limitations section
ABSTRACT_SHARE = 0.5     # truthful claims also stated in the abstract (overclaims always are)
LEVELS = lint.DIFFICULTY
PREFIX = {"abstract": "abs", "introduction": "intro", "related_work": "rw", "method": "method",
          "experimental_setup": "setup", "results": "res", "ablation": "abl", "discussion": "disc", "limitations": "lim",
          "conclusion": "concl"}
PART1 = {"results": "experimental_setup", "ablation": "method", "experimental_setup": "method",
         "method": "introduction", "related_work": "introduction", "discussion": "results"}     # distributed: where part 1 goes


def make(world: dict[str, Any], data: dict[str, Any], seed: int) -> list[dict[str, Any]]:
    """One plan per paper of the world, in the world's paper order."""
    return _Maker(world, data, seed).run()


def make_file(world_path: str | Path, input_path: str | Path, out_path: str | Path, seed: int) -> Path:
    """Read world.json and the input YAML, write the plans (a JSON list) to out_path and return it."""
    world = json.loads(Path(world_path).read_text(encoding="utf-8"))
    data = read_yaml(Path(input_path).read_text(encoding="utf-8"))
    plans = make(world, data, seed)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(plans, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return out


def targets(mix: dict[str, Any], n: int, rng: random.Random) -> dict[str, int]:
    """Whole fact counts per level for n facts: share x n, rounded by largest remainder (ties by rng)."""
    raw = {lv: float(mix.get(lv, 0)) * n for lv in LEVELS}
    total = sum(raw.values())
    if total > 0:
        raw = {lv: v * n / total for lv, v in raw.items()}      # shares that do not sum to 1 are scaled
    out = {lv: math.floor(v) for lv, v in raw.items()}
    order = sorted(LEVELS, key=lambda lv: (-(raw[lv] - out[lv]), rng.random()))
    for lv in order[:n - sum(out.values())]:
        out[lv] += 1
    return out


def _chunks(xs: list[Any], size: int) -> list[list[Any]]:
    """xs in ceil(len/size) runs of near-equal length, order kept."""
    if not xs:
        return []
    k = math.ceil(len(xs) / size)
    base, extra = divmod(len(xs), k)
    out, i = [], 0
    for j in range(k):
        n = base + (j < extra)
        out.append(xs[i:i + n])
        i += n
    return out


class _Maker:
    def __init__(self, world: dict[str, Any], data: dict[str, Any], seed: int) -> None:
        self.w, self.data, self.seed = world, data, seed
        self.facts = {f["id"]: f for f in world["facts"]}
        self.qs = {q["id"]: q for q in world["questions"]}
        self.input_qs = {str(q["id"]): q for q in data.get("questions", []) if isinstance(q, dict)}
        _, self.ctx = lint.check(data)
        self.sc = SolveCtx(self.ctx, int(data.get("seed", 0)))
        self.sol = formats.solution_from_world(world)
        self.home: dict[str, str] = {}             # fact id -> paper
        self.section: dict[str, str] = {}          # fact id -> section of the (part 2) placement
        self.level: dict[str, str] = {}
        self.claims: dict[str, list[dict[str, Any]]] = defaultdict(list)   # paper -> claims (no ids yet)
        self.overclaimers: dict[str, set[str]] = defaultdict(set)          # question -> papers
        self.pages = {pid: fill.pages_of(world, data, pid) for pid in world["papers"]}
        self.lt = lengths.targets() if any(self.pages.values()) else None

    def rng(self, *tag: Any) -> random.Random:
        return random.Random(":".join(str(t) for t in (self.seed, "planmake", *tag)))

    # ------------------------------------------------------------------------------------------ run
    def run(self) -> list[dict[str, Any]]:
        self._homes()
        self._claims()
        self._levels()
        tables = self._tables()
        plans = [self._plan(pid, tables) for pid in self.w["papers"]]
        errs = [p for p in plancheck.check(self.w, plans, self.data) if p.level == "error"]
        if errs:
            raise ValueError("the plan step cannot make plans that pass the plan check for this world; the world "
                             "itself breaks these rules (moving facts between paragraphs cannot fix them):\n"
                             + "\n".join(str(p) for p in errs)
                             + "\nfix: change the input so the world step makes a different world (for example "
                             "more papers per question, or evidence_level: false)")
        return plans

    # ------------------------------------------------------------------------------------------ 1 home
    def _subject_kinds(self) -> set[str]:
        """The kind a paper's method is about (the first result kind, e.g. approach) and kinds that point to it
        (e.g. component: part_of approach). Setup facts about these go in the method section."""
        sch = self.w["schema"]
        first = (sch.get("result_about") or [None])[0]
        out = {first} if first else set()
        for kind, fields in sch.get("kinds", {}).items():
            if any(isinstance(fd, dict) and fd.get("ref") == first for fd in fields.values()):
                out.add(kind)
        return out

    def _ablation_results(self) -> set[str]:
        """Results that go in the ablation section: those with `without`, and the full-approach result they are
        compared with (same study and setting, no `without`)."""
        out: set[str] = set()
        res = [f for f in self.w["facts"] if f["kind"] == "result"]
        for a in res:
            if a.get("without") is None:
                continue
            out.add(a["id"])
            for b in res:
                if (b["study"] == a["study"] and b.get("without") is None and b["about"] == a["about"]
                        and b["measure"] == a["measure"]):
                    out.add(b["id"])
        return out

    def _skip(self, f: dict[str, Any]) -> bool:
        """Distractor and background facts may stay out. A comparison that gives the pooled change of an
        evidence-level compare question would state its answer in one paper (rule 9), so it stays out."""
        if f["role"] == "evidence" or f["kind"] != "comparison":
            return False
        for q in self.qs.values():
            ans = q["answer"]
            if (q.get("evidence_level") is True and ans["op"] == "compare" and set(f["results"]) <= set(q["facts"])
                    and ops.same_number(ans["pooled_change"]["value"], f["change"]["value"])):
                return True
        return False

    def _homes(self) -> None:
        subject = self._subject_kinds()
        abl = self._ablation_results()
        users: dict[str, set[str]] = defaultdict(set)     # entity id -> papers whose results name it
        for f in self.w["facts"]:
            if f["kind"] == "result":
                p = self.w["studies"][f["study"]]["paper"]
                for e in [*f["about"].values(), f["measure"], f.get("without")]:
                    if e is not None:
                        users[str(e)].add(p)
        load: dict[str, int] = defaultdict(int)
        cite_rng = self.rng("cite")
        for f in self.w["facts"]:
            fid, kind = f["id"], f["kind"]
            if self._skip(f):
                continue
            if kind == "result":
                self.home[fid] = self.w["studies"][f["study"]]["paper"]
                self.section[fid] = "ablation" if fid in abl else "results"
            elif kind == "comparison":
                r0 = self.facts[f["results"][0]]
                self.home[fid] = self.w["studies"][r0["study"]]["paper"]
                self.section[fid] = ("discussion" if f["role"] == "background" and self.pages.get(self.home[fid])
                                     else "ablation" if r0["id"] in abl else "results")
            elif kind == "citation":
                self.home[fid] = f["paper"]
                intro = f["role"] != "evidence" and cite_rng.random() < INTRO_CITE_SHARE
                self.section[fid] = "introduction" if intro else "related_work"
            elif kind == "author_claim":
                self.home[fid] = f["paper"]
                self.section[fid] = "conclusion"
            elif kind == "study":                           # how the study ran: the paper's experimental setup
                self.home[fid] = f["paper"]
                self.section[fid] = "experimental_setup"
            else:                                           # setup: a paper that uses the entity, least loaded
                ent = str(f["entity"])
                cands = sorted(users.get(ent) or self.w["papers"], key=self._pkey)
                low = min(load[p] for p in cands)
                p = f.get("paper") or self.rng("setup", fid).choice([c for c in cands if load[c] == low])
                load[p] += 1
                self.home[fid] = p
                kind_of = self.w["entities"].get(ent, {}).get("kind")
                self.section[fid] = "method" if kind_of in subject else "experimental_setup"

    # ------------------------------------------------------------------------------------------ length
    def _size(self, pid: str, sec: str) -> int:
        """Sentence placements per paragraph: MAX_SENTENCES, or from the real paragraph length of the section."""
        if not self.pages.get(pid):
            return MAX_SENTENCES
        return max(2, min(MAX_SENTENCES, round(lengths.paragraph_words(sec, self.lt) / 28)))

    def _words(self, sec: str, pls: list[Any]) -> int:
        """A paragraph's target length: about 24 words per stated fact plus connecting text; a table paragraph only
        introduces its table; a paragraph without facts takes the section's real median paragraph length."""
        if sec == "abstract":
            return int(self.lt["sections"]["abstract"]["words_median"])
        if pls and all(p is not None and p.get("form") == "table" for p in pls):
            return 45
        n = sum(1 for p in pls if p is None or p.get("form") != "table")
        return max(lengths.paragraph_words(sec, self.lt) if not n else 0, 24 * n + 20) if n else \
            lengths.paragraph_words(sec, self.lt)

    FREE_MAX = {"introduction": 3, "method": 2, "conclusion": 1}

    def _free(self, pid: str, sec: str, paras: list[list[dict[str, Any]]], claims: int) -> list[list[dict[str, Any]]]:
        """Connecting-text paragraphs (no facts) added at the start of the introduction, method and conclusion
        until the section reaches its share of the page budget, at most FREE_MAX of them."""
        if not self.pages.get(pid) or sec not in self.FREE_MAX:
            return paras
        goal = lengths.budget(self.pages[pid], self.lt, self.data.get("defaults", {}).get("words_per_page"))[sec]
        filled = [p for p in paras if p]
        have = sum(self._words(sec, p) for p in filled) + 24 * claims
        k = 0
        while have < goal and k < self.FREE_MAX[sec]:
            k += 1
            have += lengths.paragraph_words(sec, self.lt)
        k = max(k, 0 if filled else 1)              # a section keeps at least one paragraph
        return [[] for _ in range(k)] + filled

    def _pkey(self, pid: str) -> tuple[int, str]:
        return (int(pid[1:]) if pid[1:].isdigit() else 0, pid)

    # ------------------------------------------------------------------------------------------ 2 claims
    def _own(self, q: dict[str, Any], paper: str | None) -> dict[str, Any]:
        """q recomputed from the results of one paper (None: all results of the world)."""
        sol = self.sol
        if paper is not None:
            sol = copy.copy(self.sol)
            sol.results = [r for r in self.sol.results if self.home.get(r.id) == paper]
        return ops.registry()[q["answer"]["op"]].recompute(self.sc, q, sol)

    def _items(self, q: dict[str, Any], paper: str) -> list[str]:
        """Names of the ranked items of a best question in one paper's results."""
        sol = copy.copy(self.sol)
        sol.results = [r for r in self.sol.results if self.home.get(r.id) == paper]
        among = q["answer"]["among"]
        ids = {r.about[among] for r in ops.registry()["best"].matching(self.sc, q, sol) if among in r.about}
        return sorted(ops.name_of(self.sol, e) for e in ids)

    def _options(self, q: dict[str, Any], paper: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """(the truthful statement or None, [overstating statements]). Overstating means claiming more than the
        paper's numbers show: compare 'improves' on a no_effect or worsens study; best 'the best known' for the
        paper's own best item when another paper beats it. Naming a non-best item as the best of the paper's own
        table is not used: it misreads the paper's own table rather than overstating it."""
        ev = q.get("evidence_level") is True
        if q["answer"]["op"] == "compare":
            own = self._own(q, paper).get("direction")
            true = {"op": "compare", "direction": own} if own in ops.DIRECTIONS else None
            over = [] if own == "improves" else [{"op": "compare", "direction": "improves"}]
            return true, over
        own = self._own(q, paper).get("item")
        best = self._own(q, None).get("item")
        items = self._items(q, paper)
        true, over = None, []
        if own is not None:
            true = {"op": "best", "item": own, "over": "all" if own == best and not ev else "own"}
            if own != best:
                over.append({"op": "best", "item": own, "over": "all"})
        elif len(items) == 1:
            y = items[0]
            if y == best and not ev:
                true = {"op": "best", "item": y, "over": "all"}
            if y != best:
                over.append({"op": "best", "item": y, "over": "all"})
        return true, over

    def _claims(self) -> None:
        for qid, q in self.qs.items():
            op = q["answer"]["op"]
            if op not in ("compare", "best"):
                continue
            world_claims = {self.home[f["id"]]: bool(f["overclaims"]) for f in self.w["facts"]
                            if f["kind"] == "author_claim" and f["role"] == "evidence" and qid in f["questions"]}
            holders = sorted({self.home[fid] for fid in q["facts"]
                              if self.facts[fid]["kind"] == "result" and self.home.get(fid) in q["papers"]}
                             - set(world_claims), key=self._pkey)
            asked = int(q.get("overclaiming_papers") or 0)
            want = asked - sum(world_claims.values())
            opts = {p: self._options(q, p) for p in holders}
            forced = [p for p in holders if opts[p][0] is None]
            able = [p for p in holders if opts[p][1]]
            stuck = [p for p in forced if p not in able]
            if stuck:
                raise ValueError(f"{qid}: paper(s) {', '.join(stuck)} hold only one ranked item, the best known, and "
                                 f"{qid} is on evidence level, so no claim fits them (calling it the best known would "
                                 f"state the answer; calling it the best of their own results needs two items). Fix: "
                                 f"set evidence_level: false for {qid}, or give it more items per study.")
            if want < 0 or want > len(able) or len(forced) > want:
                raise ValueError(self._overclaim_message(q, asked, want, holders, opts, forced, able, world_claims))
            rng = self.rng("overclaim", qid)
            rest = [p for p in able if p not in forced]
            rng.shuffle(rest)
            chosen = set(forced + rest[:want - len(forced)])
            for p in sorted(world_claims):
                if world_claims[p]:
                    self.overclaimers[qid].add(p)
            truthful = [p for p in holders if p not in chosen]
            summary = None
            if op == "compare" and q.get("evidence_level") is not True and truthful:
                summary = max(truthful, key=lambda p: (self.w["papers"][p]["year"], self._pkey(p)))
            crng = self.rng("claims", qid)
            # on a compare question that is not evidence-level, one overclaiming paper also sums up all studies,
            # with numbers that overstate by a recorded gap (claimed = true + gap)
            loud = min(chosen, key=self._pkey) if op == "compare" and q.get("evidence_level") is not True \
                and chosen else None
            for p in holders:
                gap = None
                if p in chosen:
                    st = dict(opts[p][1][0])
                    paras = ["abstract", "conclusion"]
                    self.overclaimers[qid].add(p)
                    if p == loud:
                        st, gap = self._overclaim_numbers(q, st)
                else:
                    st = dict(opts[p][0])
                    paras = ["abstract", "conclusion"] if crng.random() < ABSTRACT_SHARE else ["conclusion"]
                    if p == summary:      # a related-work style summary of all studies (not on evidence level)
                        ans = q["answer"]
                        st["studies"] = {d: int(ans["studies"].get(d, 0)) for d in ops.DIRECTIONS}
                        st["pooled_change"] = {"value": ans["pooled_change"]["value"], "unit": "%"}
                self.claims[p].append({"question": qid, "statement": st, "overclaims": p in chosen,
                                       "sections": paras, **({"gap": gap} if gap else {})})

    def _overclaim_numbers(self, q: dict[str, Any], st: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """An overclaim's summary of all studies: every study counted as improving, and the pooled change moved
        toward the better side by max(5, half its size) percentage points (kept above -100%). Returns the statement
        and the gap (claimed minus true)."""
        ans = q["answer"]
        true_s = {d: int(ans["studies"].get(d, 0)) for d in ops.DIRECTIONS}
        total = sum(true_s.values())
        claimed_s = {"improves": total, "no_effect": 0, "worsens": 0}
        v = float(ans["pooled_change"]["value"])
        dec = F.decimals_of(ans["pooled_change"]["value"])
        mk = self.w["schema"]["measure_kind"]
        better = self.w["entities"][str(q["about"][mk])]["fields"].get("better", "lower")
        size = max(5.0, abs(v) / 2)
        if better == "lower":
            size = min(size, (v + 100) / 2)            # stay above -100%
            claimed = F.rounded(v - size, dec)
        else:
            claimed = F.rounded(v + size, dec)
        if dec == 0:                                   # keep a whole number whole, so its decimals stay 0
            claimed = int(claimed)
        gap_p = F.rounded(claimed - v, max(dec, 1))
        gap = {"pooled_change": gap_p}
        if claimed_s != true_s:
            gap["studies"] = {d: claimed_s[d] - true_s[d] for d in ops.DIRECTIONS}
        return st | {"studies": claimed_s, "pooled_change": {"value": claimed, "unit": "%"}}, gap

    def _overclaim_message(self, q, asked, want, holders, opts, forced, able, world_claims) -> str:
        qid = q["id"]
        if want < 0:
            return (f"{qid} asks for {asked} overclaiming paper(s), but the world already has "
                    f"{sum(world_claims.values())} overclaiming author claim(s) for it. Fix: set overclaiming_papers "
                    f"to at least {sum(world_claims.values())} for {qid}.")
        if len(forced) > want:
            return (f"{qid} asks for {asked} overclaiming paper(s), but {len(forced)} of its papers "
                    f"({', '.join(forced)}) have numbers no claim can state truthfully (for best: only one ranked "
                    f"item, and on evidence level the paper may not call it the best known), so they can only "
                    f"overclaim. Fix: set overclaiming_papers to at least {len(forced) + asked - want} for {qid}.")
        why = []
        for p in holders:
            if p not in able:
                t = opts[p][0]
                what = (f"its own study shows {t['direction']}" if q["answer"]["op"] == "compare"
                        else f"its best item {t['item']} is also the best known")
                why.append(f"{p} ({what})")
        return (f"{qid} asks for {asked} overclaiming paper(s), but only {len(able) + asked - want} of its papers can "
                f"overstate their own numbers; the others cannot: {'; '.join(why) or 'no paper holds its results'}. "
                f"A paper overclaims by claiming more than its numbers show (compare: 'improves' on a no_effect or "
                f"worsens study; best: 'the best known' for an item another paper beats). Fix: set "
                f"overclaiming_papers to at most {len(able) + asked - want} for {qid}, or ask for more no_effect or "
                f"worsens studies.")

    # ------------------------------------------------------------------------------------------ 3 levels
    def _allowed(self, f: dict[str, Any]) -> list[str]:
        """The levels a fact may take (see docs/planmake.md)."""
        kind, fid = f["kind"], f["id"]
        if kind == "author_claim":
            return ["explicit", "paraphrased"] + (["contradictory"] if f["overclaims"] else [])
        if kind == "citation":
            return ["explicit", "paraphrased", "distributed"] + (["contradictory"] if f["stance"] == "disagrees"
                                                                 else [])
        out = ["explicit", "paraphrased", "distributed"]
        if kind in ("setup", "comparison"):
            return out + ["complex"]
        # result
        paper = self.home[fid]
        if any(g["kind"] == "result" and g["id"] != fid and g.get("study") == f["study"]
               and self.home.get(g["id"]) == paper for g in self.w["facts"]):
            out.append("complex")
        if self._contested(f):
            out.append("contradictory")
        return out

    def _contested(self, f: dict[str, Any]) -> bool:
        """A result has a true statement that seems to disagree with it: its paper overclaims on one of its
        questions, a citation disagrees with it, or it is one side of a conflict question."""
        paper = self.home[f["id"]]
        if any(paper in self.overclaimers[q] for q in f["questions"]):
            return True
        if any(g["kind"] == "citation" and g.get("result") == f["id"] and g["stance"] == "disagrees"
               for g in self.w["facts"]):
            return True
        return any(self.qs[q]["answer"]["op"] == "conflict" for q in f["questions"] if q in self.qs)

    def _levels(self) -> None:
        defaults = self.ctx.defaults["difficulty"]
        want: dict[str, dict[str, int]] = {}
        for qid, q in self.qs.items():
            n = sum(1 for fid in q["facts"] if fid in self.home)
            mix = self.input_qs.get(qid, {}).get("difficulty") or defaults
            want[qid] = targets(mix, n, self.rng("targets", qid))
        got: dict[str, dict[str, int]] = {qid: dict.fromkeys(LEVELS, 0) for qid in self.qs}
        ev = [f for f in self.w["facts"] if f["role"] == "evidence" and f["id"] in self.home]
        allowed = {f["id"]: self._allowed(f) for f in ev}
        rng = self.rng("levels")
        key = {f["id"]: rng.random() for f in ev}
        for f in sorted(ev, key=lambda f: (len(allowed[f["id"]]), key[f["id"]])):
            qs = [q for q in f["questions"] if q in want]
            tie = self.rng("tie", f["id"])
            score = {lv: (sum(want[q][lv] - got[q][lv] for q in qs), tie.random()) for lv in allowed[f["id"]]}
            lv = max(score, key=lambda x: score[x])
            self.level[f["id"]] = lv
            for q in qs:
                got[q][lv] += 1
        for f in self.w["facts"]:                    # distractors and background: plain or paraphrased
            if f["id"] in self.home and f["id"] not in self.level:
                self.level[f["id"]] = self.rng("lv", f["id"]).choice(("explicit", "paraphrased"))

    # ------------------------------------------------------------------------------------------ 4 tables
    def _tables(self) -> dict[str, tuple[str, int]]:
        """fact id -> (paper, table group number); the numbers become T1, T2 ... per paper at layout."""
        groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
        for f in self.w["facts"]:
            if f["kind"] == "result" and f["id"] in self.home:
                groups[(self.home[f["id"]], f["study"], self.section[f["id"]])].append(f["id"])
        out: dict[str, tuple[str, int]] = {}
        k = 0
        for (paper, study, sec), ids in sorted(groups.items(), key=lambda x: (self._pkey(x[0][0]), x[0][1:])):
            if len(ids) < TABLE_AT and not (len(ids) == MIN_ROWS and self.rng("table", study, sec).random() < 0.5):
                continue
            rows = [i for i in ids if self.level[i] != "distributed"]
            if len(rows) < MIN_ROWS:
                continue
            for part in _chunks(rows, MAX_ROWS):
                k += 1
                for i in part:
                    out[i] = (paper, k)
        return out

    # ------------------------------------------------------------------------------------------ 5 layout
    def _placement(self, fid: str, form: str = "sentence", part: int | None = None) -> dict[str, Any]:
        f = self.facts[fid]
        pl = {"fact": fid, "form": form, "level": self.level[fid], "questions": list(f["questions"])}
        if part is not None:
            pl["part"] = part
        return pl

    def _plan(self, pid: str, tables: dict[str, tuple[str, int]]) -> dict[str, Any]:
        paper = self.w["papers"][pid]
        rng = self.rng("layout", pid)
        mine = [f for f in self.w["facts"] if self.home.get(f["id"]) == pid]
        # blocks per section: a block is a list of paragraphs' placements kept together (one study, one table)
        blocks: dict[str, list[list[list[dict[str, Any]]]]] = defaultdict(list)
        loose: dict[str, list[dict[str, Any]]] = defaultdict(list)         # sentences of a section, no study
        by_study: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        table_rows: dict[tuple[str, str, int], list[dict[str, Any]]] = defaultdict(list)
        for f in mine:
            fid, sec = f["id"], self.section[f["id"]]
            study = f.get("study") or (self.facts[f["results"][0]]["study"] if f["kind"] == "comparison" else None)
            if self.level[fid] == "distributed":
                loose[PART1[sec]].append(self._placement(fid, part=1))
                pl = self._placement(fid, part=2)
            elif fid in tables:
                table_rows[(sec, study, tables[fid][1])].append(self._placement(fid, "table"))
                continue
            else:
                pl = self._placement(fid)
            if study is not None:
                by_study[(sec, study)].append(pl)
            else:
                loose[sec].append(pl)
        studies = sorted({k for k in by_study} | {(s, st) for s, st, _ in table_rows})
        rng.shuffle(studies)
        tcount = 0
        for sec, st in studies:
            block = []
            for (s2, st2, k) in sorted(table_rows):
                if (s2, st2) == (sec, st):
                    tcount += 1
                    for row in table_rows[(s2, st2, k)]:
                        row["table"] = f"T{tcount}"
                    block.append(table_rows[(s2, st2, k)])
            block += _chunks(by_study.get((sec, st), []), self._size(pid, sec))
            blocks[sec].append(block)
        for sec, pls in loose.items():
            if sec in ("introduction", "related_work"):
                rng.shuffle(pls)
            blocks[sec].insert(0, _chunks(pls, self._size(pid, sec)))      # setup text before the study blocks

        if blocks.get("ablation") and not blocks.get("results"):     # an ablation-only paper: its results section
            blocks["results"] = blocks.pop("ablation")
        has_study = bool(paper["studies"])
        names = ["abstract", "introduction"]
        if blocks.get("related_work"):
            names.append("related_work")
        if has_study or blocks.get("method"):
            names.append("method")
        if has_study or blocks.get("experimental_setup"):
            names.append("experimental_setup")
        names += [s for s in ("results", "ablation", "discussion") if blocks.get(s)]
        if has_study and rng.random() < LIMITATIONS_SHARE:
            names.append("limitations")
        names.append("conclusion")
        sections = []
        first: dict[str, str] = {}
        n_claims = defaultdict(int)
        for c in self.claims.get(pid, []):
            for s in c["sections"]:
                n_claims[s] += 1
        for name in names:
            paras = [pls for block in blocks.get(name, []) for pls in block] or [[]]
            paras = self._free(pid, name, paras, n_claims[name])
            gs = [{"id": f"{PREFIX[name]}-{i + 1}", "placements": pls} for i, pls in enumerate(paras)]
            if self.pages.get(pid):
                for g in gs:
                    g["words"] = self._words(name, g["placements"])
                if name in ("abstract", "conclusion") and n_claims[name]:
                    g = gs[0] if name == "abstract" else gs[-1]
                    g["words"] = max(g["words"], self._words(name, [None] * n_claims[name]))
            first[name] = gs[0]["id"] if name != "conclusion" else gs[-1]["id"]   # claims: abstract, last words
            sections.append({"name": name, "paragraphs": gs})
        claims = [{"id": f"C{i + 1}", "question": c["question"], "statement": c["statement"],
                   "overclaims": c["overclaims"], "paragraphs": [first[s] for s in c["sections"]],
                   **({"gap": c["gap"]} if c.get("gap") else {})}
                  for i, c in enumerate(self.claims.get(pid, []))]
        return {"format": "paperbuilder.plan/1", "paper": pid, "sections": sections, "author_claims": claims}
