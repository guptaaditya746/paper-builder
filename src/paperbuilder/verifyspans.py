"""Verify step 7a: does every planted span of a checked paper really state its fact (docs/verifyspans.md).

    verdicts = verify(paper, world, plan, caller, notes)       # one verdicts file (verdicts.schema.json)
    rates([verdicts, ...])                                     # fact recall and claim rate with exact 95% intervals
    export_labels(verdict_files, papers, path, world=, plans=) # a CSV for hand labels; agreement(path) reads it back

Per span, in this order (docs/verdicts.md):
1. gates(span, paper, world, plan): code checks of the span text against the world, by name and alias matching
   and the printed numbers. Which gates apply depends on the fact kind and the part (table in docs/verifyspans.md).
2. the verifier model (role "verifier", prompt prompts/verify_span_v1.md, output verdicts.schema.json
   $defs/model_answer), only for spans that pass every gate. It gets the fact in plain words (built here by code
   from the world), the span and its paragraph (for a table row: the caption, the header and the row).
3. one verdict: verified (every gate ok, subject, measure and value all "yes", evidence found inside the span),
   failed (a gate failed or an answer is "no"), unclear (anything else, e.g. evidence that is not in the span).

Provenance: the number gate (raw numbers read with text.numbers_in, compared at their printed precision) and the
three-field verifier (subject / measure / value, "a correct number attached to the wrong measure is no") follow
paperfactory/numspans.py (thesis repo, services/paper-factory: canon, numbers_in, gate, VER3_SYS). kappa() is
adapted from paperfactory/labels.py (Cohen's kappa on the items both raters labeled). Thesis-repo imports
(thesis_scorer, repo_paths, packs fields) are left out; stats.clopper_pearson gives the exact intervals.
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from paperbuilder import files, formats, llm
from paperbuilder.facts import decimals_of, report_decimals
from paperbuilder.stats import clopper_pearson
from paperbuilder.text import canon, norm_text, numbers_in
from paperbuilder.write import number_text, spread_decimals

FORMAT = "paperbuilder.verdicts/1"
PROMPT = "verify_span_v1"
PROMPT_FILE = Path(__file__).resolve().parent / "prompts" / f"{PROMPT}.md"
SYSTEM = "You check whether one span of a paper states one given fact. Answer with one JSON object only."
STEP = "verify-span"
GATES = ("subject_named", "measure_named", "setting_fits", "year_fits", "kind_fits", "numbers_match",
         "direction_fits", "cites_paper", "stance_fits")
YEAR = re.compile(r"^(?:19|20)\d\d$")
STRICT_LEVELS = {"explicit", None}       # name gates bind only here; other levels leave names to the verifier
STANCE_WORDS = {
    "agrees": r"agree\w*|consistent with|in line with|confirm\w*|support\w*|matches|matching|corroborat\w*|"
              r"echo\w*|replicat\w*|similar to|as (?:also )?(?:reported|found|shown) (?:by|in)",
    "disagrees": r"disagree\w*|differ\w*|contrast\w*|contradict\w*|unlike|at odds|conflict\w*|dispute\w*|"
                 r"challeng\w*|cannot confirm|does not hold|fails? to (?:confirm|replicate)|whereas|in contrast",
}
CITE = re.compile(r"\[(\d+(?:\s*[,;]\s*\d+)*)\]")
TABLE_REF = re.compile(r"\bTables?\s+\d+")
COUNT_PHRASE = re.compile(r"\b\d+\s+(?:of them\s+|studies\s+)?(?:improve|show no effect|worsen)\w*", re.I)


# ------------------------------------------------------------------ names
@dataclass(frozen=True)
class Names:
    """Every entity name and alias of the world, matched whole-word, case-exact except the first character
    (text.find_mentions rules). A name that two entities share is never matched."""
    by_key: dict[str, str]
    regex: re.Pattern[str] | None
    digit_names: re.Pattern[str] | None       # names that hold a digit ("16-core server"): blanked before numbers

    @staticmethod
    def of(world: dict[str, Any]) -> Names:
        seen: dict[str, set[str]] = {}
        for eid, e in world["entities"].items():
            for n in [e.get("name"), *e.get("aliases", [])]:
                if n:
                    k = _key(n)
                    seen.setdefault(k, set()).add(eid)
        by_key = {k: next(iter(v)) for k, v in seen.items() if len(v) == 1}
        if not by_key:
            return Names({}, None, None)
        alts = "|".join(("[" + re.escape(k[0]) + re.escape(k[0].upper()) + "]" + re.escape(k[1:])) if k[0].isalpha()
                        else re.escape(k) for k in sorted(by_key, key=len, reverse=True))
        dig = sorted({n for e in world["entities"].values() for n in [e.get("name"), *e.get("aliases", [])]
                      if n and any(c.isdigit() for c in n)}, key=len, reverse=True)
        return Names(by_key, re.compile(rf"(?<!\w)(?:{alts})(?!\w)(?![-.]\d)"),
                     re.compile("|".join(map(re.escape, dig)), re.IGNORECASE) if dig else None)

    def found(self, text: str) -> list[tuple[str, str]]:
        """(entity id, surface) of every name in text, leftmost-longest, in order."""
        if self.regex is None:
            return []
        return [(self.by_key[_key(m.group())], m.group()) for m in self.regex.finditer(norm_text(text))]


def _key(name: str) -> str:
    n = norm_text(name)
    return n[:1].lower() + n[1:]


def _entity(world: dict[str, Any], ref: Any) -> dict[str, Any] | None:
    if not isinstance(ref, str):
        return None
    if ref in world["entities"]:
        return world["entities"][ref]
    return next((e for e in world["entities"].values() if e.get("name") == ref), None)


def _name(world: dict[str, Any], ref: Any) -> str:
    e = _entity(world, ref)
    return e["name"] if e else str(ref)


# ------------------------------------------------------------------ what a span must state
@dataclass
class Num:
    label: str            # "value", "spread", "runs", "change", "studies.improves", ...
    value: float
    decimals: int         # the printed precision it needs at least
    percent: bool = False  # a fraction that may be printed as a percent (0.9 as 90)


@dataclass
class Target:
    """What one span must state, read from the world and the plan."""
    kind: str                                   # result, comparison, setup, citation, claim
    fid: str
    part: int | None
    form: str                                   # sentence | table
    subjects: list[str] | None = None           # entity ids that must be named; None: the gate does not apply
    measure: str | None = None                  # measure entity id; None: the gate does not apply
    setting: tuple[set[str], set[str]] | None = None   # (allowed entity ids, setting kinds); None: does not apply
    numbers: list[Num] | None = None            # None: the gate does not apply
    main: str | None = None                     # the label of the number that must be there ("value", "change")
    direction: dict[str, Any] | None = None     # claims: {"op", "direction" | "item", "better"}
    cite_no: int | None = None                  # citation facts: the reference number of the cited paper
    stance: str | None = None                   # citation facts: agrees | disagrees | neutral
    level: str | None = None                    # the planned difficulty level (name gates bind only on explicit)
    setting_ids: dict[str, list[str]] | None = None   # kind -> the fact's own setting entities, per context field
    setting_required: bool = False              # study facts: every setting entity must be named (explicit level)
    year: int | None = None                     # the study's year: a year in the span must be this one
    year_required: bool = False                 # study facts: the year must be stated
    study_kind: str | None = None               # study facts: lab | simulation | deployment
    words: dict[str, str | None] = field(default_factory=dict)   # the fact in plain words, for the verifier
    problem: str | None = None                  # an id that is neither a world fact nor a plan claim


def _subject_key(world: dict[str, Any], about: dict[str, Any]) -> str:
    for k in world.get("schema", {}).get("result_about", []):
        if k in about:
            return k
    return next(iter(about))


def _own_decimals(v: float) -> int:
    v = float(v)
    return 0 if v.is_integer() else min(decimals_of(v), report_decimals(v, sig=6))


def _result_numbers(world: dict[str, Any], f: dict[str, Any]) -> list[Num]:
    d = f.get("decimals")
    out = [Num("value", f["value"], d if d is not None else _own_decimals(f["value"])),
           Num("spread", f["spread"], spread_decimals(f["spread"], d) if d is not None else _own_decimals(f["spread"]))]
    runs = world["studies"].get(f.get("study"), {}).get("runs")
    if runs is not None:
        out.append(Num("runs", runs, 0))
    return out


def _fmt(n: Num) -> str:
    return number_text(n.value, decimals=n.decimals if n.decimals else None)


def _result_words(world: dict[str, Any], f: dict[str, Any], part: int | None) -> dict[str, str | None]:
    key = _subject_key(world, f["about"])
    subject = _name(world, f["about"][key]) + (f" without {_name(world, f['without'])}" if f.get("without") else "")
    setting = ", ".join(_name(world, v) for k, v in f["about"].items() if k != key) or None
    nums = {n.label: n for n in _result_numbers(world, f)}
    u = "%" if f["unit"] == "%" else f" {f['unit']}"
    value = f"{_fmt(nums['value'])}{u} (standard deviation {_fmt(nums['spread'])}{u}"
    value += f", over {_fmt(nums['runs'])} runs)" if "runs" in nums else ")"
    if part == 1:
        value = f"not in this part: the other part gives {value}"
    return {"subject": subject, "measure": _name(world, f["measure"]), "setting": setting, "value": value}


def _claim_target(world: dict[str, Any], st: dict[str, Any], q: dict[str, Any] | None, t: Target) -> None:
    """Subject, measure, direction and numbers of an op-shaped claim (as write.claim_words words it)."""
    qa = (q or {}).get("about", {})
    about = dict(st.get("about") or qa)
    mkey = world.get("schema", {}).get("measure_kind", "measure")
    mref = about.pop(mkey, None) or about.pop("measure", None)
    m = _entity(world, mref)
    better = (m or {}).get("fields", {}).get("better", "higher")
    t.measure = m["id"] if m else None
    nums: list[Num] = []
    if st.get("op") == "compare":
        against = st.get("against") or (q or {}).get("answer", {}).get("against", {})
        keys = [k for k in about if k in against] or list(about)[:1]
        subj = [about[k] for k in keys]
        ents = [_entity(world, s) for s in subj]
        t.subjects = [e["id"] for e in ents if e]
        other = (f"{', '.join(_name(world, s) for s in subj)} without {_name(world, against['without'])}"
                 if "without" in against else ", ".join(_name(world, v) for v in against.values()) or "the alternative")
        setting = ", ".join(_name(world, v) for k, v in about.items() if k not in keys) or None
        d = st["direction"]
        good, bad = ("lower", "higher") if better == "lower" else ("higher", "lower")
        word = {"improves": f"{good} (better)", "worsens": f"{bad} (worse)", "no_effect": "about the same"}.get(
            d, "mixed")
        value = f"direction: {', '.join(_name(world, s) for s in subj)} gives {word} {_name(world, mref)} than {other}"
        for k in ("improves", "no_effect", "worsens"):
            if "studies" in st:
                nums.append(Num(f"studies.{k}", int(st["studies"].get(k, 0)), 0))
        if "studies" in st:
            n = st["studies"]
            value += (f"; of the studies, {n.get('improves', 0)} improve, {n.get('no_effect', 0)} show no effect and "
                      f"{n.get('worsens', 0)} worsen")
        if st.get("pooled_change"):
            v = float(st["pooled_change"]["value"])
            dec = (q or {}).get("decimals", {}).get("pooled_change.value")
            nums.append(Num("pooled_change", abs(v), dec if dec is not None else _own_decimals(abs(v))))
            value += (f"; pooled change {number_text(abs(v), decimals=dec)}% "
                      f"{'lower' if v < 0 else 'higher' if v > 0 else 'different'}")
        t.direction = {"op": "compare", "direction": d, "better": better}
        t.words = {"subject": f"{', '.join(_name(world, s) for s in subj)} (compared with {other})",
                   "measure": _name(world, mref), "setting": setting, "value": value}
    elif st.get("op") == "best":
        e = _entity(world, st.get("item"))
        t.subjects = [e["id"]] if e else []
        among = (q or {}).get("answer", {}).get("among", "approach").replace("_", " ")
        scope = "reported so far" if st.get("over") == "all" else "this paper tests"
        top = "lowest" if better == "lower" else "highest"
        t.direction = {"op": "best", "item": st.get("item"), "better": better}
        t.words = {"subject": _name(world, st.get("item")), "measure": _name(world, mref),
                   "setting": ", ".join(_name(world, v) for v in about.values()) or None,
                   "value": f"direction: the {top} (best) {_name(world, mref)} among the {among} options {scope}"}
    t.numbers = nums


def target(span: dict[str, Any], paper: dict[str, Any], world: dict[str, Any], plan: dict[str, Any]) -> Target:
    """What the span must state. Gates that do not apply stay None (see docs/verifyspans.md)."""
    sid, part, form = span["id"], span.get("part"), span.get("form", "sentence")
    claims = {c["id"]: c for c in plan.get("author_claims", [])}
    facts = {f["id"]: f for f in world["facts"]}
    questions = {q["id"]: q for q in world.get("questions", [])}
    if span["kind"] == "claim" or sid in claims:
        c = claims.get(sid)
        t = Target("claim", sid, part, form)
        if c is None:
            t.problem = f"{sid} is not a claim of the plan of {plan.get('paper')}"
            return t
        _claim_target(world, c["statement"], questions.get(c["question"]), t)
        return t
    f = facts.get(sid)
    if f is None:
        return Target("result", sid, part, form, problem=f"{sid} is not a fact of the world")
    k = f["kind"]
    if k == "author_claim":
        t = Target("claim", sid, part, form)
        _claim_target(world, f["statement"], questions.get((f.get("questions") or [None])[0]), t)
        return t
    t = Target(k, sid, part, form, level=span.get("level") if form == "sentence" else "explicit")
    if k == "result":
        key = _subject_key(world, f["about"])
        subj = [f["about"][key]] + ([f["without"]] if f.get("without") else [])
        t.subjects = None if part == 2 else [s for s in subj if s in world["entities"]]
        t.measure = None if part == 1 else f["measure"]
        kinds = {world["entities"][v]["kind"] for kk, v in f["about"].items() if kk != key and v in world["entities"]}
        t.setting = (set(f["about"].values()), kinds)
        t.setting_ids = {world["entities"][v]["kind"]: [v] for kk, v in f["about"].items()
                         if kk != key and v in world["entities"]}
        t.year = world["studies"].get(f.get("study"), {}).get("year")
        t.numbers = _result_numbers(world, f)
        t.main = None if part == 1 else "value"
        t.words = _result_words(world, f, part)
    elif k == "comparison":
        a, b = (facts[x] for x in f["results"])
        diff = [kk for kk in a["about"] if a["about"].get(kk) != b["about"].get(kk)]
        subj = [a["about"][kk] for kk in diff] + [b["about"][kk] for kk in diff if kk in b["about"]]
        subj += [x for x in (a.get("without"), b.get("without")) if x]
        if not diff and not subj:
            subj = [a["about"][_subject_key(world, a["about"])]]
        t.subjects = None if part == 2 else [s for s in dict.fromkeys(subj) if s in world["entities"]]
        t.measure = None if part == 1 else a["measure"]
        same = [kk for kk in a["about"] if kk not in diff]
        t.setting = (set(a["about"].values()) | set(b["about"].values()),
                     {world["entities"][a["about"][kk]]["kind"] for kk in same if a["about"][kk] in world["entities"]})
        t.setting_ids = {world["entities"][a["about"][kk]]["kind"]: [a["about"][kk]] for kk in same
                         if a["about"][kk] in world["entities"]}
        t.year = world["studies"].get(a.get("study"), {}).get("year")
        v = float(f["change"]["value"])
        t.numbers = [Num("change", abs(v), _own_decimals(abs(v)))]
        t.main = None if part == 1 else "change"
        name = lambda r: ", ".join(_name(world, r["about"][kk]) for kk in diff) or _name(  # noqa: E731
            world, r["about"][_subject_key(world, r["about"])])
        word = "lower" if v < 0 else "higher" if v > 0 else "different"
        value = f"{number_text(abs(v))}% {word} for {name(a)} than for {name(b)}"
        t.words = {"subject": f"{name(a)} against {name(b)}", "measure": _name(world, a["measure"]),
                   "setting": ", ".join(_name(world, a["about"][kk]) for kk in same) or None,
                   "value": f"not in this part: the other part gives {value}" if part == 1 else value}
    elif k == "setup":
        t.subjects = None if part == 2 else ([f["entity"]] if f["entity"] in world["entities"] else [])
        val = f["value"]
        numeric = isinstance(val, (int, float)) and not isinstance(val, bool)
        e = _entity(world, f["entity"]) or {}
        spec = world.get("schema", {}).get("kinds", {}).get(e.get("kind"), {}).get(f["field"], {})
        fraction = isinstance(spec, dict) and spec.get("type") == "fraction"
        if numeric:
            t.numbers = [Num("value", val, _own_decimals(val), percent=fraction)]
            t.main = None if part == 1 else "value"
        shown = number_text(val) if numeric else str(val)
        if fraction and numeric:
            shown += f" (may be written as {canon(str(Decimal(str(val)) * 100))}%)"
        t.words = {"subject": _name(world, f["entity"]), "measure": f["field"].replace("_", " "), "setting": None,
                   "value": f"not in this part: the other part gives {shown}" if part == 1 else shown}
    elif k == "study":
        from paperbuilder.studies import KIND_WORDS
        ids = [e for v in f["setting"].values() for e in v]
        t.setting = (set(ids), {world["entities"][e]["kind"] for e in ids if e in world["entities"]})
        t.setting_ids = {k2: list(v) for k2, v in f["setting"].items()}
        t.setting_required = t.level in STRICT_LEVELS
        t.year, t.year_required = int(f["year"]), True
        t.study_kind = f["study_kind"]
        t.numbers = [Num("runs", f["runs"], 0), Num("year", f["year"], 0)]
        t.main = "runs"
        where = " and ".join(_name(world, e) for e in ids)
        t.words = {"subject": "the study of this paper", "measure": "how and where the study ran",
                   "setting": where, "value": f"{KIND_WORDS[f['study_kind']]}; {f['runs']} runs per setting; "
                                              f"carried out in {f['year']}"}
    elif k == "citation":
        refs = {r["paper"]: r["number"] for r in paper.get("references", [])}
        t.cite_no = refs.get(f["cites"])
        t.stance = f["stance"]
        t.subjects = []
        t.numbers = []
        cited = world["papers"].get(f["cites"], {})
        what = "the work as a whole"
        if f.get("result") and f["result"] in facts:
            r = facts[f["result"]]
            w = _result_words(world, r, None)
            what = f"its {w['measure']} result for {w['subject']}" + (f" on {w['setting']}" if w["setting"] else "")
        stance = {"agrees": "agrees with the cited work", "disagrees": "disagrees with the cited work",
                  "neutral": "neutral: cites it without judging it"}[f["stance"]]
        t.words = {"subject": f"the cited work, reference [{t.cite_no}] ({cited.get('title', f['cites'])}, "
                              f"{cited.get('year', '')})", "measure": f"what it is cited for: {what}",
                   "setting": None, "value": f"stance: {stance}"}
    return t


# ------------------------------------------------------------------ where the span sits
def span_text(paper: dict[str, Any], span: dict[str, Any]) -> str:
    return paper["text"][span["start"]:span["end"]]


def table_head(paper: dict[str, Any], span: dict[str, Any]) -> str:
    """For a table row: its caption line and header line (the rows' own text excluded)."""
    text = paper["text"]
    a = text.rfind("\n**Table ", 0, span["start"])
    if a < 0:
        return ""
    lines = [x for x in text[a + 1:span["start"]].split("\n") if x.strip()]
    return "\n".join(lines[:3])          # caption, header, separator


def context(paper: dict[str, Any], span: dict[str, Any]) -> str:
    """The paragraph the verifier reads: the span's paragraph, or for a table row the caption, header and row."""
    if span.get("form") == "table":
        return table_head(paper, span) + "\n" + span_text(paper, span)
    p = next((x for x in paper.get("paragraphs", []) if x["id"] == span["paragraph"]), None)
    return paper["text"][p["start"]:p["end"]] if p else span_text(paper, span)


# ------------------------------------------------------------------ gates
def _gate(name: str, ok: bool, detail: str, binding: bool = True) -> dict[str, Any]:
    g = {"name": name, "ok": bool(ok), "detail": detail}
    if not binding:
        g["binding"] = False
    return g


def binding(g: dict[str, Any]) -> bool:
    return g.get("binding", True)


def stances(text: str) -> set[str]:
    """Stance words in a citation span: agrees, disagrees (a negated agree word reads as disagrees)."""
    t = norm_text(text)
    out = set()
    for kind, pat in STANCE_WORDS.items():
        for m in re.finditer(rf"\b(?:{pat})\b", t, re.I):
            before = " ".join(t[:m.start()].split()[-3:])
            neg = bool(NEGATION.search(before))
            out.add(("disagrees" if kind == "agrees" else "agrees") if neg else kind)
    return out


def _and(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def number_hits(text: str, names: Names, keep_names: bool = False) -> list[str]:
    """The raw numbers in text, as printed: entity names that hold digits ("16-core server"), citation brackets
    ("[2]") and table references ("Table 1") are blanked first. keep_names: name digits stay (a number inside a
    name still counts for its own fact: "the 24-core VM has 24 cores" states cores = 24)."""
    t = norm_text(text).replace("\\|", " |")
    for rx in ((CITE, TABLE_REF) if keep_names else (names.digit_names, CITE, TABLE_REF)):
        if rx is not None:
            t = rx.sub(lambda m: " " * len(m.group()), t)
    return [t[a:b].lstrip("-") for a, b, _ in numbers_in(t)]


def matches(raw: str, n: Num) -> bool:
    """raw (as printed) is n at its printed precision: the decimals printed are at least n's precision, and n
    rounded to them reads as raw. Signs are ignored (a change is printed as its size). A fraction may be a percent."""
    c = canon(raw)
    if c is None:
        return False
    k = len(raw.replace(",", "").split(".")[1]) if "." in raw else 0
    vals = [abs(float(n.value))]
    if n.percent:
        vals.append(float(Decimal(str(abs(n.value))) * 100))
    for v in vals:
        need = n.decimals if v == abs(float(n.value)) else _own_decimals(v)
        if k >= need and canon(f"{v:.{k}f}") == canon(c.lstrip("-")):
            return True
    return False


DIR_WORDS = {
    "lower": r"lower\w*|less|fewer|reduc\w*|decreas\w*|cuts?|cutting|shorter|smaller|drops?|dropped|below|shrinks?",
    "higher": r"higher|more|greater|increas\w*|raises?|raised|larger|longer|above|grows?|boosts?",
    "improves": r"improv\w*|better|outperform\w*|beats?|superior|wins?|advantage",
    "worsens": r"worse\w*|degrad\w*|hurts?|inferior|underperform\w*",
    "no_effect": r"(?:about|roughly|nearly|almost|essentially) the same|the same [\w\s-]{0,30}?as|similar\w*|comparabl\w*|"
                 r"on par|no (?:significant |clear |measurable |real )?"
                 r"(?:difference|effect|change|gain)|indistinguishabl\w*|equal\w*|unchanged",
}
NEGATION = re.compile(r"\b(?:not|no|never|neither|nor|cannot)\b|n't\b", re.I)


def directions(text: str, better: str) -> list[tuple[str, str]]:
    """(direction, word) for every direction word in a compare claim: improves, worsens or no_effect. "lower" is
    improves for a lower-is-better measure. A word with a negation up to three words before it counts as no_effect
    ("does not reduce"). Study-count phrases ("3 improve, 1 show no effect") are left out."""
    t = COUNT_PHRASE.sub(" ", norm_text(text))
    out = []
    for kind, pat in DIR_WORDS.items():
        for m in re.finditer(rf"\b(?:{pat})\b", t, re.I):
            d = kind
            if kind in ("lower", "higher"):
                d = "improves" if (kind == "lower") == (better == "lower") else "worsens"
            if d != "no_effect":
                before = " ".join(t[:m.start()].split()[-3:])
                if NEGATION.search(before):
                    d = "no_effect"
            out.append((d, m.group()))
    return out


BEST = {"higher": (r"highest|best|top|most|largest|greatest|leading|outperforms? all|beats? all|unmatched|beats?",
                   r"lowest|worst|least|smallest|weakest"),
        "lower": (r"lowest|best|top|smallest|least|fewest|leading|outperforms? all|beats? all|unmatched|beats?",
                  r"highest|worst|most|largest|greatest")}


def gates(span: dict[str, Any], paper: dict[str, Any], world: dict[str, Any], plan: dict[str, Any],
          names: Names | None = None, t: Target | None = None) -> list[dict[str, Any]]:
    """The code gates that apply to this span (docs/verifyspans.md), in the order of GATES."""
    names = names or Names.of(world)
    t = t or target(span, paper, world, plan)
    if t.problem:
        return []
    text = span_text(paper, span)
    seen_text = (table_head(paper, span) + "\n" + text) if span.get("form") == "table" else text
    found = names.found(seen_text)
    ids = [e for e, _ in found]
    out = []
    strict = t.level in STRICT_LEVELS
    # citations: the cited paper and the stance, by code
    if t.kind == "citation":
        cited = [int(x) for m in CITE.finditer(text) for x in re.split(r"\s*[,;]\s*", m.group(1))]
        ok = t.cite_no is not None and t.cite_no in cited
        out.append(_gate("cites_paper", ok, f"cites [{t.cite_no}]" if ok else
                         f"the span does not hold the reference [{t.cite_no}] of the cited paper"
                         + (f" (it holds {', '.join(f'[{c}]' for c in cited)})" if cited else "")))
        found_st = stances(text)
        if t.stance == "neutral":
            out.append(_gate("stance_fits", not found_st, "no agree or disagree words, as planned (neutral)"
                             if not found_st else f"reads as {_and(sorted(found_st))}; planned: neutral"))
        elif found_st == {t.stance}:
            out.append(_gate("stance_fits", True, f"reads as {t.stance}, as planned"))
        elif found_st:
            out.append(_gate("stance_fits", False, f"reads as {_and(sorted(found_st))}; planned: {t.stance}"))
        # no stance words for an agrees/disagrees citation: no gate, the verifier judges the stance
        return out
    # subject_named (binding on explicit facts and claims; advisory on other levels)
    if t.subjects is not None:
        missing = [s for s in t.subjects if s not in ids]
        want = [_name(world, s) for s in t.subjects]
        if not t.subjects:
            out.append(_gate("subject_named", False, "the fact's subject is not an entity of the world"))
        elif missing:
            out.append(_gate("subject_named", False, f"no name or alias of {_and([_name(world, s) for s in missing])}"
                             f" in the span" + ("" if strict else f" (advisory: the fact is {t.level})"), strict))
        else:
            out.append(_gate("subject_named", True, f"names {_and(want)}"))
    # measure_named
    if t.measure is not None:
        mkind = (world["entities"].get(t.measure) or {}).get("kind", "measure")
        others = list(dict.fromkeys(e for e in ids if e != t.measure and world["entities"][e]["kind"] == mkind))
        mname = _name(world, t.measure)
        if t.measure not in ids:
            out.append(_gate("measure_named", False, f"no name or alias of {mname} in the span"
                             + (f"; it names {_and([_name(world, e) for e in others])}" if others else "")
                             + ("" if strict or others else f" (advisory: the fact is {t.level})"),
                             strict or bool(others)))
        elif others:
            out.append(_gate("measure_named", False, f"names {mname} but also {_and([_name(world, e) for e in others])}"))
        else:
            out.append(_gate("measure_named", True, f"names {mname}"))
    # setting_fits
    if t.setting is not None:
        allowed, kinds = t.setting
        wrong = list(dict.fromkeys(e for e in ids if world["entities"][e]["kind"] in kinds and e not in allowed))
        own = list(dict.fromkeys(e for e in ids if world["entities"][e]["kind"] in kinds and e in allowed))
        per = t.setting_ids or {}
        missing = {k: [e for e in v if e not in ids] for k, v in per.items()}
        missing = {k: v for k, v in missing.items() if v}
        fields = "; ".join(f"{k}: " + (f"names {_and([_name(world, e) for e in v if e in ids])}"
                                       if not missing.get(k) else
                                       f"{_and([_name(world, e) for e in missing[k]])} not named")
                           for k, v in per.items())
        if wrong:
            out.append(_gate("setting_fits", False, f"names {_and([_name(world, e) for e in wrong])}, which is not "
                             f"the setting of {t.fid}" + (f" ({fields})" if fields else "")))
        elif missing and t.setting_required:
            out.append(_gate("setting_fits", False, f"the setting is not complete: {fields}"))
        elif own or per:
            out.append(_gate("setting_fits", True, (fields or f"names {_and([_name(world, e) for e in own])}")
                             + (" (a setting not named may be given by the paragraph)" if missing else "")))
        else:
            out.append(_gate("setting_fits", True, "no other workload or condition named"))
    # year_fits
    if t.year is not None:
        own = [n for n in (t.numbers or []) if n.label != "year"]      # a value such as a spread of 2072 is no year
        years = [r for r in number_hits(text, names) if YEAR.match(r) and not any(matches(r, n) for n in own)]
        wrong_y = [y for y in years if int(y) != t.year]
        if wrong_y:
            out.append(_gate("year_fits", False, f"says {_and(wrong_y)}; the study of {t.fid} is from {t.year}"))
        elif t.year_required and not years:
            out.append(_gate("year_fits", False, f"no year in the span; the study is from {t.year}"))
        elif years:
            out.append(_gate("year_fits", True, f"{t.year}, as in the world"))
    # kind_fits (study facts)
    if t.study_kind is not None:
        from paperbuilder.studies import kinds_in
        found = kinds_in(text)
        other = sorted(k for k in found if k != t.study_kind)
        if other:
            out.append(_gate("kind_fits", False, f"{_and([repr(w) for k in other for w in found[k]])} reads as "
                             f"{_and(other)}; the study is {t.study_kind}"))
        elif t.study_kind not in found:
            out.append(_gate("kind_fits", False, f"no word that says the study is {t.study_kind}"))
        else:
            out.append(_gate("kind_fits", True, f"{_and([repr(w) for w in found[t.study_kind]])}: {t.study_kind}, "
                             "as planned"))
    # numbers_match
    if t.numbers is not None:
        raws = number_hits(text, names)
        with_names = number_hits(text, names, keep_names=True)
        bad = [r for r in raws if not any(matches(r, n) for n in t.numbers)
               and not (t.year is not None and YEAR.match(r))]       # years: year_fits judges them
        main = next((n for n in t.numbers if n.label == t.main), None)
        listed = ", ".join(f"{n.label} {_fmt(n)}" for n in t.numbers) or "none"
        if bad:
            out.append(_gate("numbers_match", False, f"{_and(bad)} {'is' if len(bad) == 1 else 'are'} not "
                             f"{'a number' if len(bad) == 1 else 'numbers'} of {t.fid} (its numbers: {listed})"))
        elif main is not None and not any(matches(r, main) for r in with_names):
            out.append(_gate("numbers_match", False, f"the {main.label} of {t.fid} ({_fmt(main)}) is not in the span"))
        elif raws:
            out.append(_gate("numbers_match", True, f"{_and(raws)} as in the world"))
        else:
            out.append(_gate("numbers_match", True, "no numbers in the span"))
    # direction_fits
    if t.direction is not None:
        better = t.direction["better"]
        if t.direction["op"] == "compare":
            want = t.direction["direction"]
            got = directions(text, better)
            kinds_got = {d for d, _ in got}
            words = ", ".join(f"'{w}'" for _, w in got)
            if not got:
                out.append(_gate("direction_fits", False, f"no direction word in the span; planned: {want}"))
            elif kinds_got == {want}:
                out.append(_gate("direction_fits", True, f"{words} is {want} for a {better}-is-better measure, as "
                                 "planned"))
            else:
                out.append(_gate("direction_fits", False, f"{words} reads as {_and(sorted(kinds_got))} for a "
                                 f"{better}-is-better measure; planned: {want}"))
        else:
            good, bad = BEST[better]
            tt = norm_text(text)
            g = [m.group() for m in re.finditer(rf"\b(?:{good})\b", tt, re.I)]
            b = [m.group() for m in re.finditer(rf"\b(?:{bad})\b", tt, re.I)]
            if g and not b:
                out.append(_gate("direction_fits", True, f"'{g[0]}' says best for a {better}-is-better measure, as "
                                 "planned"))
            else:
                out.append(_gate("direction_fits", False, (f"'{b[0]}' says the opposite of best for a "
                                 f"{better}-is-better measure" if b else "no word that says best") + "; planned: best"))
    return out


# ------------------------------------------------------------------ the verifier call
def model_schema() -> dict[str, Any]:
    s = formats.schema("verdicts")
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **s["$defs"]["model_answer"],
            "$defs": {"triple": s["$defs"]["triple"]}}


def model_input(span: dict[str, Any], paper: dict[str, Any], t: Target) -> dict[str, Any]:
    """The verifier's input fields (prompt verify_span_v1)."""
    other = None
    if t.part:
        o = next((s for s in paper["spans"] if s["id"] == span["id"] and s.get("part") == 3 - t.part), None)
        other = span_text(paper, o) if o else None
    return {"kind": t.kind, "part": f"part {t.part} of 2" if t.part else "whole", "fact": t.words,
            "span": span_text(paper, span), "paragraph": context(paper, span), "other_part": other}


def render(item: dict[str, Any]) -> str:
    """The verifier's prompt: prompts/verify_span_v1.md with the input fields (one JSON object) filled in."""
    return PROMPT_FILE.read_text(encoding="utf-8").replace("{{input}}", json.dumps(item, ensure_ascii=False))


def evidence_in(evidence: str | None, span: str) -> bool:
    """Whether evidence is found inside the span (one normalization: quotes, dashes, spaces; case-blind)."""
    if not evidence or not evidence.strip():
        return False
    e = norm_text(evidence.replace("\\|", "|")).lower().strip(" .")
    return bool(e) and e in norm_text(span.replace("\\|", "|")).lower()


# ------------------------------------------------------------------ verdict
WHAT = {"subject": "its subject", "measure": "its measure", "value": "its value"}


def decide(gs: list[dict[str, Any]], answer: dict[str, Any] | None, span: str, asked: bool,
           problem: str | None = None, kind: str | None = None) -> tuple[str, list[str]]:
    """(verdict, reasons): the rule of docs/verdicts.md."""
    if problem:
        return "unclear", [problem]
    bad = [g for g in gs if not g["ok"] and binding(g)]
    if bad:
        return "failed", [f"{g['name'].replace('_', ' ')}: {g['detail']}" for g in bad]
    if kind == "citation" and not asked:
        return "verified", []                    # cited paper and stance settled by code
    if not asked or answer is None:
        return "unclear", ["the verifier gave no valid answer"]
    fields = ("value",) if kind == "citation" else ("subject", "measure", "value")
    what = {"value": "its stance"} if kind == "citation" else WHAT
    reasons = [f"the verifier says the span does not state {what[k]}" for k in fields if answer[k] == "no"]
    if reasons:
        return "failed", reasons
    reasons = [f"the verifier is unsure whether the span states {what[k]}" for k in fields
               if answer[k] == "unclear"]
    if not evidence_in(answer.get("evidence"), span):
        reasons.append("the verifier's evidence is not found inside the span" if answer.get("evidence")
                       else "the verifier quoted no evidence")
    return ("unclear", reasons) if reasons else ("verified", [])


def verify(paper: dict[str, Any], world: dict[str, Any], plan: dict[str, Any], caller: llm.Caller,
           notes: list[str] | None = None) -> dict[str, Any]:
    """The verdicts file of one checked paper. notes (e.g. config.SAME_MODEL_NOTE) are copied, together with the
    caller's settings notes, into the file."""
    names = Names.of(world)
    role = caller.s.role("verifier")
    schema = model_schema()
    attempts = {p["id"]: p.get("attempt", 1) for p in paper.get("paragraphs", [])}
    spans = [s for s in paper.get("spans", []) if s["kind"] in ("fact", "claim")]

    def ask(t: Target, item: dict[str, Any]) -> dict[str, Any] | None:
        return caller("verifier", f"{STEP}:{paper['paper']}", SYSTEM, render(item), schema)

    def one(group: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """One fact or claim: a whole span, or every part of a distributed fact together. Each part keeps its own
        gates; a binding gate failed in any part fails the fact; the model sees all parts at once."""
        parts = [(s, target(s, paper, world, plan)) for s in group]
        gss = [gates(s, paper, world, plan, names, t) for s, t in parts]
        texts = [span_text(paper, s) for s, _ in parts]
        problem = next((t.problem for _, t in parts if t.problem), None)
        t0 = parts[0][1]
        all_gates = [g for gs in gss for g in gs]
        binding_ok = all(g["ok"] or not binding(g) for g in all_gates)
        if t0.kind == "citation":
            asked = not problem and binding_ok and not any(g["name"] == "stance_fits" for g in all_gates)
        else:
            asked = not problem and binding_ok
        answer = None
        if asked:
            if len(parts) > 1:
                whole = target({**group[0], "part": None}, paper, world, plan)
                item = model_input({**group[0], "part": None}, paper, whole)
                item["part"] = f"all {len(parts)} parts of one fact, read together"
                item["span"] = " … ".join(texts)
                item["paragraph"] = "\n\n".join(dict.fromkeys(context(paper, s) for s, _ in parts))
                item["other_part"] = None
            else:
                item = model_input(group[0], paper, t0)
            answer = ask(t0, item)
        joined = " … ".join(texts)
        verdict, reasons = decide(all_gates, answer, joined, asked, problem, t0.kind)
        return [{"span": {k: s.get(k) for k in ("kind", "id", "part", "paragraph", "start", "end")},
                 "gates": gs, "model": answer, "verdict": verdict, "reasons": reasons,
                 "attempt": attempts.get(s["paragraph"], 1)} for (s, _), gs in zip(parts, gss)]

    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for s in spans:
        # parts of one distributed fact form one group; claim copies in several paragraphs stay separate
        key = (s["id"], "parts") if s.get("part") else (s["id"], f"{s['paragraph']}:{s['start']}")
        groups.setdefault(key, []).append(s)
    ordered = [sorted(g, key=lambda s: s.get("part") or 0) for g in groups.values()]
    done = llm.pmap(one, ordered, workers=role.max_parallel)
    by_pos = {(v["span"]["paragraph"], v["span"]["start"]): v for vs in done for v in vs}

    out = {"format": FORMAT, "paper": paper["paper"],
           "verifier": {"provider": role.provider, "model": role.model, "prompt": PROMPT},
           "notes": list(dict.fromkeys([*(notes or []), *caller.s.notes])),
           "verdicts": [by_pos[(s["paragraph"], s["start"])] for s in spans]}
    errs = formats.validate(out, "verdicts")
    if errs:
        raise ValueError(f"verdicts of {paper['paper']} do not follow verdicts.schema.json: {errs[:3]}")
    return out


def _load(x: Any) -> Any:
    return json.loads(Path(x).read_text(encoding="utf-8")) if isinstance(x, (str, Path)) else x


def verdicts_name(paper_path: Path, pid: str) -> str:
    n = paper_path.name
    return "verdicts-" + n[len("paper-"):] if n.startswith("paper-") else f"verdicts-{pid}.json"


def verify_files(paper_paths: list[str | Path], world_path: str | Path, plans_path: str | Path,
                 out_dir: str | Path, caller: llm.Caller, notes: list[str] | None = None) -> list[Path]:
    """verify() for checked-paper files (paper-<x>.json -> out_dir/verdicts-<x>.json). plans_path holds the list of
    plans (or one plan). Returns the written paths."""
    world = _load(world_path)
    plans = _load(plans_path)
    by = {p["paper"]: p for p in (plans if isinstance(plans, list) else [plans])}
    out = []
    for pp in map(Path, paper_paths):
        paper = _load(pp)
        if paper["paper"] not in by:
            raise ValueError(f"{pp}: no plan for paper {paper['paper']} in {plans_path}")
        v = verify(paper, world, by[paper["paper"]], caller, notes)
        dest = Path(out_dir) / verdicts_name(pp, paper["paper"])
        files.write_json(dest, v)
        out.append(dest)
    return out


# ------------------------------------------------------------------ rates
def reason_keys(v: dict[str, Any]) -> list[str]:
    """Short, countable reasons of one verdict: a failed gate's name, "model: <field> no|unclear", "evidence not in
    span", "no model answer"."""
    if v["verdict"] == "verified":
        return []
    bad = [f"gate: {g['name']}" for g in v["gates"] if not g["ok"]]
    if bad:
        return bad
    m = v["model"]
    if m is None:
        return ["no model answer" if v["gates"] or not v["reasons"] else "unknown id"]
    keys = [f"model: {k} {m[k]}" for k in ("subject", "measure", "value") if m[k] != "yes"]
    if v["verdict"] == "unclear" and any("evidence" in r for r in v["reasons"]):
        keys.append("evidence not in span")
    return keys


def _rate(k: int, n: int) -> dict[str, Any]:
    return {"verified": k, "of": n, "rate": round(k / n, 4) if n else None, "ci95": clopper_pearson(k, n)}


def _planned(plans: list[dict[str, Any]]) -> tuple[set[tuple[str, str]], set[tuple[str, str, str]]]:
    facts, claims = set(), set()
    for p in plans:
        for sec in p["sections"]:
            for g in sec["paragraphs"]:
                for pl in g["placements"]:
                    facts.add((p["paper"], pl["fact"]))
        for c in p.get("author_claims", []):
            for gid in c["paragraphs"]:
                claims.add((p["paper"], c["id"], gid))
    return facts, claims


def rates(verdict_files: list[Any], plans: list[dict[str, Any]] | None = None, top: int = 5) -> dict[str, Any]:
    """Fact recall = verified facts / planned facts, a distributed fact counted once and verified only when both its
    parts are; the claim rate the same per claim span; exact (Clopper-Pearson) 95% intervals. Without plans the
    planned units are the spans in the verdict files; with plans (a list) every placement counts, so a fact of a
    failed paper (no spans) counts as not verified ("missing"). Also: failed and unclear counts with their top
    reasons (reason_keys), and the notes of every file."""
    files_ = [_load(x) for x in verdict_files]
    fact_units: dict[tuple[str, str], list[str]] = {}
    claim_units: dict[tuple[str, str, str], list[str]] = {}
    reasons: dict[str, Counter[str]] = {"failed": Counter(), "unclear": Counter()}
    spans = Counter()
    notes: list[str] = []
    for f in files_:
        notes += [n for n in f["notes"] if n not in notes]
        for v in f["verdicts"]:
            s = v["span"]
            spans[v["verdict"]] += 1
            if v["verdict"] != "verified":
                reasons[v["verdict"]].update(reason_keys(v))
            if s["kind"] == "fact":
                fact_units.setdefault((f["paper"], s["id"]), []).append(v["verdict"])
            else:
                claim_units.setdefault((f["paper"], s["id"], s["paragraph"]), []).append(v["verdict"])
    if plans is not None:
        pf, pc = _planned(plans)
        for u in pf:
            fact_units.setdefault(u, [])
        for u in pc:
            claim_units.setdefault(u, [])

    def status(vs: list[str]) -> str:
        if not vs:
            return "missing"
        if "failed" in vs:
            return "failed"
        return "verified" if all(x == "verified" for x in vs) else "unclear"

    def block(units: dict[Any, list[str]]) -> dict[str, Any]:
        c = Counter(status(vs) for vs in units.values())
        return _rate(c["verified"], len(units)) | {"failed": c["failed"], "unclear": c["unclear"],
                                                   "missing": c["missing"]}
    return {"papers": len(files_), "facts": block(fact_units), "claims": block(claim_units),
            "spans": {k: spans[k] for k in ("verified", "failed", "unclear")},
            "top_reasons": {k: [[r, n] for r, n in c.most_common(top)] for k, c in reasons.items()},
            "notes": notes}


# ------------------------------------------------------------------ hand labels
COLUMNS = ["id", "paper", "kind", "fact", "part", "fact_in_words", "span", "context", "verdict", "label", "notes"]
LABELS = {"yes": "yes", "y": "yes", "1": "yes", "true": "yes", "no": "no", "n": "no", "0": "no", "false": "no"}
AS_LABEL = {"verified": "yes", "failed": "no"}


def words_line(w: dict[str, str | None]) -> str:
    parts = [f"subject: {w.get('subject')}", f"measure: {w.get('measure')}"]
    if w.get("setting"):
        parts.append(f"setting: {w['setting']}")
    parts.append(f"value: {w.get('value')}")
    return "; ".join(parts)


def key_path(csv_path: Path) -> Path:
    return csv_path.with_name(csv_path.stem + ".key.json")


def export_labels(verdict_files: list[Any], papers: list[Any], path: str | Path, *, world: dict[str, Any],
                  plans: list[dict[str, Any]], blind: bool = False) -> dict[str, Any]:
    """A CSV a person labels: one row per verdict with the span text, its context, the fact in plain words, the
    model verdict and an empty `label` column (yes: the span states its fact; no: it does not). blind=True leaves
    the verdict column empty and writes the verdicts to <name>.key.json instead, so the labeler is not anchored by
    them; agreement() reads either form."""
    path = Path(path)
    pmap_ = {p["paper"]: p for p in map(_load, papers)}
    plan_of = {p["paper"]: p for p in plans}
    key: dict[str, str] = {}
    rows = []
    for vf in map(_load, verdict_files):
        paper = pmap_[vf["paper"]]
        for i, v in enumerate(vf["verdicts"]):
            s = v["span"]
            full = next(x for x in paper["spans"] if x["id"] == s["id"] and x.get("part") == s["part"]
                        and x["start"] == s["start"])
            t = target(full, paper, world, plan_of[vf["paper"]])
            rid = f"{vf['paper']}-{i + 1:03d}"
            key[rid] = v["verdict"]
            rows.append({"id": rid, "paper": vf["paper"], "kind": t.kind, "fact": s["id"], "part": s["part"] or "",
                         "fact_in_words": words_line(t.words), "span": span_text(paper, s),
                         "context": context(paper, full), "verdict": "" if blind else v["verdict"], "label": "",
                         "notes": ""})
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
    if blind:
        files.write_json(key_path(path), key)
    return {"rows": len(rows), "csv": str(path), "key": str(key_path(path)) if blind else None,
            "by_verdict": dict(Counter(key.values()))}


def kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Cohen's kappa of (rater a, rater b) yes/no pairs (adapted from paperfactory/labels.py)."""
    n = len(pairs)
    if not n:
        return None
    po = sum(a == b for a, b in pairs) / n
    pe = sum((sum(a == c for a, _ in pairs) / n) * (sum(b == c for _, b in pairs) / n) for c in ("yes", "no"))
    return None if pe == 1 else round((po - pe) / (1 - pe), 4)


def agreement(path: str | Path) -> dict[str, Any]:
    """Hand labels against the model verdicts: percent agreement (with its exact 95% interval) and Cohen's kappa on
    the rows that have a label and a verified or failed verdict, with the 2x2 counts. Unclear verdicts are not
    scored; they are counted with the labels people gave them. Unlabeled rows are counted."""
    path = Path(path)
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    key = json.loads(key_path(path).read_text(encoding="utf-8")) if key_path(path).is_file() else {}
    pairs: list[tuple[str, str]] = []
    unclear: Counter[str] = Counter()
    unlabeled = 0
    for r in rows:
        verdict = (r.get("verdict") or "").strip() or key.get(r["id"], "")
        label = LABELS.get((r.get("label") or "").strip().lower())
        if label is None:
            unlabeled += 1
            continue
        if verdict == "unclear":
            unclear[label] += 1
        elif verdict in AS_LABEL:
            pairs.append((AS_LABEL[verdict], label))
    n = len(pairs)
    agree = sum(a == b for a, b in pairs)
    counts = {f"model_{a}_label_{b}": sum(p == (a, b) for p in pairs) for a in ("yes", "no") for b in ("yes", "no")}
    return {"rows": len(rows), "scored": n, "unlabeled": unlabeled, "agree": agree,
            "percent_agreement": round(100 * agree / n, 2) if n else None,
            "ci95": [round(100 * x, 2) for x in clopper_pearson(agree, n)] if n else None,
            "kappa": kappa(pairs), "counts": counts,
            "unclear_verdicts": {"yes": unclear["yes"], "no": unclear["no"]}}
