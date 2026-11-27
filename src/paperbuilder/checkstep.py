"""Check step: check a draft's markers against its plan and the world, fill them in, record where every fact ends up.

All code, no model. Rules and the output format: docs/draft.md (input) and docs/paper.md (output).

- problems(draft, plan, world): lint-style problems (level, where, message, fix) plus `paragraph` (the draft
  paragraph a repair call can fix, or None when the writer cannot fix it: schema, plan hash, paragraph order,
  number entries, tables) and `check` (a short rule name).
- fill(draft, plan, world): the checked paper (paper.schema.json): Markdown text without markers, numbers and
  citations filled in, and the exact character positions of every fact span, claim span, table row and number.
- run(draft, plan, world, repair): problems -> one repair call per failed paragraph -> recheck -> fill, or a
  failed paper that lists the problems left.

The repair callable: repair(paragraph_text, problems) -> new paragraph text. It gets the marked text of one
paragraph and only that paragraph's problems (each names the paragraph in `.paragraph` and `.where`), and returns
the whole paragraph again, still marked. Each paragraph gets at most one repair call (attempt 1 -> 2).

Typed numbers: a standalone number (text.numbers_in: "16", "2019", "1,683"; not "p99", "GPT-4", "99th") is an
error inside a fact span, inside a claim span, in connecting text, and in table captions and cells. The only
exception is a world entity's name or alias that holds a number ("16-core server", "64 GB testbed"). Numbers
written as words ("five runs") are not caught here; the verify step's blind reader catches those.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

from paperbuilder import facts as F
from paperbuilder import formats, lint
from paperbuilder.text import canon, numbers_in

FORMAT = "paperbuilder.paper/1"
HEADINGS = {"abstract": "Abstract", "introduction": "Introduction", "related_work": "Related Work",
            "method": "Method", "experimental_setup": "Experimental Setup", "results": "Results",
            "ablation": "Ablation", "discussion": "Discussion", "limitations": "Limitations", "conclusion": "Conclusion"}

TOKEN = re.compile(r"⟦(?P<close>/?)(?P<id>[A-Za-z][A-Za-z0-9-]*)(?:#(?P<part>[0-9]+))?⟧"
                   r"|\{N-(?P<num>[0-9]+)\}|\{CITE:(?P<cite>P[0-9]+)\}|\{TAB:(?P<tab>T[0-9]+)\}")
BROKEN = re.compile(r"⟦|⟧|\{\s*(?:N\s*-|CITE|TAB)")
META = re.compile(   # the writer talking about its task instead of writing the paper
    r"\bfacts? list\b|\bI (?:cannot|can't|can not|am unable|would need|will need|do not have|don't have)\b|"
    r"\bas an AI\b|\bunder the rules\b|\bplease (?:supply|provide|send|share)\b|"
    r"\b(?:the|this) (?:input|request|prompt) (?:lists|gives|contains|says|has|provides)\b|"
    r"\bno facts(?:, no claims)?\b|\bthe instructions\b", re.I)

Repair = Callable[[str, list["Problem"]], str]


@dataclass
class Problem(lint.Problem):
    paragraph: str | None = None     # the paragraph a repair call can fix; None: the writer cannot fix it
    check: str = ""                  # short rule name, e.g. "missing-span"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ------------------------------------------------------------------ parsing marked text

@dataclass
class Tok:
    kind: str            # text, open, close, num, cite, tab
    value: str           # the text, the id, N-k, Px or Tn
    part: int | None
    a: int               # position in the marked text
    b: int


@dataclass
class Span:
    id: str
    part: int | None
    open_tok: int        # token indexes
    close_tok: int


def tokens(text: str) -> list[Tok]:
    out, pos = [], 0
    for m in TOKEN.finditer(text):
        if m.start() > pos:
            out.append(Tok("text", text[pos:m.start()], None, pos, m.start()))
        if m.group("id"):
            part = int(m.group("part")) if m.group("part") else None
            out.append(Tok("close" if m.group("close") else "open", m.group("id"), part, m.start(), m.end()))
        elif m.group("num"):
            out.append(Tok("num", "N-" + m.group("num"), None, m.start(), m.end()))
        elif m.group("cite"):
            out.append(Tok("cite", m.group("cite"), None, m.start(), m.end()))
        else:
            out.append(Tok("tab", m.group("tab"), None, m.start(), m.end()))
        pos = m.end()
    if pos < len(text):
        out.append(Tok("text", text[pos:], None, pos, len(text)))
    return out


def label(fid: str, part: int | None) -> str:
    return f"{fid}#{part}" if part else fid


def structure(toks: list[Tok]) -> tuple[list[Span], list[str | None], list[str]]:
    """Spans (only well-formed ones), the innermost open span label at each token, and the structure errors."""
    spans: list[Span] = []
    inner: list[str | None] = []
    errs: list[str] = []
    stack: list[tuple[str, int | None, int]] = []
    for i, t in enumerate(toks):
        if t.kind == "open":
            if stack:
                errs.append(f"⟦{label(t.value, t.part)}⟧ opens inside ⟦{label(*stack[-1][:2])}⟧; spans may not nest "
                            "or overlap")
            stack.append((t.value, t.part, i))
        elif t.kind == "close":
            key = (t.value, t.part)
            hit = next((k for k in range(len(stack) - 1, -1, -1) if stack[k][:2] == key), None)
            if hit is None:
                errs.append(f"⟦/{label(*key)}⟧ closes a span that was never opened")
            else:
                if hit != len(stack) - 1:
                    errs.append(f"⟦/{label(*key)}⟧ closes while ⟦{label(*stack[-1][:2])}⟧ is still open; spans may "
                                "not overlap")
                elif len(stack) == 1:
                    spans.append(Span(t.value, t.part, stack[hit][2], i))
                del stack[hit]
        inner.append(label(*stack[-1][:2]) if stack else None)
    for fid, part, _ in stack:
        errs.append(f"⟦{label(fid, part)}⟧ is never closed (no ⟦/{label(fid, part)}⟧)")
    return spans, inner, errs


DIRECTION_WORDS = {
    "down": re.compile(r"\b(lower|less|fewer|smaller|decreas\w*|reduc\w*|drop\w*|fall\w*|fell|shorter|below)\b", re.I),
    "up": re.compile(r"\b(higher|more|greater|larger|increas\w*|rise[sn]?|rising|rose|raise[sd]?|longer|above)\b", re.I),
    "better": re.compile(r"\b(better|improv\w*)\b", re.I),
    "worse": re.compile(r"\b(worse|worsen\w*|degrad\w*)\b", re.I),
}


def span_text(toks: list[Tok], sp: Span) -> str:
    return "".join(t.value if t.kind == "text" else "x" for t in toks[sp.open_tok + 1:sp.close_tok])


# ------------------------------------------------------------------ the checks

def plan_sha256(plan: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def plan_paragraphs(plan: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    return [(s["name"], g["id"], g) for s in plan["sections"] for g in s["paragraphs"]]


class _Checker:
    def __init__(self, draft: dict[str, Any], plan: dict[str, Any], world: dict[str, Any]) -> None:
        self.d, self.plan, self.w = draft, plan, world
        self.pid = draft.get("paper", "?") if isinstance(draft, dict) else "?"
        self.out: list[Problem] = []
        self.facts = {f["id"]: f for f in world["facts"]}
        self.claims = {c["id"]: c for c in plan.get("author_claims", [])}
        self.numbers = draft.get("numbers", {}) if isinstance(draft, dict) else {}
        self.used: set[str] = set()
        names = sorted({n for e in world["entities"].values() for n in [e["name"], *e.get("aliases", [])]
                        if n and any(c.isdigit() for c in n)}, key=len, reverse=True)
        self.names = re.compile("|".join(map(re.escape, names)), re.IGNORECASE) if names else None
        # where each (fact, part) is planned: sentence placements and table rows
        self.sentence: dict[tuple[str, int | None], str] = {}
        self.rows: dict[str, tuple[str, str]] = {}           # fact -> (table, paragraph)
        self.level: dict[str, str] = {}
        for _, gid, g in plan_paragraphs(plan):
            for pl in g["placements"]:
                self.level[pl["fact"]] = pl["level"]
                if pl["form"] == "table":
                    self.rows[pl["fact"]] = (pl["table"], gid)
                else:
                    self.sentence[(pl["fact"], pl.get("part"))] = gid

    def err(self, where: str, check: str, message: str, fix: str = "", paragraph: str | None = None) -> None:
        self.out.append(Problem("error", f"{self.pid} › {where}", message, fix, paragraph, check))

    def run(self) -> list[Problem]:
        errs = formats.validate(self.d, "draft")
        if errs:
            for e in errs:
                self.err("draft", "schema", f"does not follow draft.schema.json: {e}", "see docs/draft.md")
            return self.out
        if self.d["paper"] != self.plan["paper"]:
            self.err("draft", "paper", f"the draft is for {self.d['paper']} but the plan is for {self.plan['paper']}",
                     "check the draft against the plan of its own paper")
            return self.out
        if self.d["plan_sha256"] != plan_sha256(self.plan):
            self.err("draft", "plan-hash", "plan_sha256 does not match the plan: the draft was written from another "
                     "version of the plan", "write the draft again from the current plan")
        if not self.paragraph_order():
            return self.out
        self.check_numbers()
        for p in self.d["paragraphs"]:
            self.check_paragraph(p)
        self.check_citation_facts()
        self.check_tables()
        self.check_unused()
        return self.out

    def paragraph_order(self) -> bool:
        want = [(gid, sec) for sec, gid, _ in plan_paragraphs(self.plan)]
        got = [(p["id"], p["section"]) for p in self.d["paragraphs"]]
        if want == got:
            return True
        w = ", ".join(f"{i} ({s})" for i, s in want)
        g = ", ".join(f"{i} ({s})" for i, s in got)
        self.err("paragraphs", "paragraphs", f"the draft's paragraphs are [{g}] but the plan has [{w}]",
                 "write exactly one paragraph per plan paragraph, in plan order, with the plan's section")
        return False

    # ---- numbers against the world
    def world_value(self, f: dict[str, Any], field: str) -> float | None:
        if field == "runs" and f.get("study") in self.w["studies"]:
            return self.w["studies"][f["study"]]["runs"]
        v = f.get(field)
        if isinstance(v, dict):
            v = v.get("value")
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    def is_fraction(self, f: dict[str, Any], field: str) -> bool:
        if f["kind"] != "setup" or field != "value":
            return False
        e = self.w["entities"].get(f["entity"], {})
        spec = self.w.get("schema", {}).get("kinds", {}).get(e.get("kind"), {}).get(f["field"], {})
        return spec.get("type") == "fraction"

    def check_claim_number(self, k: str, n: dict[str, Any]) -> None:
        """A number of a plan claim (study counts, pooled change). Truthful claim: it must equal the answer
        recomputed from the world's results. Overclaim: recomputed + the plan's gap. The draft prints a pooled
        change as its size (the direction is in words), so the size is compared; the sign is the plan's."""
        from paperbuilder import ops
        where = f"numbers › {k}"
        c = self.claims[n["fact"]]
        st, field = c["statement"], n["field"]
        gap = c.get("gap") or {}
        if gap and not c["overclaims"]:
            self.err(where, "claim-gap", f"claim {c['id']} has a gap but is not an overclaim",
                     "a truthful claim gives the true numbers; fix the plan")
            return
        try:
            truth = formats.recompute_in_world(self.w, c["question"])
        except (StopIteration, KeyError, F.NotYet):
            self.err(where, "claim-number", f"{k} belongs to claim {c['id']}, whose question {c['question']} cannot "
                     "be recomputed from the world", "give numbers only in compare claims")
            return
        if field.startswith("studies.") and field[8:] in ops.DIRECTIONS and "studies" in st:
            d = field[8:]
            want = int((truth.get("studies") or {}).get(d, 0)) + int((gap.get("studies") or {}).get(d, 0))
            said = int(st["studies"].get(d, 0))
            ok = n["value"] == want == said
            what = f"{d.replace('_', ' ')} studies"
        elif field == "pooled_change" and "pooled_change" in st and truth.get("pooled_change"):
            said = st["pooled_change"]["value"]                  # as the plan writes it: its decimals count
            want = truth["pooled_change"]["value"] + float(gap.get("pooled_change", 0))
            ok = ops.same_number(said, want) and math.isclose(n["value"], abs(float(said)), abs_tol=1e-9)
            what = "the pooled change (%)"
        else:
            self.err(where, "number-field", f'claim {c["id"]} gives no number "{field}"',
                     "use studies.improves, studies.no_effect, studies.worsens or pooled_change, as in the plan")
            return
        if not ok:
            how = "the world's answer plus the plan's gap" if c["overclaims"] else "the answer recomputed from the world"
            self.err(where, "claim-number", f"{k} gives {what} of claim {c['id']} as {n['value']}, the plan says "
                     f"{said}, but {how} is {want:g}", "take the number from the world (plus the gap for an overclaim)")
            return
        if canon(n["text"]) is None or Decimal(canon(n["text"])) != Decimal(canon(str(n["value"]))):
            self.err(where, "number-text", f'{k} is printed as "{n["text"]}", which does not read as {n["value"]}',
                     "print the number itself, without the unit")

    def check_numbers(self) -> None:
        for k, n in self.numbers.items():
            where = f"numbers › {k}"
            if n["fact"] in self.claims:
                self.check_claim_number(k, n)
                continue
            f = self.facts.get(n["fact"])
            if f is None:
                self.err(where, "number-fact", f'{k} belongs to "{n["fact"]}", which is neither a fact of the world '
                         "nor a claim of the plan", "make number entries only for world facts and plan claims")
                continue
            if n["fact"] not in self.level:
                self.err(where, "number-fact", f"{k} belongs to {n['fact']}, which the plan does not place in this "
                         "paper", "make number entries only for facts this paper's plan places")
            v = self.world_value(f, n["field"])
            if v is None:
                self.err(where, "number-field", f'{n["fact"]} has no number field "{n["field"]}"',
                         "use a field the fact has: value, spread, runs (results), change (comparisons)")
                continue
            if n["field"] == "change":          # printed as a size; the direction words are checked per span
                n_cmp, v = abs(n["value"]), abs(v)
            else:
                n_cmp = n["value"]
            if not math.isclose(n_cmp, v, rel_tol=1e-9, abs_tol=1e-12):
                self.err(where, "number-value", f'{k} says {n["field"]} of {n["fact"]} is {n["value"]}, but the world '
                         f"has {v}", "take the value from the world")
                continue
            c = canon(n["text"])
            ok = {Decimal(canon(str(v))), abs(Decimal(canon(str(v))))}
            if self.is_fraction(f, n["field"]):
                ok.add(Decimal(canon(str(v))) * 100)
            if c is None or Decimal(c) not in ok:
                self.err(where, "number-text", f'{k} is printed as "{n["text"]}", which does not read as {v}',
                         "print the number itself, e.g. 12.4 or 2,000,000, without the unit")

    # ---- one paragraph
    def check_paragraph(self, p: dict[str, Any]) -> None:
        gid, text = p["id"], p["text"]
        toks = tokens(text)

        def err(check: str, message: str, fix: str = "") -> None:
            self.err(gid, check, message, fix, gid)

        broken = [m.group() for t in toks if t.kind == "text" for m in BROKEN.finditer(t.value)]
        for b in broken:
            err("broken-marker", f'"{b}" is not part of a well-formed marker',
                "write markers exactly as ⟦R3⟧ … ⟦/R3⟧, {N-17}, {CITE:P3} or {TAB:T1}")
        meta = list(dict.fromkeys(m.group() for m in META.finditer(text)))
        if meta:
            err("meta-text", f"the paragraph talks about the writing task ({', '.join(repr(x) for x in meta)}) "
                "instead of being part of the paper",
                "write the paragraph as part of the paper; with no facts, write general framing for the section")
        spans, inner, errs = structure(toks)
        for e in errs:
            err("span-structure", e, "close every span with its own closing marker before the next span opens")
        for t in toks:
            if t.kind in ("open", "close") and t.part is not None and t.part not in (1, 2):
                err("unknown-id", f"⟦{label(t.value, t.part)}⟧ has part {t.part}; a distributed fact has parts 1 and "
                    "2 only", "use #1 or #2")
        for sp in spans:
            if not span_text(toks, sp).strip():
                err("empty-span", f"the span ⟦{label(sp.id, sp.part)}⟧ is empty", "put the sentence that states it "
                    "between the markers")
        self.check_ids(gid, spans, toks, err)
        self.check_refs(gid, toks, inner, err)
        self.check_digits(toks, inner, err, "the paragraph")
        for sp in spans:
            f = self.facts.get(sp.id)
            if f is not None and f["kind"] == "comparison" and sp.part in (None, 2):
                self.check_direction(f, span_text(toks, sp), label(sp.id, sp.part), err)
            if f is not None and f["kind"] == "study":
                self.check_study_kind(f, span_text(toks, sp), label(sp.id, sp.part), err)

    def check_study_kind(self, f: dict[str, Any], text: str, mark: str, err: Callable[..., None]) -> None:
        """A study fact names its study kind (lab, simulation, deployment) and no other kind."""
        from paperbuilder.studies import KIND_WORDS, kinds_in
        want = f["study_kind"]
        found = kinds_in(text)
        other = sorted(k for k in found if k != want)
        if other:
            err("study-kind", f"⟦{mark}⟧ says {', '.join(repr(w) for k in other for w in found[k])}, but the study "
                f"is {KIND_WORDS[want]}", f"say it is {KIND_WORDS[want].split(',')[0]}")
        elif want not in found:
            err("study-kind", f"⟦{mark}⟧ does not say what kind of study it is", f"say it is {KIND_WORDS[want].split(',')[0]}")

    def check_direction(self, f: dict[str, Any], text: str, mark: str, err: Callable[..., None]) -> None:
        """A comparison's change is printed as a size; its direction is in words. The words must match the world's
        sign (lower / higher) and, when they say better or worse, the measure's better direction."""
        v = float(f["change"]["value"])
        if v == 0:
            return
        r0 = self.facts.get(f["results"][0], {})
        better = (self.w["entities"].get(r0.get("measure"), {}).get("fields") or {}).get("better")
        found = {k for k, rx in DIRECTION_WORDS.items() if rx.search(text)}
        want = "down" if v < 0 else "up"
        wrong = {"up" if want == "down" else "down"}
        if better in ("lower", "higher"):
            improves = (v < 0) == (better == "lower")
            wrong.add("worse" if improves else "better")
        words = {"down": "lower", "up": "higher", "better": "better", "worse": "worse"}
        if found & wrong:
            err("direction", f"⟦{mark}⟧ says {', '.join(words[k] for k in sorted(found & wrong))}, but the world's "
                f"change is {v:+g}% ({'lower' if v < 0 else 'higher'}"
                + (f"; {better} is better for this measure)" if better else ")"),
                f"say the change is {'lower' if v < 0 else 'higher'}")
        elif not found:
            err("direction", f"⟦{mark}⟧ gives the size of the change but not which way it goes",
                f"say {'lower' if v < 0 else 'higher'} (the world's change is {v:+g}%)")

    def check_ids(self, gid: str, spans: list[Span], toks: list[Tok], err: Callable[..., None]) -> None:
        found = Counter((sp.id, sp.part) for sp in spans)
        # opened but not well formed still count as present, so a broken span is not also reported as missing
        present = set(found) | {(t.value, t.part) for t in toks if t.kind == "open"}
        want = {key for key, g in self.sentence.items() if g == gid}
        want |= {(c, None) for c, cl in self.claims.items() if gid in cl["paragraphs"]}
        for key in sorted(want, key=str):
            fid, part = key
            mark = label(fid, part)
            if key not in present:
                what = (f"claim {fid}" if fid in self.claims else
                        f"fact {fid}" + (f" part {part}" if part else "") + f" ({self.level.get(fid)})")
                err("missing-span", f"{what} is planned in this paragraph but has no ⟦{mark}⟧ … ⟦/{mark}⟧ span",
                    f"wrap the words that state it in ⟦{mark}⟧ … ⟦/{mark}⟧")
            elif found[key] > 1:
                err("repeated-span", f"⟦{mark}⟧ appears {found[key]} times; each planned fact or claim appears once "
                    "per paragraph", f"keep one ⟦{mark}⟧ span")
        for key in sorted(present - want, key=str):
            fid, part = key
            mark = label(fid, part)
            fix = f"remove the ⟦{mark}⟧ markers and any statement of it"
            if fid in self.claims:
                if part is not None:
                    err("unplanned-span", f"⟦{mark}⟧: a claim has no parts", f"write it as ⟦{fid}⟧")
                else:
                    err("unplanned-span", f"claim {fid} is not planned in this paragraph (planned in "
                        f"{', '.join(self.claims[fid]['paragraphs'])})", fix)
            elif fid not in self.facts:
                err("unknown-id", f'⟦{mark}⟧: "{fid}" is not a fact of the world nor a claim of the plan', fix)
            elif fid in self.rows:
                err("unplanned-span", f"{fid} is a row of table {self.rows[fid][0]}; it has no span in the text", fix)
            elif key in self.sentence:
                where = self.sentence[key]
                err("wrong-paragraph", f"⟦{mark}⟧ belongs in paragraph {where}, not here", fix)
            elif part is None and (fid, 1) in self.sentence:
                err("unplanned-span", f"{fid} is distributed: mark its parts ⟦{fid}#1⟧ and ⟦{fid}#2⟧ "
                    f"(part 1 in {self.sentence[(fid, 1)]}, part 2 in {self.sentence[(fid, 2)]})", fix)
            elif part is not None and (fid, None) in self.sentence:
                err("unplanned-span", f"{fid} is not distributed; mark it ⟦{fid}⟧, without a part "
                    f"(planned in {self.sentence[(fid, None)]})", fix)
            else:
                err("unplanned-span", f"{fid} is not planned in this paper", fix)

    def check_refs(self, gid: str, toks: list[Tok], inner: list[str | None], err: Callable[..., None]) -> None:
        cites = self.w["papers"][self.d["paper"]]["cites"]
        tables = {t["id"] for t in self.d["tables"]}
        for t, sp in zip(toks, inner):
            if t.kind == "num":
                self.used.add(t.value)
                n = self.numbers.get(t.value)
                own = sp.split("#")[0] if sp else None
                if n is None:
                    err("unknown-number", f"{{{t.value}}} is not in the draft's numbers", "use only the placeholders "
                        "given for this paragraph")
                elif sp is None:
                    err("number-outside", f"{{{t.value}}} ({n['field']} of {n['fact']}) is outside any span; it may "
                        f"only stand inside the ⟦{n['fact']}⟧ span", f"move {{{t.value}}} into the span of "
                        f"{n['fact']}")
                elif own != n["fact"]:
                    err("number-outside", f"{{{t.value}}} ({n['field']} of {n['fact']}) stands inside ⟦{sp}⟧; it may "
                        f"only stand inside the ⟦{n['fact']}⟧ span", f"move {{{t.value}}} into the span of "
                        f"{n['fact']}")
            elif t.kind == "cite" and t.value not in cites:
                err("invented-citation", f"{{CITE:{t.value}}}: this paper does not cite {t.value} (it cites "
                    f"{', '.join(cites) or 'no paper'})", "cite only papers in this paper's cites, or remove it")
            elif t.kind == "tab" and t.value not in tables:
                err("unknown-table", f"{{TAB:{t.value}}}: the draft has no table {t.value} (it has "
                    f"{', '.join(sorted(tables)) or 'none'})", "refer only to this draft's tables")

    def check_digits(self, toks: list[Tok], inner: list[str | None], err: Callable[..., None], what: str) -> None:
        for t, sp in zip(toks, inner):
            if t.kind != "text":
                continue
            s = self.names.sub(lambda m: " " * len(m.group()), t.value) if self.names else t.value
            for _, _, v in numbers_in(s):
                if sp and sp.split("#")[0] in self.facts:
                    err("typed-number", f'typed number "{v}" inside the span ⟦{sp}⟧; every number of a fact is a '
                        "placeholder", "replace it with its {N-…} placeholder, or remove it")
                else:
                    place = f"inside the claim span ⟦{sp}⟧" if sp else f"in the connecting text of {what}"
                    err("typed-number", f'typed number "{v}" {place}; only fact spans state numbers, as '
                        "placeholders", "remove the number or reword without it")

    def check_citation_facts(self) -> None:
        spans: dict[str, list[tuple[str, bool]]] = defaultdict(list)
        for p in self.d["paragraphs"]:
            toks = tokens(p["text"])
            for sp in structure(toks)[0]:
                f = self.facts.get(sp.id)
                if f and f["kind"] == "citation":
                    hit = any(t.kind == "cite" and t.value == f["cites"] for t in toks[sp.open_tok:sp.close_tok])
                    spans[sp.id].append((p["id"], hit))
        for fid, where in spans.items():
            if not any(hit for _, hit in where):
                gid, cited = where[0][0], self.facts[fid]["cites"]
                self.err(gid, "citation-fact", f"the span of citation fact {fid} does not cite {cited}",
                         f"put {{CITE:{cited}}} inside the ⟦{fid}⟧ span", gid)

    def check_unused(self) -> None:
        for k, n in self.numbers.items():
            if k in self.used:
                continue
            fid = n["fact"]
            gid = self.sentence.get((fid, None)) or self.sentence.get((fid, 2)) or self.sentence.get((fid, 1))
            if gid:
                self.err(gid, "unused-number", f"{{{k}}} ({n['field']} of {fid}) is never placed",
                         f"state it as {{{k}}} inside the ⟦{fid}⟧ span", gid)
            elif fid not in self.rows:
                self.err(f"numbers › {k}", "unused-number", f"{{{k}}} ({n['field']} of {fid}) is never placed",
                         "remove number entries no paragraph or table needs")

    # ---- tables (made by code: not repairable)
    def check_tables(self) -> None:
        planned: dict[str, tuple[str, list[str]]] = {}
        for _, gid, g in plan_paragraphs(self.plan):
            for pl in g["placements"]:
                if pl["form"] == "table":
                    planned.setdefault(pl["table"], (gid, []))[1].append(pl["fact"])
        ids = [t["id"] for t in self.d["tables"]]
        for tid, c in Counter(ids).items():
            if c > 1:
                self.err(f"table {tid}", "table", f"table {tid} appears {c} times", "make each table once")
        for tid in sorted(set(planned) - set(ids)):
            self.err(f"table {tid}", "table", f"the plan has table {tid} (rows {', '.join(planned[tid][1])}) but the "
                     "draft has no such table", "make every planned table")
        cites = self.w["papers"][self.d["paper"]]["cites"]
        for t in self.d["tables"]:
            tid = t["id"]
            where = f"table {tid}"
            if tid not in planned:
                self.err(where, "table", f"the plan has no table {tid}", "make only the plan's tables")
                continue
            gid, rows = planned[tid]
            if t["paragraph"] != gid:
                self.err(where, "table", f"table {tid} goes with paragraph {gid}, not {t['paragraph']}",
                         f"set its paragraph to {gid}")
            got = [r["fact"] for r in t["rows"]]
            if got != rows:
                self.err(where, "table", f"rows are [{', '.join(got)}] but the plan has [{', '.join(rows)}]",
                         "one row per planned row fact, in plan order")
            # caption: connecting text only (citations and table references allowed)
            toks = tokens(t["caption"])
            for tok in toks:
                if tok.kind in ("open", "close", "num"):
                    self.err(where, "table", "the caption holds a span or a number placeholder; captions state no "
                             "facts", "write the caption without markers")
                    break
            for tok in toks:
                if tok.kind == "cite" and tok.value not in cites:
                    self.err(where, "invented-citation", f"caption cites {tok.value}, which this paper does not cite",
                             "cite only papers in this paper's cites")
                if tok.kind == "tab" and tok.value not in ids:
                    self.err(where, "unknown-table", f"caption refers to {tok.value}, which this draft does not have",
                             "refer only to this draft's tables")
            if any(tok.kind == "text" and BROKEN.search(tok.value) for tok in toks):
                self.err(where, "broken-marker", "the caption holds a broken marker", "fix the marker")
            self.check_digits(toks, [None] * len(toks),
                              lambda check, m, fix="": self.err(where, check, m, fix), f"table {tid}'s caption")
            for r in t["rows"]:
                rw = f"{where} › row {r['fact']}"
                if len(r["cells"]) != len(t["columns"]):
                    self.err(rw, "table", f"{len(r['cells'])} cells for {len(t['columns'])} columns",
                             "one cell per column")
                fields = set()
                for cell in r["cells"]:
                    ctoks = tokens(cell)
                    for tok in ctoks:
                        if tok.kind == "num":
                            self.used.add(tok.value)
                            n = self.numbers.get(tok.value)
                            if n is None:
                                self.err(rw, "unknown-number", f"{{{tok.value}}} is not in the draft's numbers",
                                         "use the row's own placeholders")
                            elif n["fact"] != r["fact"]:
                                self.err(rw, "number-outside", f"{{{tok.value}}} belongs to {n['fact']}, not to this "
                                         f"row's fact {r['fact']}", "use the row's own placeholders")
                            else:
                                fields.add(n["field"])
                        elif tok.kind != "text":
                            self.err(rw, "table", f'cell "{cell}" holds a marker other than a number placeholder',
                                     "cells hold plain text and the row's own placeholders")
                        elif BROKEN.search(tok.value):
                            self.err(rw, "broken-marker", f'cell "{cell}" holds a broken marker', "fix the marker")
                    self.check_digits(ctoks, [None] * len(ctoks),
                                      lambda check, m, fix="": self.err(rw, check, m.replace(
                                          "in the connecting text of", "in a cell of"), fix), f"table {tid}")
                if "value" not in fields:
                    self.err(rw, "table", f"the row does not show the value of {r['fact']}",
                             f"put the value placeholder of {r['fact']} in a cell")


def problems(draft: dict[str, Any], plan: dict[str, Any], world: dict[str, Any]) -> list[Problem]:
    """Every problem of the draft, checked against its plan and the world. Empty: fill() may run."""
    return _Checker(draft, plan, world).run()


# ------------------------------------------------------------------ fill

class _Writer:
    """Builds the Markdown text and records positions while it writes."""

    def __init__(self, draft: dict[str, Any], world: dict[str, Any]) -> None:
        self.d, self.w = draft, world
        self.parts: list[str] = []
        self.pos = 0
        self.cite_no: dict[str, int] = {}
        self.table_no: dict[str, int] = {}
        self.numbers: list[dict[str, Any]] = []

    def put(self, s: str) -> None:
        self.parts.append(s)
        self.pos += len(s)

    def cite(self, pid: str) -> str:
        return f"[{self.cite_no.setdefault(pid, len(self.cite_no) + 1)}]"

    def inline(self, text: str, where: dict[str, Any], escape_bars: bool = False) -> list[tuple[str, int | None,
                                                                                               int, int]]:
        """Write marked text; return (id, part, start, end) of each span."""
        out, open_ = [], {}
        for t in tokens(text):
            if t.kind == "text":
                self.put(t.value.replace("|", "\\|") if escape_bars else t.value)
            elif t.kind == "open":
                open_[(t.value, t.part)] = self.pos
            elif t.kind == "close":
                out.append((t.value, t.part, open_.pop((t.value, t.part)), self.pos))
            elif t.kind == "num":
                n = self.d["numbers"][t.value]
                start = self.pos
                self.put(n["text"])
                self.numbers.append({"placeholder": t.value, "fact": n["fact"], "field": n["field"], **where,
                                     "start": start, "end": self.pos})
            elif t.kind == "cite":
                self.put(self.cite(t.value))
            else:
                self.put(f"Table {self.table_no[t.value]}")
        return out


def render_inline(text: str, numbers: dict[str, Any], cite_no: dict[str, int], table_no: dict[str, int]) -> str:
    """Marked text -> plain text, markers stripped (no positions). Citations [n] and tables "Table n" by the maps."""
    def one(m: re.Match[str]) -> str:
        if m.group("id"):
            return ""
        if m.group("num"):
            return numbers["N-" + m.group("num")]["text"]
        if m.group("cite"):
            return f"[{cite_no[m.group('cite')]}]"
        return f"Table {table_no[m.group('tab')]}"
    return TOKEN.sub(one, text)


def _markdown(draft: dict[str, Any], plan: dict[str, Any], world: dict[str, Any]) -> dict[str, Any]:
    paper = world["papers"][draft["paper"]]
    placement = {}
    for sec, gid, g in plan_paragraphs(plan):
        for pl in g["placements"]:
            placement[(pl["fact"], pl.get("part"))] = pl
    claims = {c["id"]: c for c in plan["author_claims"]}
    tables_of: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in draft["tables"]:
        tables_of[t["paragraph"]].append(t)
    w = _Writer(draft, world)
    for p in draft["paragraphs"]:                      # tables are numbered in reading order
        for t in tables_of[p["id"]]:
            w.table_no[t["id"]] = len(w.table_no) + 1
    spans: list[dict[str, Any]] = []
    paragraphs: list[dict[str, Any]] = []

    def record(sid: str, part: int | None, sec: str, gid: str, a: int, b: int, form: str, table: str | None = None):
        s: dict[str, Any] = {"kind": "claim" if sid in claims else "fact", "id": sid, "part": part, "form": form,
                             "section": sec, "paragraph": gid, "start": a, "end": b}
        if table:
            s["table"] = table
        if sid in claims:
            s["question"] = claims[sid]["question"]
        else:
            pl = placement[(sid, part)]
            s["level"], s["questions"] = pl["level"], list(pl["questions"])
        spans.append(s)

    w.put(f"# {paper['title']}\n")
    section = None
    for p in draft["paragraphs"]:
        gid, sec = p["id"], p["section"]
        if sec != section:
            w.put(f"\n## {HEADINGS[sec]}\n")
            section = sec
        w.put("\n")
        start = w.pos
        for sid, part, a, b in w.inline(p["text"], {"section": sec, "paragraph": gid}):
            record(sid, part, sec, gid, a, b, "sentence")
        paragraphs.append({"id": gid, "section": sec, "attempt": p["attempt"], "start": start, "end": w.pos})
        w.put("\n")
        for t in tables_of[gid]:
            w.put(f"\n**Table {w.table_no[t['id']]}.** ")
            w.inline(t["caption"], {"section": sec, "paragraph": gid})
            w.put("\n\n| " + " | ".join(c.replace("|", "\\|") for c in t["columns"]) + " |\n")
            w.put("|" + "---|" * len(t["columns"]) + "\n")
            for r in t["rows"]:
                a = w.pos
                w.put("| ")
                for i, cell in enumerate(r["cells"]):
                    if i:
                        w.put(" | ")
                    w.inline(cell, {"section": sec, "paragraph": gid, "table": t["id"]}, escape_bars=True)
                w.put(" |")
                record(r["fact"], None, sec, gid, a, w.pos, "table", t["id"])
                w.put("\n")
    refs = []
    if w.cite_no:
        w.put("\n## References\n\n")
        for pid, n in sorted(w.cite_no.items(), key=lambda x: x[1]):
            c = world["papers"][pid]
            w.put(f"[{n}] {', '.join(c['authors'])}. {c['title']}. {c['venue']}, {c['year']}.\n")
            refs.append({"number": n, "paper": pid})
    return {"text": "".join(w.parts), "paragraphs": paragraphs, "spans": spans, "numbers": w.numbers,
            "references": refs}


def _paper(draft: dict[str, Any], world: dict[str, Any], status: str, probs: list[Problem],
           repairs: list[str]) -> dict[str, Any]:
    paper = world["papers"].get(draft.get("paper"), {})
    return {"format": FORMAT, "paper": draft.get("paper"), "title": paper.get("title", ""),
            "authors": list(paper.get("authors", [])), "year": paper.get("year", 0), "venue": paper.get("venue", ""),
            "plan_sha256": draft.get("plan_sha256", ""), "writer": draft.get("writer", {}), "status": status,
            "problems": [p.to_dict() for p in probs], "repairs": repairs,
            "text": "", "paragraphs": [], "spans": [], "numbers": [], "references": []}


def fill(draft: dict[str, Any], plan: dict[str, Any], world: dict[str, Any], repairs: list[str] | None = None,
         ) -> dict[str, Any]:
    """The checked paper (paper.schema.json). Raises ValueError when the draft has errors (see problems())."""
    probs = problems(draft, plan, world)
    errs = [p for p in probs if p.level == "error"]
    if errs:
        raise ValueError("draft has errors:\n" + "\n".join(map(str, errs)))
    out = _paper(draft, world, "ok", probs, list(repairs or []))
    out.update(_markdown(draft, plan, world))
    return out


def run(draft: dict[str, Any], plan: dict[str, Any], world: dict[str, Any], repair: Repair | None = None,
        ) -> dict[str, Any]:
    """Check, repair each failed paragraph once (only when every error is one the writer can fix), recheck, fill.
    The result is always a paper (paper.schema.json): status ok, or failed with the problems left."""
    draft = copy.deepcopy(draft)
    probs = problems(draft, plan, world)
    errs = [p for p in probs if p.level == "error"]
    repairs: list[str] = []
    if errs and repair is not None and all(p.paragraph for p in errs):
        by_par: dict[str, list[Problem]] = defaultdict(list)
        for p in errs:
            by_par[p.paragraph].append(p)
        for para in draft["paragraphs"]:
            if para["id"] in by_par and para["attempt"] < 2:
                para["text"] = repair(para["text"], by_par[para["id"]])
                para["attempt"] = 2
                repairs.append(para["id"])
        if repairs:
            probs = problems(draft, plan, world)
            errs = [p for p in probs if p.level == "error"]
    if errs:
        return _paper(draft, world, "failed", probs, repairs)
    return fill(draft, plan, world, repairs)
