"""The write step: from one paper's plan and the world, a draft (docs/write.md, docs/draft.md).

One writer call per plan paragraph. Code makes everything that must be exact before the writer runs:

- the numbers table: one placeholder {N-k} per number a fact needs (a result's value, spread and runs; a
  comparison's change; a setup value; a claim's study counts and pooled change), with its printed text;
- the tables for `table` placements (caption, columns, one row per result fact, cells with placeholders);
- the citations a paragraph may use ({CITE:P3}, the papers in the paper's `cites`);
- for every fact a plain-word statement built from the world, with entity names and placeholders.

The writer only words the paragraph around these. `Writer` is the interface; `FakeWriter` is a deterministic,
template-based writer that produces valid marked text for any request (used in tests and to run the pipeline
without a model). The real writer's prompt is prompts/paragraph_v1.md, filled by render_prompt(request).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from paperbuilder import formats
from paperbuilder.facts import decimals_of, report_decimals

PROMPT = "paragraph_v1"
PROMPT_FILE = Path(__file__).resolve().parent / "prompts" / f"{PROMPT}.md"

SECTION_ORDER = ("abstract", "introduction", "related_work", "method", "experimental_setup", "results", "ablation",
                 "discussion", "limitations", "conclusion")

# Style targets (settings). sentence_words: the range of words per sentence to aim for; cites_per_100_words: how
# many citations per 100 words to aim for where the paragraph may cite. Defaults follow typical CS papers.
DEFAULT_STYLE: dict[str, Any] = {"sentence_words": [15, 30], "cites_per_100_words": 1.0}

RULES: tuple[str, ...] = (
    "Write one paragraph of plain prose for the given section. Output only the paragraph text.",
    "State every fact in `facts` exactly once, in the given order, between its markers: ⟦marker⟧ ... ⟦/marker⟧, "
    "where marker is the fact's `marker` (for example ⟦R3⟧ or ⟦R4#2⟧).",
    "Inside a fact's markers, write every placeholder of its `numbers` exactly once, as given (for example {N-1}), "
    "with the unit the statement gives. Put a placeholder only between its own fact's markers.",
    "Do not type any number yourself. Digits may appear only inside entity names, written exactly as given.",
    "Follow each fact's `how`: it says how plainly to state the fact (its difficulty level).",
    "State every claim in `claims` between its markers ⟦C1⟧ ... ⟦/C1⟧, once, with its placeholders.",
    "Cite only with the references in `citations`, written as given (for example {CITE:P3}). A citation fact holds "
    "its reference between its markers. Outside markers a citation may only point to a work, never say what it found.",
    "Refer to each table in `tables` once with its reference (for example {TAB:T1}). Do not repeat table numbers.",
    "Text outside markers connects the facts. It may name entities, but it states no results, numbers, comparisons "
    "or conclusions.",
    "Never nest or overlap markers. Use no other markers, no headings, no lists and no Markdown.",
    "Aim for sentences of `style.sentence_words` words and, where citations are allowed, about "
    "`style.cites_per_100_words` citations per 100 words.",
)

NO_FACTS_RULE = (
    "This paragraph has no facts, claims or tables: write two to four sentences of general framing for its section "
    "(why the topic matters, what the section is for), in the voice of the paper. Name no specific system, approach, "
    "workload, dataset, hardware or measure, give no results, numbers or comparisons, and never mention the input, "
    "the facts list, these rules or what you can or cannot write.")

LENGTH_RULE = "Write about `style.words` words in total."

# a paragraph with no facts when the paper has a length (docs/length.md): the section's own prose, written freely
FREE_RULE = (
    "This paragraph has no facts, claims or tables: write the section's own prose in the voice of the paper, about "
    "`style.words` words. {hint} You may name the entities in `style.names`. Give no numbers or digits, no measured "
    "results, no comparison of how well one entity does against another, and nothing the study found; never mention "
    "the input, the facts list, these rules or what you can or cannot write.")
STUDY_RULE = (
    "`style.study` says how this paper's study was run: its kind, its workload and its hardware. It is context, not a "
    "fact to state with markers. When you describe the study, describe it only this way, and never describe a "
    "different kind of study (for example a simulator, or a production deployment, when it is a lab experiment).")
STUDY_CONTEXT = ("method", "experimental_setup")      # free paragraphs that get the study as context

SECTION_HINT = {
    "introduction": "Motivate the problem: why it matters, what is hard about it, and what this paper sets out to do.",
    "related_work": "Describe the lines of earlier work and how this paper's approach differs in its idea; you may "
                    "point to works in `citations` without saying what they found.",
    "method": "Describe how the paper's approach works: its idea, its parts, the design choices and why they are made.",
    "experimental_setup": "Describe how the evaluation is organised and why it is set up this way.",
    "results": "Guide the reader through what the results section looks at and how to read it.",
    "ablation": "Explain why each part of the approach is examined on its own.",
    "discussion": "Discuss what kind of evidence the study gives, when the approach is likely to suit a system, and "
                  "the open questions, without stating any result.",
    "limitations": "Say what the study does not cover.",
    "conclusion": "Close the paper: restate its aim and point to future work, without stating any result.",
}

SECTION_WORDS = {s: s.replace("_", " ") for s in SECTION_ORDER}


# ------------------------------------------------------------------ request
@dataclass(frozen=True)
class FactItem:
    """One fact (or one part of a distributed fact) the paragraph must state."""
    marker: str            # marker id in the text: R3, or R4#1 / R4#2 for the parts of a distributed fact
    fact: str              # the world fact id
    kind: str              # result, setup, citation, author_claim, comparison
    level: str             # explicit, paraphrased, distributed, complex, contradictory
    part: int | None       # distributed only: 1 or 2
    subject: str           # what the fact is about, by name
    statement: str         # plain words built by code, with entity names and placeholders
    how: str               # how to state it, from its level
    numbers: list[str]     # placeholders it must use, e.g. ["{N-1}", "{N-2}"]
    citations: list[str]   # citation references its span must hold, e.g. ["{CITE:P1}"]


@dataclass(frozen=True)
class ClaimItem:
    id: str                # plan claim id, C1
    statement: str         # plain words, with placeholders when the claim gives study counts or a pooled change
    numbers: list[str]


@dataclass(frozen=True)
class CitationItem:
    ref: str               # {CITE:P3}
    paper: str
    title: str
    year: int


@dataclass(frozen=True)
class TableItem:
    ref: str               # {TAB:T1}
    id: str
    caption: str
    rows: list[str]        # fact ids of its rows


@dataclass(frozen=True)
class ParagraphRequest:
    """Everything one writer call needs. Serializable (to_json); the real model's prompt is built from it."""
    paper: str
    title: str
    section: str
    paragraph: str
    position: str
    facts: list[FactItem]
    claims: list[ClaimItem]
    citations: list[CitationItem]
    tables: list[TableItem]
    style: dict[str, Any]
    rules: list[str] = field(default_factory=lambda: list(RULES))

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_json(d: dict[str, Any]) -> ParagraphRequest:
        return ParagraphRequest(
            paper=d["paper"], title=d["title"], section=d["section"], paragraph=d["paragraph"],
            position=d["position"], facts=[FactItem(**x) for x in d["facts"]],
            claims=[ClaimItem(**x) for x in d["claims"]], citations=[CitationItem(**x) for x in d["citations"]],
            tables=[TableItem(**x) for x in d["tables"]], style=dict(d["style"]), rules=list(d["rules"]))


class Writer(Protocol):
    model: str             # served model id, or "fake"
    prompt: str            # prompt name and version

    def write(self, request: ParagraphRequest) -> str:
        """The marked paragraph text (docs/draft.md)."""
        ...


# ------------------------------------------------------------------ settings
def style_settings(settings: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(DEFAULT_STYLE)
    for k, v in (settings or {}).items():
        if k not in DEFAULT_STYLE:
            raise ValueError(f"unknown write setting {k!r}; known: {sorted(DEFAULT_STYLE)}")
        out[k] = v
    lo, hi = out["sentence_words"]
    if not (0 < lo <= hi):
        raise ValueError(f"sentence_words must be [low, high] with 0 < low <= high, got {out['sentence_words']}")
    if out["cites_per_100_words"] < 0:
        raise ValueError("cites_per_100_words must be >= 0")
    out["sentence_words"] = [lo, hi]
    return out


# ------------------------------------------------------------------ numbers
def number_text(x: Any, *, year: bool = False, decimals: int | None = None) -> str:
    """Printed form of a world number: with `decimals` when given (the precision the user wrote, or the solver's
    reporting precision; trailing zeros kept: 12.40), else its own decimals (a whole number prints without any),
    capped at six significant digits against float noise (0.1 + 0.2 prints 0.3); thousands separators from 10,000 on
    (not for years)."""
    v = float(x)
    if decimals is not None:
        return f"{v:,.{decimals}f}" if not year and abs(v) >= 10000 else f"{v:.{decimals}f}"
    d = 0 if v.is_integer() else min(decimals_of(x), report_decimals(v, sig=6))
    s = f"{v:,.{d}f}" if not year and abs(v) >= 10000 else f"{v:.{d}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s   # a float's own decimals never end in 0


def spread_decimals(spread: Any, decimals: int | None) -> int | None:
    """A spread prints at its value's precision, or finer when it has more decimals of its own (never rounded off)."""
    if decimals is None:
        return None
    return max(decimals, min(decimals_of(spread), report_decimals(float(spread), sig=6)))


class Numbers:
    """The draft's numbers table; placeholders numbered N-1, N-2, ... in reading order."""

    def __init__(self) -> None:
        self.table: dict[str, dict[str, Any]] = {}

    def add(self, fact: str, field_: str, value: Any, text: str) -> str:
        key = f"N-{len(self.table) + 1}"
        num = value if isinstance(value, (int, float)) and not isinstance(value, bool) else float(value)
        self.table[key] = {"fact": fact, "field": field_, "value": num, "text": text}
        return "{" + key + "}"


def _unit(u: str) -> str:
    return u if u == "%" else f" {u}"


# ------------------------------------------------------------------ world reading
class World:
    def __init__(self, w: dict[str, Any]) -> None:
        self.w = w
        self.facts = {f["id"]: f for f in w["facts"]}
        self.questions = {q["id"]: q for q in w.get("questions", [])}
        self.by_name = {e["name"]: e for e in w["entities"].values()}

    def entity(self, ref: Any) -> dict[str, Any] | None:
        if isinstance(ref, str):
            return self.w["entities"].get(ref) or self.by_name.get(ref)
        return None

    def name(self, ref: Any) -> str:
        if isinstance(ref, dict):
            return ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in ref.items())
        e = self.entity(ref)
        return e["name"] if e else str(ref)

    def better(self, measure: Any) -> str:
        e = self.entity(measure)
        return (e or {}).get("fields", {}).get("better", "higher")

    def subject_key(self, about: dict[str, Any]) -> str:
        for k in self.w.get("schema", {}).get("result_about", []):
            if k in about:
                return k
        return next(iter(about))

    def field_type(self, entity: str, fld: str) -> str | None:
        e = self.entity(entity)
        spec = self.w.get("schema", {}).get("kinds", {}).get((e or {}).get("kind"), {}).get(fld)
        return spec.get("type") if isinstance(spec, dict) else None


def _result_parts(W: World, r: dict[str, Any]) -> tuple[str, str, str]:
    """(subject, measure, setting) of a result in words."""
    key = W.subject_key(r["about"])
    subject = W.name(r["about"][key])
    if r.get("without"):
        subject += f" without {W.name(r['without'])}"
    setting = ", ".join(W.name(v) for k, v in r["about"].items() if k != key)
    return subject, W.name(r["measure"]), setting


def _on(setting: str) -> str:
    return f" on {setting}" if setting else ""


# ------------------------------------------------------------------ statements
LEVEL_HOW = {
    "explicit": "Say it plainly: name the subject, the measure and the setting, and give every number.",
    "paraphrased": "Say it in other words than the statement: describe the subject or the measure differently "
                   "(you may use an alias), keep the meaning and every number.",
    "complex": "Put it in one longer sentence with a second clause (for example a condition or the setting), so "
               "that a reader must read carefully; keep every number.",
    "contradictory": "State it accurately even though it goes against the paper's claim or its other results; mark "
                     "the contrast with a word such as 'however'; keep every number.",
}


CITATION_HOW = ("Write its citation reference between the markers and make its stance clear (agrees, disagrees or "
                "neutral); say nothing else about the cited work.")


def _how(W: World, kind: str, level: str, part: int | None, subject_ref: Any, other_section: str | None) -> str:
    if kind == "citation" and level in ("explicit", "paraphrased"):
        return CITATION_HOW
    if level == "distributed":
        if part == 1:
            return (f"Part 1 of 2: introduce the subject by name and its setting. Give no result here; part 2 in the "
                    f"{SECTION_WORDS.get(other_section or '', 'later')} section gives the finding.")
        return (f"Part 2 of 2: give the finding and refer back to the subject introduced in the "
                f"{SECTION_WORDS.get(other_section or '', 'earlier')} section, without naming it.")
    how = LEVEL_HOW[level]
    if level == "paraphrased":
        aliases = (W.entity(subject_ref) or {}).get("aliases") or []
        if aliases:
            how += " Aliases: " + ", ".join(aliases) + "."
    return how


def _kind_word(W: World, about: dict[str, Any]) -> str:
    return W.subject_key(about).replace("_", " ")


def _statement(W: World, f: dict[str, Any], nums: Numbers | None, *, part: int | None, part1_section: str | None,
               runs_said: set[str], cites: set[str]) -> tuple[str, str, list[str], list[str], Any]:
    """(statement, subject, placeholders, citation refs, subject entity ref) for one fact placement. `nums` is None
    for a placement that carries no numbers (distributed part 1, or a part whose numbers sit in a table row)."""
    k, fid = f["kind"], f["id"]
    ph: list[str] = []

    def add(field_: str, value: Any, text: str) -> str:
        assert nums is not None
        p = nums.add(fid, field_, value, text)
        ph.append(p)
        return p

    if k == "result":
        subject, measure, setting = _result_parts(W, f)
        ref = f["about"][W.subject_key(f["about"])]
        if part == 1:
            return f"{subject} is measured for {measure}{_on(setting)}", subject, [], [], ref
        lead = (f"the {_kind_word(W, f['about'])} introduced in the {SECTION_WORDS.get(part1_section or '', 'earlier')}"
                f" section" if part == 2 else subject)
        if nums is None:
            return f"{lead}, {measure}{_on(setting)}", subject, [], [], ref
        u = _unit(f["unit"])
        s = f"{lead}, {measure}{_on(setting)}: {add('value', f['value'], number_text(f['value'], decimals=f.get('decimals')))}{u}"
        s += f" ± {add('spread', f['spread'], number_text(f['spread'], decimals=spread_decimals(f['spread'], f.get('decimals'))))}{u}"
        study = f["study"]
        if study not in runs_said:
            runs_said.add(study)
            runs = W.w["studies"][study]["runs"]
            s += f" over {add('runs', runs, number_text(runs))} runs"
        return s, subject, ph, [], ref

    if k == "comparison":
        a, b = (W.facts[x] for x in f["results"])
        diff = [key for key in a["about"] if a["about"].get(key) != b["about"].get(key)]
        same = [key for key in a["about"] if key not in diff]
        name = lambda r: ", ".join(W.name(r["about"][key]) for key in diff) or _result_parts(W, r)[0]  # noqa: E731
        sa, sb = name(a), name(b)
        if a.get("without") != b.get("without"):
            sa += f" without {W.name(a['without'])}" if a.get("without") else ""
            sb += f" without {W.name(b['without'])}" if b.get("without") else ""
        setting = ", ".join(W.name(a["about"][key]) for key in same)
        measure = W.name(a["measure"])
        lead = f"{sa} against {sb}, {measure}{_on(setting)}"
        if part == 1 or nums is None:
            return lead, sa, [], [], a["about"].get(diff[0]) if diff else None
        if part == 2:
            lead = f"the comparison introduced in the {SECTION_WORDS.get(part1_section or '', 'earlier')} section"
        v = f["change"]["value"]
        word = "lower" if v < 0 else "higher" if v > 0 else "different"
        p = add("change", abs(v), number_text(abs(v)))
        return f"{lead}: {p}% {word}", sa, ph, [], a["about"].get(diff[0]) if diff else None

    if k == "setup":
        ent, fld, val = W.name(f["entity"]), f["field"].replace("_", " "), f["value"]
        if part == 1:
            return f"{ent} has a {fld}", ent, [], [], f["entity"]
        lead = (f"the {fld} of the {(W.entity(f['entity']) or {}).get('kind', 'item')} introduced in the "
                f"{SECTION_WORDS.get(part1_section or '', 'earlier')} section" if part == 2 else f"{ent}, {fld}")
        if isinstance(val, (int, float)) and not isinstance(val, bool) and nums is not None:
            year = W.field_type(f["entity"], f["field"]) == "year"
            return f"{lead}: {add('value', val, number_text(val, year=year))}", ent, ph, [], f["entity"]
        return f"{lead}: {val}", ent, [], [], f["entity"]

    if k == "study":
        from paperbuilder.studies import KIND_WORDS
        n_studies = len((W.w["papers"].get(f["paper"]) or {}).get("studies") or [])
        subject = "the study of this paper" if n_studies <= 1 else "one study of this paper"
        where = " and ".join(", ".join(W.name(e) for e in ids) for ids in f["setting"].values())
        s = f"{subject} ran on {where}; it is {KIND_WORDS[f['study_kind']]}"
        if nums is not None:
            runs_said.add(f["study"])
            s += (f"; {add('runs', f['runs'], number_text(f['runs']))} runs per setting; carried out in "
                  f"{add('year', f['year'], number_text(f['year'], year=True))}")
        return s, subject, ph, [], None

    if k == "citation":
        if f["cites"] not in cites:
            raise ValueError(f"citation fact {fid}: paper {f['paper']} does not cite {f['cites']} in world.json")
        ref = "{CITE:" + f["cites"] + "}"
        s = f"this paper cites {ref}"
        if f.get("result") and f["result"] in W.facts:
            subject, measure, setting = _result_parts(W, W.facts[f["result"]])
            s += f" for its {measure} result of {subject}{_on(setting)}"
        s += {"agrees": " and agrees with it", "disagrees": " and disagrees with it",
              "neutral": " without judging it"}[f["stance"]]
        return s, f["cites"], [], [ref], None

    if k == "author_claim":
        q = W.questions.get((f.get("questions") or [None])[0]) if f.get("questions") else None
        s, subject, ref = claim_words(W, q, f["statement"], add if nums is not None else None)
        return s, subject, ph, [], ref

    raise ValueError(f"fact {fid}: unknown kind {k!r}")


def claim_words(W: World, q: dict[str, Any] | None, st: dict[str, Any], add: Any) -> tuple[str, str, Any]:
    """Plain words for an op-shaped claim. `add(field, value, text)` makes a placeholder (None: no numbers)."""
    qa = (q or {}).get("about", {})
    about = dict(st.get("about") or qa)
    mkey = W.w.get("schema", {}).get("measure_kind", "measure")
    measure_ref = about.pop(mkey, None) or about.pop("measure", None)
    measure = W.name(measure_ref) if measure_ref else "the measure"
    lower_better = W.better(measure_ref) == "lower"
    if st.get("op") == "compare":
        against = st.get("against") or (q or {}).get("answer", {}).get("against", {})
        subj_keys = [key for key in about if key in against] or list(about)[:1]
        subject = ", ".join(W.name(about[key]) for key in subj_keys)
        if "without" in against:
            other = f"{subject} without {W.name(against['without'])}"
        else:
            other = ", ".join(W.name(v) for v in against.values()) or "the alternative"
        setting = ", ".join(W.name(v) for key, v in about.items() if key not in subj_keys)
        good, bad = ("lower", "higher") if lower_better else ("higher", "lower")
        d = st["direction"]
        s = (f"{subject} gives {good} {measure} than {other}" if d == "improves" else
             f"{subject} gives {bad} {measure} than {other}" if d == "worsens" else
             f"{subject} gives about the same {measure} as {other}" if d == "no_effect" else
             f"{subject} gives mixed {measure} results against {other}")
        s += _on(setting)
        if add is not None and st.get("studies"):
            n = st["studies"]
            parts = [f"{add('studies.' + key, n.get(key, 0), number_text(n.get(key, 0)))} {w}"
                     for key, w in (("improves", "improve"), ("no_effect", "show no effect"), ("worsens", "worsen"))]
            s += f"; of the studies on this question, {parts[0]}, {parts[1]} and {parts[2]}"
        if add is not None and st.get("pooled_change"):
            v = st["pooled_change"]["value"]
            word = "lower" if v < 0 else "higher" if v > 0 else "different"
            dec = (q or {}).get("decimals", {}).get("pooled_change.value")      # as the user wrote the answer
            s += (f"; pooled over all studies, {measure} is "
                  f"{add('pooled_change', abs(v), number_text(abs(v), decimals=dec))}% {word}")
        return s, subject, about.get(subj_keys[0]) if subj_keys else None
    if st.get("op") == "best":
        among = (q or {}).get("answer", {}).get("among", "approach").replace("_", " ")
        setting = ", ".join(W.name(v) for v in about.values())
        top = "lowest" if lower_better else "highest"
        scope = f"among the {among}es this paper tests" if among.endswith("ch") else \
            f"among the {among}s this paper tests"
        if st.get("over") == "all":
            scope = scope.replace("this paper tests", "reported so far")
        return f"{st['item']} has the {top} {measure}{_on(setting)} {scope}", st["item"], st["item"]
    raise ValueError(f"claim statement with op {st.get('op')!r}: only compare and best are written")


# ------------------------------------------------------------------ tables
def _table(W: World, tid: str, paragraph: str, rows: list[dict[str, Any]], nums: Numbers) -> dict[str, Any]:
    keys = list(rows[0]["about"])
    vary = [key for key in keys if len({r["about"].get(key) for r in rows}) > 1]
    vary_measure = len({r["measure"] for r in rows}) > 1
    vary_without = len({r.get("without") for r in rows}) > 1
    if not vary and not vary_measure and not vary_without:
        vary = [W.subject_key(rows[0]["about"])]
    label_cols = [key.replace("_", " ").capitalize() for key in vary]
    if vary_without:
        label_cols.append("Variant")
    if vary_measure:
        label_cols += ["Measure", "Unit"]
        value_col = "Value"
    else:
        value_col = f"{_cap(W.name(rows[0]['measure']))} ({rows[0]['unit']})"
    columns = label_cols + [value_col, "SD", "Runs"]
    fixed = [W.name(rows[0]["about"][key]) for key in keys if key not in vary]
    what = "results" if vary_measure else W.name(rows[0]["measure"])
    caption = (f"{what.capitalize() if what[:1].islower() else what}{_on(', '.join(fixed))}: mean, standard "
               f"deviation (SD) and number of runs.")
    out_rows = []
    for r in rows:
        cells = [W.name(r["about"][key]) for key in vary]
        if vary_without:
            cells.append(f"without {W.name(r['without'])}" if r.get("without") else "full")
        if vary_measure:
            cells += [W.name(r["measure"]), r["unit"]]
        runs = W.w["studies"][r["study"]]["runs"]
        cells += [nums.add(r["id"], "value", r["value"], number_text(r["value"], decimals=r.get("decimals"))),
                  nums.add(r["id"], "spread", r["spread"],
                           number_text(r["spread"], decimals=spread_decimals(r["spread"], r.get("decimals")))),
                  nums.add(r["id"], "runs", runs, number_text(runs))]
        out_rows.append({"fact": r["id"], "cells": cells})
    return {"id": tid, "paragraph": paragraph, "caption": caption, "columns": columns, "rows": out_rows}


# ------------------------------------------------------------------ draft
def plan_sha256(plan: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _own_names(world: dict[str, Any], pid: str) -> list[str]:
    """Names of the entities the paper's own results name (and parts of its approaches): what free prose may name."""
    sids = set(world["papers"][pid]["studies"])
    ids: list[str] = []
    for f in world["facts"]:
        if f["kind"] == "result" and f["study"] in sids:
            ids += [str(v) for v in f["about"].values()] + [str(f["measure"])] + ([str(f["without"])] if f.get(
                "without") else [])
    ids = list(dict.fromkeys(ids))
    ids += [e for e, x in world["entities"].items() if x["kind"] == "component"
            and x.get("fields", {}).get("part_of") in ids and e not in ids]
    return [world["entities"][e]["name"] for e in ids if e in world["entities"]]


def _study_context(world: dict[str, Any], pid: str) -> list[dict[str, Any]]:
    """How each study of the paper was run, from its study fact: kind (in words), then its setting by kind."""
    from paperbuilder.studies import KIND_WORDS
    out = []
    for f in world["facts"]:
        if f["kind"] == "study" and f["paper"] == pid:
            names = {k: [world["entities"][e]["name"] for e in ids if e in world["entities"]]
                     for k, ids in f["setting"].items()}
            out.append({"kind": KIND_WORDS[f["study_kind"]], **names})
    return out


def requests(plan: dict[str, Any], world: dict[str, Any], settings: dict[str, Any] | None = None
             ) -> tuple[list[ParagraphRequest], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """The paragraph requests of one plan, with the numbers table and the tables code made for them."""
    errs = formats.validate(plan, "plan")
    if errs:
        raise ValueError(f"plan {plan.get('paper')}: not a valid plan: {errs[:3]}")
    W = World(world)
    style = style_settings(settings)
    paper = world["papers"][plan["paper"]]
    cites = set(paper["cites"])
    citations = [CitationItem("{CITE:" + p + "}", p, world["papers"][p]["title"], world["papers"][p]["year"])
                 for p in paper["cites"]]
    nums = Numbers()
    runs_said: set[str] = set()
    own_names = _own_names(world, plan["paper"])
    study_ctx = _study_context(world, plan["paper"])

    # where each part of a distributed fact sits, and which placement of a fact carries its numbers
    part_section: dict[tuple[str, int], str] = {}
    table_facts: set[str] = set()
    for sec in plan["sections"]:
        for para in sec["paragraphs"]:
            for x in para["placements"]:
                if x.get("part"):
                    part_section[(x["fact"], x["part"])] = sec["name"]
                if x["form"] == "table":
                    table_facts.add(x["fact"])
    claims_by_para: dict[str, list[dict[str, Any]]] = {}
    for c in plan["author_claims"]:
        for pid in c["paragraphs"]:
            claims_by_para.setdefault(pid, []).append(c)
    claim_items: dict[str, ClaimItem] = {}

    out: list[ParagraphRequest] = []
    tables: list[dict[str, Any]] = []
    done_sections: list[str] = []
    for sec in plan["sections"]:
        paras = sec["paragraphs"]
        for i, para in enumerate(paras):
            items: list[FactItem] = []
            rows_by_table: dict[str, list[dict[str, Any]]] = {}
            for x in para["placements"]:
                f = W.facts.get(x["fact"])
                if f is None:
                    raise ValueError(f"plan {plan['paper']}, {para['id']}: unknown fact {x['fact']}")
                if x["form"] == "table":
                    if f["kind"] != "result":
                        raise ValueError(f"plan {plan['paper']}, {para['id']}: {f['id']} in a table is not a result")
                    rows_by_table.setdefault(x["table"], []).append(f)
                    continue
                part = x.get("part")
                carries = f["id"] not in table_facts and part != 1
                other = part_section.get((f["id"], 3 - part)) if part else None
                st, subject, ph, crefs, ref = _statement(
                    W, f, nums if carries else None, part=part, part1_section=other if part == 2 else None,
                    runs_said=runs_said, cites=cites)
                items.append(FactItem(marker=f"{f['id']}#{part}" if part else f["id"], fact=f["id"],
                                      kind="setup" if f["kind"] == "study" else f["kind"],   # the prompt's kinds
                                      level=x["level"], part=part, subject=subject, statement=st,
                                      how=_how(W, f["kind"], x["level"], part, ref, other), numbers=ph, citations=crefs))
            para_tables = []
            for tid, rows in rows_by_table.items():
                t = _table(W, tid, para["id"], rows, nums)
                tables.append(t)
                para_tables.append(TableItem("{TAB:" + tid + "}", tid, t["caption"], [r["id"] for r in rows]))
            claims = []
            for c in claims_by_para.get(para["id"], []):
                if c["id"] not in claim_items:
                    ph: list[str] = []

                    def add(field_: str, value: Any, text: str, _c: str = c["id"], _ph: list[str] = ph) -> str:
                        p = nums.add(_c, field_, value, text)
                        _ph.append(p)
                        return p
                    s, _, _ = claim_words(W, W.questions.get(c["question"]), c["statement"], add)
                    claim_items[c["id"]] = ClaimItem(c["id"], s, ph)
                claims.append(claim_items[c["id"]])
            before = "; earlier sections: " + ", ".join(SECTION_WORDS[s] for s in done_sections) \
                if done_sections else "; this is the first section"
            earlier = [p["id"] for p in paras[:i]]
            if earlier:
                before += "; earlier in this section: " + ", ".join(earlier)
            position = f"paragraph {i + 1} of {len(paras)} in the {SECTION_WORDS[sec['name']]} section{before}"
            empty = not (items or claims or para_tables)
            rules = [*RULES]
            p_style = style
            if para.get("words"):                    # a length target (docs/length.md); absent: as before
                p_style = {**style, "words": int(para["words"])}
                if empty:
                    p_style["names"] = own_names
                    rules.append(FREE_RULE.replace("{hint}", SECTION_HINT.get(sec["name"], "")))
                    if sec["name"] in STUDY_CONTEXT and study_ctx:
                        p_style["study"] = study_ctx
                        rules.append(STUDY_RULE)
                else:
                    rules.append(LENGTH_RULE)
            elif empty:
                rules.append(NO_FACTS_RULE)
            extra = {"rules": rules} if rules != list(RULES) else {}
            out.append(ParagraphRequest(paper=plan["paper"], title=paper["title"], section=sec["name"],
                                        paragraph=para["id"], position=position, facts=items, claims=claims,
                                        citations=citations, tables=para_tables, style=p_style, **extra))
        done_sections.append(sec["name"])
    return out, nums.table, tables


def draft(plan: dict[str, Any], world: dict[str, Any], writer: Writer, settings: dict[str, Any] | None = None
          ) -> dict[str, Any]:
    """One draft (docs/draft.md) from one plan. Raises ValueError when the result breaks the draft schema."""
    reqs, numbers, tables = requests(plan, world, settings)
    paragraphs = [{"id": r.paragraph, "section": r.section, "text": writer.write(r), "attempt": 1} for r in reqs]
    d = {"format": "paperbuilder.draft/1", "paper": plan["paper"], "plan_sha256": plan_sha256(plan),
         "writer": {"model": writer.model, "prompt": writer.prompt}, "numbers": numbers, "paragraphs": paragraphs,
         "tables": tables}
    errs = formats.validate(d, "draft")
    if errs:
        raise ValueError(f"draft {plan['paper']}: {errs[:3]}")
    return d


def draft_all(plans: list[dict[str, Any]], world: dict[str, Any], writer: Writer,
              settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    return [draft(p, world, writer, settings) for p in plans]


def draft_files(plans_path: str | Path, world_path: str | Path, out_dir: str | Path) -> list[Path]:
    """Write draft-<dataset>-<paper>.json for every plan with FakeWriter; returns the paths."""
    plans = json.loads(Path(plans_path).read_text(encoding="utf-8"))
    world = json.loads(Path(world_path).read_text(encoding="utf-8"))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for d in draft_all(plans, world, FakeWriter()):
        p = out / f"draft-{world['dataset']}-{d['paper']}.json"
        p.write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        paths.append(p)
    return paths


# ------------------------------------------------------------------ writers
OPENERS = {
    "abstract": "This paper looks at one question about the systems it studies.",
    "introduction": "We first describe the problem this paper studies.",
    "related_work": "Several earlier papers have looked at this area.",
    "method": "This section describes what we evaluate.",
    "experimental_setup": "This section describes how the experiments are run.",
    "results": "This section reports what we measured.",
    "ablation": "This section looks at the parts of the approach one at a time.",
    "discussion": "We now discuss what the measured values show.",
    "limitations": "Our study has limits that a reader should keep in mind.",
    "conclusion": "We close with what the study shows.",
}

FAKE_LEAD = {"explicit": "", "paraphrased": "Put another way, ", "complex": "Under the setting described above, ",
             "contradictory": "However, "}


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:] if s[:1].islower() else s


class FakeWriter:
    """Deterministic template writer: the opener of the section, a pointer to each table, each fact in its markers
    (its statement verbatim), each claim in its markers. In the introduction and related work it adds one neutral
    pointer to an allowed citation that no fact of the paragraph uses."""
    model = "fake"
    prompt = PROMPT

    def write(self, request: ParagraphRequest) -> str:
        out = [OPENERS[request.section]]
        if request.section in ("introduction", "related_work"):
            used = {c for f in request.facts for c in f.citations}
            free = [c.ref for c in request.citations if c.ref not in used]
            if free:
                out.append(f"Earlier work has looked at related settings {free[0]}.")
        for t in request.tables:
            out.append(f"{t.ref} lists the measured values.")
        for f in request.facts:
            lead = "Returning to it, " if f.part == 2 else FAKE_LEAD.get(f.level, "")
            body = f.statement if lead else _cap(f.statement)
            out.append(f"{lead}⟦{f.marker}⟧{body}⟦/{f.marker}⟧.")
        for c in request.claims:
            out.append(f"⟦{c.id}⟧{_cap(c.statement)}⟦/{c.id}⟧.")
        return " ".join(out)


# ------------------------------------------------------------------ prompt
def request_json(request: ParagraphRequest) -> str:
    """The request as the prompt shows it: JSON of every field except `rules` (the prompt lists those)."""
    d = request.to_json()
    d.pop("rules")
    dump = lambda v: json.dumps(v, ensure_ascii=False)  # noqa: E731
    lines = []
    for k, v in d.items():
        if isinstance(v, list) and v and isinstance(v[0], dict):   # one item per line, as in the prompt's examples
            lines.append(f"{dump(k)}: [\n  " + ",\n  ".join(dump(x) for x in v) + "]")
        else:
            lines.append(f"{dump(k)}: {dump(v)}")
    return "{" + ",\n ".join(lines) + "}"


def render_prompt(request: ParagraphRequest) -> str:
    """The real writer's prompt: prompts/paragraph_v1.md with the request's rules (a numbered list) and the rest of
    the request (JSON) filled in."""
    template = PROMPT_FILE.read_text(encoding="utf-8")
    rules = "\n".join(f"{i}. {r}" for i, r in enumerate(request.rules, 1))
    return template.replace("{{rules}}", rules).replace("{{request}}", request_json(request))
