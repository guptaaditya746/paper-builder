"""Contradiction check (verify step 7c): code only, no model. Rules in docs/contradictions.md.

check(world, plans, papers, readclaims) returns one result per paper (contradictions.schema.json). It compares the
blind reader's claims (readclaims.schema.json) and the plans' author claims with the world, and the reader's claims
of one paper with each other across sections. Overclaims the plan planted on purpose are listed as `intended`, not
as findings.

Kinds of finding:
- world_value: a number for an entity + measure (+ setting) that no world value matches at the printed precision
  (a number is read as +- half a unit of its last printed decimal). A change in % is checked against the world's
  per-study changes, compare answers and comparison facts; a study count against compare answers.
- world_direction: better / worse / same for subject vs against on a measure, against the world's studies of that
  pair by the 95% noise rule of facts.py (several studies: their fixed-effect pool). Scope: the paper's own studies
  when it has any for the pair, else all studies (a summary claim); related_work claims always use all studies.
  "Better" with no resolvable `against` is a best claim: the subject must have the best mean result.
- cross_section: two reader claims in different sections of one paper disagree on direction or value.
- world_setting: a sentence about the paper's own work ("we", "our", "this paper", "here") names a workload or
  condition its studies did not run on, a study kind its studies are not (lab, simulation, deployment), a number of
  runs or a year that none of its studies has. Related work and claims that cite a work are not judged this way.
- planned_claim: a plan author claim (or placed world author-claim fact) with overclaims: false that the paper's own
  numbers or the world contradict.

rates(results, papers) gives the quality-report numbers with exact binomial intervals.
"""
from __future__ import annotations

import copy
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from paperbuilder import facts as F
from paperbuilder import formats, ops
from paperbuilder.stats import clopper_pearson
from paperbuilder.text import canon, norm, numbers_in

FORMAT = "paperbuilder.contradictions/1"
DIRS = {"better": "improves", "worse": "worsens", "same": "no_effect"}
FLIP = {"improves": "worsens", "worsens": "improves", "no_effect": "no_effect"}
WORDS = {"improves": "better", "worsens": "worse", "no_effect": "the same (within noise)"}
OPPOSITE = {frozenset(("improves", "worsens"))}
CHANGE_UNITS = {"%", "percent", "per cent", "percentage points"}
OTHER_WORK = {"related_work"}            # sections that report other papers' work: all studies, no cross-section
EPS = 1e-9
OWN = re.compile(r"\b(?:we|our|ours|us|this (?:paper|study|work|article|section|evaluation|experiment)s?|"
                 r"(?:used|reported|measured|studied|shown) here|in these experiments|"
                 r"the experiments? (?:of|in) this)\b", re.I)
SCOPE_ONLY = {"limitations"}          # says what the study does not cover: no study-kind words judged here
NEG = re.compile(r"\b(?:not|no|never|nor|without|cannot)\b|n't\b", re.I)
RUNS_RX = re.compile(r"\b(\d+)\s+(?:independent\s+|repeated\s+|separate\s+)?(?:runs|repetitions|trials|repeats)\b", re.I)
YEAR_RX = re.compile(r"\b((?:19|20)\d\d)\b")
# a study-kind word describes something else, not the paper's own study: "production-like trace", "widely deployed",
# "production systems", "a trace from deployed services"
KIND_OTHER_AFTER = re.compile(r"^(?:-?like\b|\s+(?:\w+\s+)?(?:systems?|traces?|workloads?|environments?|caches?|"
                              r"servers?|services?|clusters?|software|stacks?|codes?|settings?|use|users?|data)\b)", re.I)
KIND_OTHER_BEFORE = re.compile(r"\b(?:widely|commonly|often|many|most|typical(?:ly)?|real-world|common|popular|"
                               r"in|from|of)\s+(?:\w+\s+)?$", re.I)
OWN_NEAR = 10                         # an own-work word (OWN) at most this many words before the kind word


# ------------------------------------------------------------------ numbers
def printed(quote: str, value: float) -> tuple[int, bool]:
    """(decimals, is_spread) of `value` as printed in the quote: the first number in the quote equal to |value|.
    is_spread: the number follows "±" or "+/-". A value not found in the quote keeps the decimals it was given
    with."""
    want = canon(str(abs(value)))
    for a, b, v in numbers_in(quote):
        if v.lstrip("-") == want:
            raw = quote[a:b].replace(",", "")
            before = quote[:a].rstrip()
            return (len(raw.split(".")[1]) if "." in raw else 0), before.endswith(("±", "+/-", "+-"))
    return F.decimals_of(abs(value)), False


def within(found: float, decimals: int, world: float) -> bool:
    """found, read as +- half a unit of its last decimal, holds the world value."""
    return abs(abs(found) - abs(world)) <= 0.5 * 10 ** -decimals * (1 + EPS) + EPS


# ------------------------------------------------------------------ the world
class World:
    """The world's entities, names and results, ready for matching."""

    def __init__(self, world: dict[str, Any]) -> None:
        self.w = world
        self.ents = world["entities"]
        self.mk = world["schema"]["measure_kind"]
        self.about_kinds = list(world["schema"]["result_about"])
        self.facts = {f["id"]: f for f in world["facts"]}
        self.results = [f for f in world["facts"] if f["kind"] == "result"]
        self.study_paper = {sid: s["paper"] for sid, s in world["studies"].items()}
        self.runs = {sid: s["runs"] for sid, s in world["studies"].items()}
        self.components = {r["without"] for r in self.results if r.get("without")}
        self.qs = {q["id"]: q for q in world["questions"]}
        seen: dict[str, set[str]] = defaultdict(set)
        for eid, e in self.ents.items():
            for n in [e["name"], *e.get("aliases", [])]:
                if n and norm(n):
                    seen[norm(n)].add(eid)
        self.by_name = {k: next(iter(v)) for k, v in seen.items() if len(v) == 1}     # ambiguous names: never
        keys = sorted(self.by_name, key=len, reverse=True)
        self.rx = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, keys)) + r")(?!\w)") if keys else None

    def find(self, s: str | None) -> list[str]:
        """Entity ids named in s (by name or alias, case-blind, whole words, leftmost-longest), in order."""
        if not s or self.rx is None:
            return []
        return list(dict.fromkeys(self.by_name[m.group()] for m in self.rx.finditer(norm(s))))

    def loose_measure(self, words: str | None) -> str | None:
        """The one measure all of whose name words appear in `words` ("tail latency measured as p99" names
        p99 latency); None when no measure or more than one fits."""
        toks = set(re.findall(r"\w+", norm(words or "")))
        hits = [eid for eid, e in self.ents.items() if e["kind"] == self.mk
                and any(set(re.findall(r"\w+", norm(n))) <= toks for n in [e["name"], *e.get("aliases", [])] if n)]
        return hits[0] if len(hits) == 1 else None

    def id_of(self, name: Any) -> str | None:
        if name is None:
            return None
        return name if str(name) in self.ents else self.by_name.get(norm(str(name)))

    def kind(self, eid: str) -> str:
        return self.ents[eid]["kind"]

    def name(self, eid: str | None) -> str:
        return self.ents[eid]["name"] if eid in self.ents else str(eid)

    def better(self, m: str) -> str | None:
        return self.ents[m]["fields"].get("better")

    def unit(self, m: str) -> str | None:
        return self.ents[m]["fields"].get("unit")

    def compare_pair(self, q: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
        """(about side, against side, measure) entity ids of a compare question."""
        about, ag = q["about"], q["answer"].get("against") or {}
        m = self.id_of(about.get(self.mk))
        if "without" in ag:
            side = next((about[k] for k in self.about_kinds if k in about), None)
            return self.id_of(side), self.id_of(ag["without"]), m
        k = next((k for k in ag if k in self.about_kinds), None)
        return (self.id_of(about.get(k)), self.id_of(ag.get(k)), m) if k else (None, None, m)


# ------------------------------------------------------------------ one reader claim, resolved
class Resolved:
    """A reader claim's words matched to world entities: main subject, against, measure, settings (kind -> ids)."""

    def __init__(self, W: World, c: dict[str, Any]) -> None:
        self.c = c
        kinds = set(W.about_kinds)
        subj = W.find(c["subject"])
        ag = [e for e in W.find(c["against"]) if W.kind(e) in kinds or e in W.components]
        self.against = ag[0] if ag else None
        ms = [e for e in W.find(c["measure"]) if W.kind(e) == W.mk] or [e for e in subj if W.kind(e) == W.mk]
        if not ms and not c["measure"]:
            ms = [e for e in c["entities"] if e in W.ents and W.kind(e) == W.mk]
            ms = ms if len(ms) == 1 else []
        self.measure = ms[0] if ms else None
        subj = [e for e in subj if W.kind(e) in kinds or e in W.components]
        self.components = {e for e in subj if e in W.components}
        cand = [e for e in subj if e not in W.components]
        if not cand:                     # fall back on the quote's entities when the subject's words name none
            taken = set(ag) | set(W.find(c["setting"]))
            rest = [e for e in c["entities"] if e in W.ents and W.kind(e) in kinds and e not in taken]
            cand = rest if len(rest) == 1 else []
        if self.against and self.against not in W.components:
            same = [e for e in cand if W.kind(e) == W.kind(self.against)]
            cand = same + [e for e in cand if e not in same]
        self.main = cand[0] if cand else None
        self.settings: dict[str, set[str]] = defaultdict(set)
        for e in cand[1:] + [e for e in W.find(c["setting"]) if W.kind(e) in kinds]:
            if self.main is None or W.kind(e) != W.kind(self.main):
                self.settings[W.kind(e)].add(e)
        self.settings = dict(self.settings)

    def setting_key(self) -> frozenset:
        return frozenset((k, e) for k, v in self.settings.items() for e in v)

    def fits(self, r: dict[str, Any]) -> bool:
        """A result fits this claim's settings (and the components it names)."""
        if self.components and r.get("without") not in self.components:
            return False
        return all(r["about"].get(k) in v for k, v in self.settings.items())


# ------------------------------------------------------------------ the check
def check(world: dict[str, Any], plans: list[dict[str, Any]], papers: list[dict[str, Any]],
          readclaims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One result per checked paper, in the order of `papers`. A paper without a reader-claims file gets only the
    planned_claim check."""
    W = World(world)
    by_plan = {p["paper"]: p for p in plans}
    by_rc = {r["paper"]: r for r in readclaims}
    return [_Paper(W, by_plan.get(p["paper"]), p, by_rc.get(p["paper"])).run() for p in papers]


class _Paper:
    def __init__(self, W: World, plan: dict[str, Any] | None, paper: dict[str, Any],
                 rc: dict[str, Any] | None) -> None:
        self.W, self.plan, self.paper, self.rc = W, plan, paper, rc
        self.pid = paper["paper"]
        self.findings: list[dict[str, Any]] = []
        self.intended: list[dict[str, Any]] = []
        self.unjudged: list[dict[str, Any]] = []
        self.judged: set[str] = set()
        self.intended_ids: set[str] = set()
        self.linked: dict[str, str] = {}          # claim id -> how it was linked: words | plan | citation
        self.judgeable: set[str] = set()           # linked to a world entity and giving a value or a direction
        self.refs = {r["number"]: r["paper"] for r in paper.get("references", [])}
        self.placed = {pl["fact"]: g["id"] for s in (plan or {}).get("sections", []) for g in s["paragraphs"]
                       for pl in g["placements"]}
        # the paper's own setup, from the world: setting entities per kind, study kinds, runs and years
        from paperbuilder.studies import setting_kinds, setup_of
        sids = list(W.w["papers"].get(self.pid, {}).get("studies", []))
        self.own_setting: dict[str, set[str]] = defaultdict(set)
        for sid in sids:
            for k, v in setup_of(W.w, sid).items():
                self.own_setting[k] |= set(v)
        self.setting_kinds = set(setting_kinds(W.w))
        self.study_facts = [f for f in W.w["facts"] if f["kind"] == "study" and f["study"] in sids]
        self.own_kinds = {f["study_kind"] for f in self.study_facts}
        self.own_runs = {W.w["studies"][s]["runs"] for s in sids}
        self.own_years = {W.w["studies"][s]["year"] for s in sids}

    # ---------------------------------------------------------------- run
    def run(self) -> dict[str, Any]:
        notes = list((self.rc or {}).get("notes", []))
        if self.rc is None:
            notes.append("no reader claims for this paper: only the plan's author claims are checked")
        if self.paper.get("status", "ok") != "ok":
            notes.append("the paper failed the check step: its reader claims are not judged")
        claims = self._author_claims()
        self.intent = {c["id"]: c for c in claims if c["overclaims"]}
        for c in claims:
            self._planned(c)
        resolved = []
        if self.rc is not None and self.paper.get("status", "ok") == "ok":
            for c in self.rc["claims"]:
                r = self._claim(c)
                if r is not None:
                    resolved.append(r)
            self._cross(resolved)
        for n, f in enumerate(self.findings, 1):
            f["id"] = f"{self.pid}-x{n}"
        n_claims = len((self.rc or {}).get("claims", []))
        reasons = defaultdict(int)
        for u in self.unjudged:
            reasons[u["reason"]] += 1
        return {
            "format": FORMAT, "paper": self.pid, "notes": notes,
            "counts": {"claims": n_claims, "judged": len(self.judged), "linked": len(self.linked),
                       "judgeable": len(self.judgeable), "judgeable_judged": len(self.judgeable & self.judged),
                       "contradicted": len({x for f in self.findings for x in f["claims"]}),
                       "linked_by": dict(Counter(self.linked.values())),
                       "unmatched": reasons["no world entity"], "not_judged": len(self.unjudged),
                       "findings": len(self.findings), "intended": sum(len(i["claims"]) for i in self.intended)},
            "findings": [{k: f[k] for k in ("id", "kind", "severity", "papers", "paragraphs", "claims", "spans",
                                            "facts", "what", "expected", "found")} for f in self.findings],
            "intended": self.intended,
            "unjudged": self.unjudged,
        }

    def _find(self, kind: str, severity: str, claims: list[dict[str, Any]], facts: list[str], what: str,
              expected: Any, found: Any) -> None:
        self.findings.append({
            "id": "", "kind": kind, "severity": severity, "papers": [self.pid],
            "paragraphs": list(dict.fromkeys(c["paragraph"] for c in claims)),
            "claims": [c["id"] for c in claims],
            "spans": list(dict.fromkeys(s for c in claims for s in c["spans"])),
            "facts": list(dict.fromkeys(facts)), "what": what, "expected": expected, "found": found})

    def _skip(self, c: dict[str, Any], reason: str) -> None:
        self.unjudged.append({"claim": c["id"], "reason": reason})

    # ---------------------------------------------------------------- author claims of the plan
    def _author_claims(self) -> list[dict[str, Any]]:
        """Plan author claims plus world author-claim facts placed in this paper, with the spans that state them."""
        out = []
        for c in (self.plan or {}).get("author_claims", []):
            out.append({"id": c["id"], "source": "plan", "question": c["question"], "statement": c["statement"],
                        "overclaims": bool(c["overclaims"]), "gap": c.get("gap"), "paragraphs": c["paragraphs"]})
        for fid, g in self.placed.items():
            f = self.W.facts.get(fid)
            if f and f["kind"] == "author_claim" and f.get("questions"):
                out.append({"id": fid, "source": "world", "question": f["questions"][0],
                            "statement": f["statement"], "overclaims": bool(f["overclaims"]), "gap": f.get("gap"),
                            "paragraphs": [g]})
        return out

    def _sub(self, own: bool) -> F.Solution:
        sol = formats.solution_from_world(self.W.w)
        if own:
            sub = copy.copy(sol)
            sub.results = [r for r in sol.results if r.id in self.placed]
            return sub
        return sol

    def _recompute(self, q: dict[str, Any], own: bool) -> dict[str, Any]:
        try:
            return ops.registry()[q["answer"]["op"]].recompute(formats.world_sc(self.W.w), q, self._sub(own)) or {}
        except (F.NotYet, KeyError, ValueError, ZeroDivisionError):
            return {}

    def _planned(self, c: dict[str, Any]) -> None:
        """Truthful author claims must match the world (a plancheck escape); overclaims are listed as intended."""
        q = self.W.qs.get(c["question"])
        st = c["statement"]
        if q is None or st.get("op") != q["answer"]["op"]:
            return
        problems: list[str] = []
        truth: dict[str, Any] = {}
        if st["op"] == "compare":
            own = self._recompute(q, True).get("direction")
            truth["direction"] = own
            if st.get("direction") != own:
                problems.append(f"says {st.get('direction')}, but the paper's own studies show {own or 'nothing'}")
            ans = q["answer"]
            if "studies" in st:
                want = {k: int(ans["studies"].get(k, 0)) for k in ops.DIRECTIONS}
                truth["studies"] = want
                if {k: int(st["studies"].get(k, 0)) for k in ops.DIRECTIONS} != want:
                    problems.append(f"gives study counts {st['studies']}, but the world has {want}")
            if "pooled_change" in st:
                exact = (q.get("exact") or {}).get("pooled_change", {}).get("value", ans["pooled_change"]["value"])
                truth["pooled_change"] = ans["pooled_change"]["value"]
                v = st["pooled_change"]["value"]
                if not (ops.same_number(v, exact) or ops.same_number(v, ans["pooled_change"]["value"])):
                    problems.append(f"gives a pooled change of {v}%, but the world's is "
                                    f"{ans['pooled_change']['value']}%")
        elif st["op"] == "best":
            best = self._recompute(q, st.get("over") == "own").get("item")
            truth["item"] = best
            if best != st.get("item"):
                scope = "its own results" if st.get("over") == "own" else "all results of the world"
                problems.append(f"names {st.get('item')} as the best, but the best in {scope} is {best}")
        else:
            return
        spans = [s for s in self.paper.get("spans", []) if s["kind"] == "claim" and s["id"] == c["id"]]
        paragraphs = list(dict.fromkeys([s["paragraph"] for s in spans] or c["paragraphs"]))
        if c["overclaims"]:
            self.intended.append({
                "claim": c["id"], "source": c["source"], "question": c["question"], "statement": st,
                "gap": c["gap"], "paragraphs": paragraphs, "claims": [],
                "what": f"{c['id']} overclaims on {c['question']} on purpose: " + ("; ".join(problems) or
                                                                                 "it says more than the numbers"),
                "expected": truth})
        elif problems:
            self.findings.append({
                "id": "", "kind": "planned_claim", "severity": "error", "papers": [self.pid],
                "paragraphs": paragraphs, "claims": [], "spans": [c["id"]], "facts": list(q.get("facts", [])),
                "what": f"author claim {c['id']} ({c['question']}) is not marked as an overclaim but "
                        + "; ".join(problems), "expected": truth, "found": st})

    # ---------------------------------------------------------------- one reader claim
    def _claim(self, c: dict[str, Any]) -> Resolved | None:
        text = self.paper.get("text", "")
        if c["start"] is None or c["end"] is None:
            self._skip(c, "quote not found")
            return None
        if text and text[c["start"]:c["end"]] != c["quote"]:
            self._skip(c, "quote not at its place in the paper")
            return None
        if c["value"] is not None and not re.search(r"(?<![A-Za-z\d.])\d", c["quote"]):
            c = {**c, "value": None}         # "two measures": a number word in free text is a count, not a result
        n0 = len(self.findings)
        cat = self._categorical(c)
        if cat:
            self.judgeable.add(c["id"])
            self.judged.add(c["id"])
            self.linked.setdefault(c["id"], "setup")
            if len(self.findings) > n0:              # already wrong about the setup: not judged again
                return None
        r = Resolved(self.W, c)
        if r.main is not None:
            self.linked[c["id"]] = "words"
            self._fill_measure(r, c)
            if c["value"] is not None or c["direction"] is not None:
                self.judgeable.add(c["id"])
        elif self._plan_link(r, c):
            self.linked[c["id"]] = "plan"
            if c["value"] is not None or c["direction"] is not None:
                self.judgeable.add(c["id"])
        else:
            cited = [self.refs[int(n)] for n in re.findall(r"\[(\d+)\]", c["quote"]) if int(n) in self.refs]
            if cat:
                return None
            if cited:
                self.linked[c["id"]] = "citation"
                self._skip(c, f"citation of {', '.join(dict.fromkeys(cited))}: its stance is checked by the span "
                              "verifier, not here")
            else:
                self._skip(c, "no world entity")
            return None
        did = False
        n = len(self.findings)
        if c["value"] is not None:
            did = self._value(r) or did
        # a claim whose number is already wrong is not judged again (or listed as intended) by its direction
        if c["direction"] is not None and not is_count(c) and len(self.findings) == n:
            did = self._direction(r) or did
        if did:
            self.judged.add(c["id"])
        elif not cat and not any(u["claim"] == c["id"] for u in self.unjudged):
            self._skip(c, "nothing to check")
        return r

    def _sentence(self, c: dict[str, Any]) -> str:
        """The sentence of the paper text the claim's quote sits in."""
        text = self.paper.get("text", "")
        a = max(text.rfind(". ", 0, c["start"]), text.rfind("\n", 0, c["start"])) + 1
        ends = [i for i in (text.find(". ", c["end"]), text.find("\n", c["end"])) if i >= 0]
        return text[a:min(ends) + 1 if ends else len(text)]

    @staticmethod
    def _own_kind_words(sent: str, kinds: dict[str, list[str]]) -> dict[str, list[str]]:
        """Kind words that describe the paper's own study: an own-work word shortly before, and not a modifier of
        something else (KIND_OTHER_AFTER, KIND_OTHER_BEFORE)."""
        out: dict[str, list[str]] = {}
        for k, ws in kinds.items():
            keep = []
            for w in ws:
                for m in re.finditer(re.escape(w), sent, re.I):
                    before, after = sent[:m.start()], sent[m.end():]
                    near = " ".join(before.split()[-OWN_NEAR:])
                    if OWN.search(near) and not KIND_OTHER_AFTER.match(after) and not KIND_OTHER_BEFORE.search(before):
                        keep.append(w)
                        break
            if keep:
                out[k] = keep
        return out

    def _categorical(self, c: dict[str, Any]) -> bool:
        """world_setting: the claim, in a sentence about the paper's own work, names a setting, study kind, number of
        runs or year; each is compared with the paper's studies. True: the claim gave something to compare."""
        if not self.own_setting or c["section"] in OTHER_WORK or c["kind"] == "citation":
            return False
        if not OWN.search(self._sentence(c)):
            return False
        from paperbuilder.studies import kinds_in
        quote = c["quote"]
        cites = bool(re.search(r"\[\d+(?:\s*[,;]\s*\d+)*\]", quote))     # may describe the cited work's setup
        W = self.W
        named = [] if cites else [e for e in W.find(quote) if W.kind(e) in self.setting_kinds]
        kinds = {} if cites or not self.own_kinds or c["section"] in SCOPE_ONLY else kinds_in(quote)
        sent = self._sentence(c)
        if kinds:
            kinds = self._own_kind_words(sent, kinds)
        neg = NEG.search(sent)
        if neg and kinds:                 # "we do not claim ... deployment settings": a kind word after a negation
            at = sent.find(quote)
            kinds = {k: ws for k, ws in kinds.items()
                     if not any(at >= 0 and sent.find(w, at) > neg.start() for w in ws)}
        runs = [int(m.group(1)) for m in RUNS_RX.finditer(quote)]
        years = [int(m.group(1)) for m in YEAR_RX.finditer(quote)]
        if not (named or kinds or runs or years):
            return False
        sf = [f["id"] for f in self.study_facts]
        wrong = [e for e in named if e not in self.own_setting.get(W.kind(e), set())]
        if wrong:
            own = sorted(W.name(e) for k in {W.kind(e) for e in wrong} for e in self.own_setting.get(k, set()))
            self._find("world_setting", "error", [c], sf, f"the paper's own {', '.join(sorted({W.kind(e) for e in wrong}))}",
                       {"setting": own}, {"setting": [W.name(e) for e in wrong]})
        bad_kinds = sorted(k for k in kinds if k not in self.own_kinds)
        if bad_kinds:
            self._find("world_setting", "error", [c], sf, "the kind of the paper's own study",
                       {"study_kind": sorted(self.own_kinds)},
                       {"study_kind": bad_kinds, "words": [w for k in bad_kinds for w in kinds[k]]})
        bad_runs = [n for n in runs if n not in self.own_runs]
        if bad_runs:
            self._find("world_setting", "error", [c], sf, "the number of runs of the paper's own study",
                       {"runs": sorted(self.own_runs)}, {"runs": bad_runs})
        bad_years = [y for y in years if y not in self.own_years]
        if bad_years:
            self._find("world_setting", "error", [c], sf, "the year of the paper's own study",
                       {"year": sorted(self.own_years)}, {"year": bad_years})
        return True

    def _span_results(self, c: dict[str, Any]) -> list[dict[str, Any]]:
        """The result facts of the planted spans a (non-addition) claim sits in; a comparison gives its first result."""
        if c.get("addition"):
            return []
        out = []
        for sid in c["spans"]:
            f = self.W.facts.get(sid.split("#")[0])
            r0 = self.W.facts.get(f["results"][0]) if f and f["kind"] == "comparison" else f
            if r0 is not None and r0["kind"] == "result":
                out.append(r0)
        return out

    def _fill_measure(self, r: Resolved, c: dict[str, Any]) -> None:
        """A claim linked by its words but whose measure words name no measure exactly: take the one measure whose
        name words all appear in them, else the measure of the planted result span it sits in (same subject)."""
        if r.measure is not None or (c["value"] is None and c["direction"] is None):
            return
        r.measure = self.W.loose_measure(f"{c['measure'] or ''} {c['unit'] or ''}")
        if r.measure is None:
            ms = {x["measure"] for x in self._span_results(c) if r.main in x["about"].values()}
            r.measure = ms.pop() if len(ms) == 1 else None

    def _plan_link(self, r: Resolved, c: dict[str, Any]) -> bool:
        """A claim wholly inside one planted result or comparison span names its subject only by reference ("the
        approach introduced in the setup section"): the plan says which fact the span states, so the claim takes
        that fact's subject, and its measure and setting where the claim names none."""
        if c.get("addition") or not c["spans"]:
            return False
        subjects, facts = set(), []
        for sid in c["spans"]:
            f = self.W.facts.get(sid.split("#")[0])
            if f is None:
                continue
            r0 = self.W.facts.get(f["results"][0]) if f["kind"] == "comparison" else f
            if r0 is None or r0["kind"] != "result":
                continue
            key = next((k for k in self.W.about_kinds if k in r0["about"]), None)
            if key:
                subjects.add(r0["about"][key])
                facts.append((r0, key))
        if len(subjects) != 1:
            return False
        r0, key = facts[0]
        r.main = r0["about"][key]
        if r.measure is None:
            r.measure = r0["measure"]
        if not r.settings:
            r.settings = {self.W.kind(v): {v} for k, v in r0["about"].items() if k != key and v in self.W.ents}
        return True

    def _intents(self, c: dict[str, Any]) -> list[dict[str, Any]]:
        return [self.intent[s] for s in c["spans"] if s in self.intent]

    def _mark_intended(self, ac: dict[str, Any], c: dict[str, Any], how: str) -> None:
        self.judged.add(c["id"])
        for i in self.intended:
            if i["claim"] == ac["id"] and c["id"] not in [x["claim"] for x in i["claims"]]:
                i["claims"].append({"claim": c["id"], "paragraph": c["paragraph"], "matches": how})
        self.intended_ids.add(c["id"])

    def _orient(self, q: dict[str, Any], r: Resolved) -> int:
        """+1: the reader's subject is the question's about side, -1: its against side, 0: neither."""
        s, a, m = self.W.compare_pair(q)
        if m != r.measure or s is None:
            return 0
        if (r.main, r.against) == (s, a):
            return 1
        if (r.main, r.against) == (a, s):
            return -1
        return 0

    # ---------------------------------------------------------------- values
    def _value(self, r: Resolved) -> bool:
        c, W = r.c, self.W
        dec, spread = printed(c["quote"], c["value"])
        unit = (c["unit"] or "").strip()
        lu = unit.lower()
        v = c["value"]
        if is_count(c):
            return self._count(r, dec)
        if r.measure is None:
            return self._setup_value(r, dec)
        if lu in CHANGE_UNITS and (W.unit(r.measure) or "").strip() != "%":
            return self._change(r, dec)
        if unit and lu != (W.unit(r.measure) or "").strip().lower() and "run" not in lu:
            self._skip(c, f"unit {unit} is not the measure's unit {W.unit(r.measure)}")
            return False
        k = W.kind(r.main)
        cands = [x for x in W.results if x["measure"] == r.measure and x["about"].get(k) == r.main and r.fits(x)]
        if not cands:
            self._skip(c, "no world value for this entity, measure and setting")
            return False
        ok = []
        for x in cands:
            nums = [W.runs[x["study"]]] if "run" in lu else [x["value"], x["spread"]]
            if any(within(v, dec, n) for n in nums):
                ok.append(x["id"])
        if ok:
            return True
        what = "spread" if spread else ("runs" if "run" in lu else "value")
        self._find("world_value", "error", [c], [x["id"] for x in cands],
                   f"{W.name(r.main)}'s {W.name(r.measure)}{self._on(r)} is given as {c['quote']!r} ({v:g}"
                   f"{' ' + unit if unit else ''}), but no world {what} matches at that precision"
                   + self._beyond(c), sorted({x["value"] for x in cands}), v)
        return True

    def _on(self, r: Resolved) -> str:
        s = [self.W.name(e) for v in r.settings.values() for e in sorted(v)]
        return f" on {', '.join(s)}" if s else ""

    def _beyond(self, c: dict[str, Any]) -> str:
        ins = self._intents(c)
        return f"; it sits in the intended overclaim {ins[0]['id']} but goes beyond it" if ins else ""

    def _setup_value(self, r: Resolved, dec: int) -> bool:
        c = r.c
        fld = (c["measure"] or "").strip().lower().replace("_", " ")
        fields = {k.lower().replace("_", " "): (k, v) for k, v in self.W.ents[r.main]["fields"].items()
                  if isinstance(v, (int, float)) and not isinstance(v, bool)}
        if fld not in fields:          # the field whose words all appear in the claim's measure and unit words
            toks = set(re.findall(r"\w+", norm(f"{c['measure'] or ''} {c['unit'] or ''}")))
            hits = [f for f in fields if set(f.split()) <= toks or (f.endswith("s") and set(f[:-1].split()) <= toks)]
            fld = hits[0] if len(hits) == 1 else ""
        if not fld:
            self._skip(c, "no world measure or field for this number")
            return False
        k, world = fields[fld]
        unit = (c["unit"] or "").strip()
        if within(c["value"], dec, world) or (unit == "%" and within(c["value"], dec, world * 100)):
            return True
        fid = [f["id"] for f in self.W.w["facts"] if f["kind"] == "setup" and f["entity"] == r.main
               and f["field"] == k]
        self._find("world_value", "error", [c], fid, f"{self.W.name(r.main)}'s {k} is given as {c['value']:g}, "
                   f"but the world has {world}" + self._beyond(c), world, c["value"])
        return True

    def _compare_questions(self, r: Resolved) -> list[tuple[dict[str, Any], int]]:
        return [(q, o) for q in self.W.qs.values() if q["answer"]["op"] == "compare"
                and (o := self._orient(q, r))]

    def _change(self, r: Resolved, dec: int) -> bool:
        """A change in % (its size) between subject and against."""
        c, W = r.c, self.W
        if r.against is None:
            self._skip(c, "a change with nothing to compare against")
            return False
        for ac in self._intents(c):
            pc = (ac["statement"].get("pooled_change") or {}).get("value")
            if pc is not None and within(c["value"], dec, pc):
                self._mark_intended(ac, c, f"pooled change {pc}%")
                return True
        world: list[tuple[float, str]] = []
        for a, b in self._pairs(r, scope_all=True):
            world.append(((a["value"] - b["value"]) / b["value"] * 100, f"{a['id']}/{b['id']}"))
        for q, _ in self._compare_questions(r):
            pc = q["answer"].get("pooled_change")
            if pc:
                world.append((pc["value"], q["id"]))
                ex = (q.get("exact") or {}).get("pooled_change", {}).get("value")
                if ex is not None:
                    world.append((ex, q["id"]))
        res = {f["id"] for p in self._pairs(r, scope_all=True) for f in p}
        for f in W.w["facts"]:
            if f["kind"] == "comparison" and set(f["results"]) <= res:
                world.append((f["change"]["value"], f["id"]))
        if not world:
            self._skip(c, "no world change for this pair")
            return False
        if any(within(c["value"], dec, x) for x, _ in world):
            return True
        self._find("world_value", "error", [c], [i for _, i in world if not i.startswith("q")],
                   f"the change of {W.name(r.main)} against {W.name(r.against)} on {W.name(r.measure)} is given as "
                   f"{c['value']:g}%, but no world change matches at that precision" + self._beyond(c),
                   sorted({round(abs(x), 4) for x, _ in world}), c["value"])
        return True

    def _count(self, r: Resolved, dec: int) -> bool:
        """A count of studies with an outcome, against compare answers."""
        c = r.c
        if c["direction"] is None or r.against is None or r.measure is None:
            self._skip(c, "a study count without outcome, against or measure")
            return False
        for ac in self._intents(c):
            st = ac["statement"]
            q = self.W.qs.get(ac["question"])
            o = self._orient(q, r) if q else 0
            if "studies" in st and o:
                k = DIRS[c["direction"]] if o > 0 else FLIP[DIRS[c["direction"]]]
                if within(c["value"], dec, st["studies"].get(k, 0)):
                    self._mark_intended(ac, c, f"{st['studies'].get(k, 0)} studies {k}")
                    return True
        qs = self._compare_questions(r)
        if not qs:
            self._skip(c, "no compare question for this pair")
            return False
        want = []
        for q, o in qs:
            k = DIRS[c["direction"]] if o > 0 else FLIP[DIRS[c["direction"]]]
            want.append((q["answer"]["studies"].get(k, 0), q))
        if any(within(c["value"], dec, n) for n, _ in want):
            return True
        self._find("world_value", "error", [c], [f for _, q in want for f in q.get("facts", [])],
                   f"{c['value']:g} studies are said to find {WORDS[DIRS[c['direction']]]} for {self.W.name(r.main)} "
                   f"against {self.W.name(r.against)}, but the world has {', '.join(str(n) for n, _ in want)}"
                   + self._beyond(c), [n for n, _ in want], c["value"])
        return True

    # ---------------------------------------------------------------- directions
    def _pairs(self, r: Resolved, scope_all: bool) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """(subject result, against result) pairs from one study each, equal in everything but the compared side.
        scope_all False: only this paper's own studies."""
        W, s, a, m = self.W, r.main, r.against, r.measure
        ablation = a in W.components
        k = W.kind(s)
        out = []
        for x in W.results:
            if x["measure"] != m or x["about"].get(k) != s or not r.fits(x):
                continue
            if ablation and x.get("without"):
                continue
            if not scope_all and W.study_paper.get(x["study"]) != self.pid:
                continue
            for y in W.results:
                if y["study"] != x["study"] or y["measure"] != m or y["unit"] != x["unit"] or y is x:
                    continue
                if ablation:
                    ok = y.get("without") == a and y["about"] == x["about"]
                else:
                    ok = (y["about"].get(k) == a and y.get("without") == x.get("without")
                          and {kk: v for kk, v in y["about"].items() if kk != k}
                          == {kk: v for kk, v in x["about"].items() if kk != k})
                if ok:
                    out.append((x, y))
        return out

    def _direction(self, r: Resolved) -> bool:
        c, W = r.c, self.W
        if r.measure is None:
            self._skip(c, "a direction with no world measure")
            return False
        if r.against is None:
            if c["direction"] == "better":
                return self._best(r)
            self._skip(c, "a direction with nothing to compare against")
            return False
        if r.against not in W.components and W.kind(r.against) != W.kind(r.main):
            self._skip(c, "subject and against are different kinds of thing")
            return False
        claimed = DIRS[c["direction"]]
        for ac in self._intents(c):
            q = W.qs.get(ac["question"])
            o = self._orient(q, r) if q and ac["statement"].get("op") == "compare" else 0
            if o and (claimed if o > 0 else FLIP[claimed]) == ac["statement"].get("direction"):
                self._mark_intended(ac, c, f"direction {ac['statement']['direction']}")
                return True
        scope = "all"
        pairs = []
        if c["section"] not in OTHER_WORK:
            pairs, scope = self._pairs(r, scope_all=False), "own"
        if not pairs:
            pairs, scope = self._pairs(r, scope_all=True), "all"
        if not pairs:
            self._skip(c, "no world studies of this pair")
            return False
        got = pooled_outcome(W, pairs, W.better(r.measure) or "higher")
        if got == claimed:
            return True
        sev = "error" if frozenset((got, claimed)) in OPPOSITE else "warning"
        where = "this paper's own studies" if scope == "own" else f"the world's {len({x['study'] for x, _ in pairs})} " \
            "studies of this pair"
        self._find("world_direction", sev, [c], [f for p in pairs for f in (p[0]["id"], p[1]["id"])],
                   f"{c['quote']!r} says {W.name(r.main)} is {WORDS[claimed]} than {W.name(r.against)} on "
                   f"{W.name(r.measure)}{self._on(r)}, but {where} show it is {WORDS[got]}" + self._beyond(c),
                   WORDS[got], WORDS[claimed])
        return True

    def _best(self, r: Resolved) -> bool:
        """'X is best' (better, against unresolved or absent): X has the best mean result in this paper's own
        results or in all results matching the measure and settings."""
        c, W = r.c, self.W
        for ac in self._intents(c):
            st = ac["statement"]
            if st.get("op") == "best" and W.id_of(st.get("item")) == r.main:
                self._mark_intended(ac, c, f"best item {st['item']}")
                return True
        k = W.kind(r.main)
        rs = [x for x in W.results if x["measure"] == r.measure and not x.get("without") and r.fits(x)
              and x["about"].get(k)]
        lower = W.better(r.measure) == "lower"

        def best(xs: list[dict[str, Any]]) -> tuple[str | None, dict[str, float]]:
            vals: dict[str, list[float]] = defaultdict(list)
            for x in xs:
                vals[x["about"][k]].append(x["value"])
            means = {e: sum(v) / len(v) for e, v in vals.items()}
            if len(means) < 2:
                return None, means
            return (min if lower else max)(means, key=means.get), means
        own_best, _ = best([x for x in rs if W.study_paper.get(x["study"]) == self.pid])
        all_best, means = best(rs)
        if all_best is None:
            self._skip(c, "fewer than two items to rank")
            return False
        if r.main in (own_best, all_best):
            return True
        self._find("world_direction", "error", [c], [x["id"] for x in rs],
                   f"{c['quote']!r} says {W.name(r.main)} is best on {W.name(r.measure)}{self._on(r)}, but the "
                   f"best is {W.name(all_best)}" + self._beyond(c), W.name(all_best), W.name(r.main))
        return True

    # ---------------------------------------------------------------- across sections
    def _cross(self, resolved: list[Resolved]) -> None:
        live = [r for r in resolved if r.c["id"] not in self.intended_ids and r.c["section"] not in OTHER_WORK
                and r.measure is not None]
        seen: set[tuple[str, ...]] = set()
        # directions: (subject, against) in a fixed order, the claimed direction turned to match
        dirs = []
        for r in live:
            if r.c["direction"] is None or r.against is None or is_count(r.c):
                continue
            d = DIRS[r.c["direction"]]
            key = (r.main, r.against) if r.main < r.against else (r.against, r.main)
            dirs.append((key, r.measure, d if key[0] == r.main else FLIP[d], r))
        for i, (k1, m1, d1, r1) in enumerate(dirs):
            for k2, m2, d2, r2 in dirs[i + 1:]:
                if (k1, m1) != (k2, m2) or d1 == d2 or r1.c["section"] == r2.c["section"]:
                    continue
                s1, s2 = r1.setting_key(), r2.setting_key()
                if s1 and s2 and s1 != s2:
                    continue
                ids = (r1.c["id"], r2.c["id"])
                if ids in seen:
                    continue
                seen.add(ids)
                sev = "error" if frozenset((d1, d2)) in OPPOSITE else "warning"
                self._find("cross_section", sev, [r1.c, r2.c], [],
                           f"{r1.c['section']} says {r1.c['quote']!r} but {r2.c['section']} says {r2.c['quote']!r}: "
                           f"{self.W.name(k1[0])} is {WORDS[d1]} than {self.W.name(k1[1])} in one and "
                           f"{WORDS[d2]} in the other", f"{r1.c['direction']} in {r1.c['section']}",
                           f"{r2.c['direction']} in {r2.c['section']}")
        # values: same subject, measure, setting and unit; plain values only (not spreads, runs, changes, counts)
        vals = []
        for r in live:
            v = r.c["value"]
            unit = (r.c["unit"] or "").strip().lower()
            if v is None or r.components or unit in CHANGE_UNITS or is_count(r.c) or "run" in unit:
                continue
            dec, spread = printed(r.c["quote"], v)
            if not spread:
                vals.append((r, dec, v, unit))
        for r1, d1, v1, u1 in vals:
            others = [(r2, d2, v2) for r2, d2, v2, u2 in vals if r2.c["section"] != r1.c["section"]
                      and (r2.main, r2.measure, u2 or u1) == (r1.main, r1.measure, u1 or u2)
                      and (r1.setting_key() == r2.setting_key() or not r1.setting_key())]
            if not others:
                continue
            if any(abs(v1 - v2) <= 0.5 * (10 ** -d1 + 10 ** -d2) + EPS for _, d2, v2 in others):
                continue
            if r1.setting_key():
                others = [o for o in others if o[0].c["id"] > r1.c["id"]]      # each specific pair once
            for r2, _, v2 in others:
                if self._both_true(r1, d1, v1) and self._both_true(r2, None, v2):
                    continue
                ids = tuple(sorted((r1.c["id"], r2.c["id"])))
                if ids in seen:
                    continue
                seen.add(ids)
                self._find("cross_section", "error", [r1.c, r2.c], [],
                           f"{r1.c['section']} gives {v1:g} and {r2.c['section']} gives {v2:g} for "
                           f"{self.W.name(r1.main)}'s {self.W.name(r1.measure)}{self._on(r1) or self._on(r2)}",
                           v1, v2)

    def _both_true(self, r: Resolved, dec: int | None, v: float) -> bool:
        """The value matches a world result of its own setting (two true numbers of different studies)."""
        if dec is None:
            dec, _ = printed(r.c["quote"], v)
        k = self.W.kind(r.main)
        return any(within(v, dec, x["value"]) for x in self.W.results
                   if x["measure"] == r.measure and x["about"].get(k) == r.main and r.fits(x))


def is_count(c: dict[str, Any]) -> bool:
    """A number of studies (or papers) with an outcome: "3 of 4 studies improve"."""
    u = (c["unit"] or "").lower()
    return c["value"] is not None and ("stud" in u or "paper" in u)


def pooled_outcome(W: World, pairs: list[tuple[dict[str, Any], dict[str, Any]]], better: str) -> str:
    """improves / no_effect / worsens by the noise rule of facts.py: one study's log ratio and se from its spreads
    and runs; several studies pooled by inverse variance (fixed effect)."""
    ys = []
    for a, b in pairs:
        runs = W.runs.get(a["study"], 1) or 1
        y = math.log(a["value"] / b["value"])
        se = math.sqrt(((a["spread"] / a["value"]) ** 2 + (b["spread"] / b["value"]) ** 2) / runs)
        ys.append((y, se))
    if len(ys) == 1:
        return F.outcome(*ys[0], better)
    w = [1 / max(se * se, 1e-12) for _, se in ys]
    y = sum(wi * yi for wi, (yi, _) in zip(w, ys)) / sum(w)
    return F.outcome(y, math.sqrt(1 / sum(w)), better)


# ------------------------------------------------------------------ rates
def _rate(k: int, n: int) -> dict[str, Any]:
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None, "ci95": clopper_pearson(k, n)}


def rates(results: list[dict[str, Any]], papers: list[dict[str, Any]]) -> dict[str, Any]:
    """Quality-report numbers: papers with at least one contradiction (any severity, and errors only),
    contradictions per paper, by kind and severity, intended overclaims apart, reader claims not judged.
    Intervals: exact binomial (Clopper-Pearson, 95%). `results` holds one result per paper of `papers`."""
    n = len(papers)
    fs = [f for r in results for f in r["findings"]]
    kinds = defaultdict(int)
    sev = defaultdict(int)
    for f in fs:
        kinds[f["kind"]] += 1
        sev[f["severity"]] += 1
    claims = sum(r["counts"]["claims"] for r in results)
    return {
        "papers": n,
        "papers_with_contradiction": _rate(sum(1 for r in results if r["findings"]), n),
        "papers_with_error": _rate(sum(1 for r in results if any(f["severity"] == "error" for f in r["findings"])),
                                   n),
        "contradictions": len(fs),
        "per_paper": round(len(fs) / n, 4) if n else None,
        "by_kind": {k: kinds[k] for k in ("world_value", "world_direction", "world_setting", "cross_section",
                                           "planned_claim")},
        "by_severity": {k: sev[k] for k in ("error", "warning")},
        "intended": {"overclaims": sum(len(r["intended"]) for r in results),
                     "reader_claims": sum(r["counts"]["intended"] for r in results),
                     "papers": _rate(sum(1 for r in results if r["intended"]), n)},
        "reader_claims": {"total": claims,
                          "judged": _rate(sum(r["counts"]["judged"] for r in results), claims),
                          "unmatched": _rate(sum(r["counts"]["unmatched"] for r in results), claims),
                          "linked": _rate(sum(r["counts"].get("linked", 0) for r in results), claims),
                          "judgeable": sum(r["counts"].get("judgeable", 0) for r in results),
                          "judgeable_judged": _rate(sum(r["counts"].get("judgeable_judged", 0) for r in results),
                                                    sum(r["counts"].get("judgeable", 0) for r in results)),
                          "contradicted": _rate(sum(r["counts"].get("contradicted", 0) for r in results),
                                                sum(r["counts"].get("judgeable", 0) for r in results)),
                          "linked_by": dict(sum((Counter(r["counts"].get("linked_by", {})) for r in results),
                                                Counter()))},
    }


# ------------------------------------------------------------------ files
def _load(p: str | Path) -> Any:
    return json.loads(Path(p).read_text(encoding="utf-8"))


def check_files(world: str | Path, plans: str | Path, papers: list[str | Path], readclaims: list[str | Path],
                out_dir: str | Path | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read the files, check, and (with out_dir) write contradictions-<dataset>-<paper>.json per paper. Returns
    (results, rates). Reader-claims files that break readclaims.schema.json raise ValueError."""
    w = _load(world)
    pl = _load(plans)
    ps = [_load(p) for p in papers]
    rcs = [_load(p) for p in readclaims]
    for path, rc in zip(readclaims, rcs):
        errs = formats.validate(rc, "readclaims")
        if errs:
            raise ValueError(f"{path} does not follow readclaims.schema.json: {errs[0]}")
    results = check(w, pl, ps, rcs)
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        for r in results:
            (out / f"contradictions-{w['dataset']}-{r['paper']}.json").write_text(
                json.dumps(r, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return results, rates(results, ps)
