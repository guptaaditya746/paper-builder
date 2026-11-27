"""Lint: check an input file before anything runs, and explain each problem in plain words with a fix.

Errors stop the build; warnings do not. Checks in order: the file itself, top-level keys, the schema (base + kinds +
result), entities, defaults, each question (keys, about, the op's answer shape), and questions against each other.
The op-specific checks live in ops.py.
"""
from __future__ import annotations

import difflib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from paperbuilder import ops as ops_
from paperbuilder.schema import (BASIC_TYPES, BUILTIN_KINDS, NUMERIC, WITHOUT, Field, RepeatedKey, Schema, bases,
                                 entity_name, is_number, read_base, read_yaml)

TOP_KEYS = ("dataset", "seed", "schema", "entities", "defaults", "questions")
SCHEMA_KEYS = ("base", "kinds", "result")
DIFFICULTY = ("explicit", "paraphrased", "distributed", "complex", "contradictory")
DEFAULTS: dict[str, Any] = {
    "papers_per_question": 4, "background_share": 0.3,
    "difficulty": {"explicit": 0.4, "paraphrased": 0.2, "distributed": 0.2, "complex": 0.1, "contradictory": 0.1},
    "distractors_per_question": 2, "years": [2015, 2025],
    "citations": {"per_paper": [3, 8], "disagreeing_share": 0.2},
    "study_kinds": {"lab": 0.7, "simulation": 0.2, "deployment": 0.1},
    "pages": None, "words_per_page": 750,
}
PER_QUESTION = ("papers_per_question", "difficulty", "distractors_per_question", "pages")   # defaults a question may override
QUESTION_KEYS = ("id", "text", "about", "answer", "evidence_level", "overclaiming_papers") + PER_QUESTION
CLOSE = 0.75     # similarity above which an unknown word is treated as a typo of a known one


@dataclass
class Problem:
    level: str        # "error", "warning", or "note" (information only)
    where: str        # e.g. "questions › q1 › answer › against"
    message: str
    fix: str = ""

    def __str__(self) -> str:
        return f"{self.level}: {self.where}: {self.message}" + (f"\n    fix: {self.fix}" if self.fix else "")


def closest(word: Any, options: list[str] | tuple[str, ...] | Any) -> str | None:
    m = difflib.get_close_matches(str(word), [str(o) for o in options], n=1, cutoff=CLOSE)
    return m[0] if m else None


def did_you_mean(word: Any, options: Any) -> str:
    c = closest(word, options)
    return f'Did you mean "{c}"?' if c else ""


def choices_text(options: Any) -> str:
    return ", ".join(str(o) for o in options)


@dataclass
class Ctx:
    problems: list[Problem] = field(default_factory=list)
    schema: Schema | None = None
    defaults: dict[str, Any] = field(default_factory=lambda: json.loads(json.dumps(DEFAULTS)))

    def error(self, where: str, message: str, fix: str = "") -> None:
        self.problems.append(Problem("error", where, message, fix))

    def warn(self, where: str, message: str, fix: str = "") -> None:
        self.problems.append(Problem("warning", where, message, fix))

    def note(self, where: str, message: str) -> None:
        self.problems.append(Problem("note", where, message))

    def unknown_keys(self, d: dict[str, Any], allowed: tuple[str, ...] | list[str], where: str, what: str) -> None:
        for k in d:
            if k not in allowed:
                hint = did_you_mean(k, allowed)
                self.error(where, f'"{k}" is not a known {what}. {hint}'.strip(),
                           f"use one of: {choices_text(allowed)}")

    # ---- names, kinds, fields
    @property
    def kinds(self) -> dict[str, dict[str, Field]]:
        return self.schema.kinds if self.schema else {}

    def is_kind(self, kind: Any, where: str) -> bool:
        if kind in self.kinds:
            return True
        self.error(where, f'"{kind}" is not a kind in your schema. {did_you_mean(kind, self.kinds)}'.strip(),
                   f"use one of: {choices_text(self.kinds)}, or declare it under schema.kinds")
        return False

    def names(self, kind: str) -> dict[str, dict[str, Any]]:
        return self.schema.entities.get(kind, {}) if self.schema else {}

    def check_name(self, kind: str, name: Any, where: str, must_exist: bool = False) -> bool:
        """A name of `kind`. Known: fine. Close to a known one: a typo (error). Known as another kind: error.
        Otherwise a new entity the build will add (warning), or an error if it must exist."""
        if kind in BUILTIN_KINDS:
            self.error(where, f"{kind}s are invented by the build, so they cannot be named",
                       f"pick one by its fields instead, e.g. {kind}: {{year: 2019}}")
            return False
        name = str(name)
        known = self.names(kind)
        if name in known:
            return True
        c = closest(name, known)
        if c:
            self.error(where, f'"{name}" is not a known {kind}. Did you mean "{c}"?',
                       f'write "{c}", or add "{name}" under entities.{kind} if it is a new {kind}')
            return False
        other = [k for k in self.kinds if name in self.names(k)]
        if other:
            self.error(where, f'"{name}" is {a(other[0])}, not {a(kind)}', f"use {a(kind)} here, or move it to {other[0]}")
            return False
        if must_exist:
            self.error(where, f'"{name}" is not a known {kind}',
                       f"add it under entities.{kind}" + (" with unit and better" if kind == self.measure_kind else ""))
            return False
        self.warn(where, f'"{name}" is a new {kind}; the build will add it with invented details',
                  f"to set its details yourself, add it under entities.{kind}")
        return True

    @property
    def measure_kind(self) -> str | None:
        return self.schema.measure_kind if self.schema else None

    def check_value(self, f: Field, v: Any, where: str, fname: str) -> None:
        if f.type == "text":
            if not isinstance(v, (str, int, float)) or isinstance(v, bool):
                self.error(where, f"{fname} should be text, got {v!r}")
            return
        if f.type == "choice":
            if str(v) not in f.choices:
                self.error(where, f'{fname} "{v}" is not allowed. {did_you_mean(v, f.choices)}'.strip(),
                           f"use one of: {choices_text(f.choices)}")
            return
        if f.type == "ref":
            self.check_name(f.ref or "", v, where)
            return
        if not is_number(v):
            self.error(where, f"{fname} should be a number ({f.type}), got {v!r}")
            return
        if f.type in ("count", "year") and v != int(v):
            self.error(where, f"{fname} should be a whole number, got {v}")
        rng = f.range
        if f.type == "year" and rng is None:
            rng = tuple(self.defaults["years"])
        if rng and not rng[0] <= v <= rng[1]:
            self.error(where, f"{fname} {v} is outside its range {fmt(rng[0])}–{fmt(rng[1])}",
                       "change the value, or widen the range in the schema")

    def measure_of(self, q_about: dict[str, Any]) -> dict[str, Any] | None:
        mk = self.measure_kind
        v = q_about.get(mk) if mk else None
        return self.names(mk).get(str(v)) if isinstance(v, (str, int, float)) and mk else None


def a(word: str) -> str:
    return ("an " if word[:1] in "aeiou" else "a ") + word


def fmt(x: float) -> str:
    return f"{x:g}"


# ------------------------------------------------------------------ the file
def lint_file(path: str | Path) -> list[Problem]:
    p = Path(path)
    if not p.is_file():
        return [Problem("error", str(p), "file not found", "check the path")]
    return lint_text(p.read_text(encoding="utf-8"), str(p.name))


def lint_text(text: str, name: str = "input") -> list[Problem]:
    try:
        data = read_yaml(text)
    except RepeatedKey as e:
        return [Problem("error", name, str(e), "remove or rename one of the two")]
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        line = f"line {mark.line + 1}: " if mark else ""
        return [Problem("error", name, f"{line}this is not valid YAML ({getattr(e, 'problem', e)})",
                        "check the indentation and that every list item starts with '- '")]
    return lint(data)


def lint(data: Any) -> list[Problem]:
    return check(data)[0]


def check(data: Any) -> tuple[list[Problem], Ctx]:
    """Problems, and the context (resolved schema, entities, defaults) the later steps build on."""
    ctx = Ctx()
    ctx.problems = _check(ctx, data)
    return ctx.problems, ctx


def _check(ctx: Ctx, data: Any) -> list[Problem]:
    if not isinstance(data, dict):
        ctx.error("input", "the file should be a set of keys (dataset, seed, schema, questions, ...)",
                  "start from examples/caching-demo.yaml")
        return ctx.problems
    ctx.unknown_keys(data, TOP_KEYS, "input", "top-level key")
    for k, fix in (("dataset", "add e.g. dataset: caching-demo"), ("seed", "add e.g. seed: 7"),
                   ("schema", f"add e.g. schema: {{base: {(bases() or ['systems'])[0]}}}"),
                   ("questions", "add at least one question")):
        if k not in data:
            ctx.error("input", f'"{k}" is missing', fix)
    ds = data.get("dataset")
    if ds is not None and (not isinstance(ds, str) or not ds.replace("-", "").replace("_", "").isalnum()):
        ctx.error("dataset", f"{ds!r} cannot be used as a folder name", "use letters, digits, - and _ only")
    if "seed" in data and (not isinstance(data["seed"], int) or isinstance(data["seed"], bool)):
        ctx.error("seed", f"seed should be a whole number, got {data['seed']!r}")
    _defaults(ctx, data.get("defaults"))
    _schema(ctx, data.get("schema"), data.get("entities"))
    if ctx.schema is None:
        return ctx.problems          # without a schema, names and fields cannot be checked
    qs = data.get("questions")
    if qs is None:
        return ctx.problems
    if not isinstance(qs, list) or not qs:
        ctx.error("questions", "questions should be a list of questions, each starting with '- id: ...'")
        return ctx.problems
    for i, q in enumerate(qs):
        _question(ctx, i, q)
    _across(ctx, qs)
    return ctx.problems


# ------------------------------------------------------------------ defaults
def _defaults(ctx: Ctx, d: Any) -> None:
    if d is None:
        return
    if not isinstance(d, dict):
        ctx.error("defaults", "defaults should be a set of keys", f"keys: {choices_text(DEFAULTS)}")
        return
    ctx.unknown_keys(d, tuple(DEFAULTS), "defaults", "default")
    for k, v in d.items():
        if k in DEFAULTS:
            _setting(ctx, f"defaults › {k}", k, v)
            ctx.defaults[k] = v


def _setting(ctx: Ctx, where: str, k: str, v: Any) -> None:
    if k in ("papers_per_question", "distractors_per_question"):
        lo = 1 if k == "papers_per_question" else 0
        if not isinstance(v, int) or isinstance(v, bool) or v < lo:
            ctx.error(where, f"should be a whole number of at least {lo}, got {v!r}")
    elif k == "pages":
        if v is not None and (not is_number(v) or isinstance(v, bool) or not 1 <= v <= 30):
            ctx.error(where, f"should be a page count from 1 to 30, got {v!r}", "e.g. pages: 6 (null: natural length)")
    elif k == "words_per_page":
        if not isinstance(v, int) or isinstance(v, bool) or not 200 <= v <= 2000:
            ctx.error(where, f"should be a whole number of words from 200 to 2000, got {v!r}", "e.g. 750")
    elif k == "background_share":
        if not is_number(v) or not 0 <= v < 1:
            ctx.error(where, f"should be a share from 0 up to (not including) 1, got {v!r}", "e.g. 0.3")
    elif k == "difficulty":
        if not isinstance(v, dict):
            ctx.error(where, "should give a share per level", f"levels: {choices_text(DIFFICULTY)}")
            return
        ctx.unknown_keys(v, DIFFICULTY, where, "difficulty level")
        if any(not is_number(x) or x < 0 for x in v.values()):
            ctx.error(where, "each share should be a number of at least 0")
            return
        total = sum(v.values())
        if abs(total - 1) > 1e-6:
            ctx.error(where, f"the shares add up to {total:g}, not 1",
                      f"{'raise' if total < 1 else 'lower'} them by {abs(1 - total):g} in total")
    elif k == "years":
        if (not isinstance(v, list) or len(v) != 2 or not all(isinstance(x, int) for x in v) or v[0] > v[1]):
            ctx.error(where, f"should be [first year, last year], got {v!r}", "e.g. [2015, 2025]")
    elif k == "study_kinds":
        kinds = ("lab", "simulation", "deployment")
        if not isinstance(v, dict) or not v:
            ctx.error(where, "should give a share per study kind", f"kinds: {', '.join(kinds)}; e.g. {{lab: 1}}")
            return
        ctx.unknown_keys(v, kinds, where, "study kind")
        if any(not is_number(x) or x < 0 for x in v.values()) or abs(sum(v.values()) - 1) > 1e-6:
            ctx.error(where, f"the shares should be numbers of at least 0 that add up to 1, got {v!r}")
    elif k == "citations":
        if not isinstance(v, dict):
            ctx.error(where, "should be {per_paper: [low, high], disagreeing_share: share}")
            return
        ctx.unknown_keys(v, ("per_paper", "disagreeing_share"), where, "citation setting")
        pp = v.get("per_paper", [3, 8])
        if not isinstance(pp, list) or len(pp) != 2 or not all(isinstance(x, int) and x >= 0 for x in pp) \
                or pp[0] > pp[1]:
            ctx.error(where + " › per_paper", f"should be [low, high] whole numbers, got {pp!r}", "e.g. [3, 8]")
        ds = v.get("disagreeing_share", 0.2)
        if not is_number(ds) or not 0 <= ds <= 1:
            ctx.error(where + " › disagreeing_share", f"should be a share from 0 to 1, got {ds!r}")


# ------------------------------------------------------------------ schema and entities
def _schema(ctx: Ctx, s: Any, ents: Any) -> None:
    if s is None:
        return
    if isinstance(s, str):
        s = {"base": s}
    if not isinstance(s, dict):
        ctx.error("schema", "schema should be a set of keys (base, kinds, result)", "e.g. schema: {base: systems}")
        return
    ctx.unknown_keys(s, SCHEMA_KEYS, "schema", "schema key")
    base: dict[str, Any] = {}
    if "base" in s:
        if s["base"] in bases():
            base = read_base(s["base"])
        else:
            ctx.error("schema › base", f'there is no ready-made schema "{s["base"]}". '
                      f'{did_you_mean(s["base"], bases())}'.strip(), f"ready-made schemas: {choices_text(bases())}")
            return
    raw_kinds: dict[str, dict[str, Any]] = {k: dict(v.get("fields", {})) for k, v in BUILTIN_KINDS.items()}
    for k, v in (base.get("kinds") or {}).items():
        raw_kinds[k] = dict((v or {}).get("fields", {}))
    user_kinds = s.get("kinds") or {}
    if not isinstance(user_kinds, dict):
        ctx.error("schema › kinds", "kinds should be a set of kinds, e.g. approach: {fields: {family: text}}")
        user_kinds = {}
    for k, v in user_kinds.items():
        where = f"schema › kinds › {k}"
        if k in BUILTIN_KINDS:
            ctx.error(where, f'"{k}" is built in and cannot be redeclared', "pick another name")
            continue
        if k == WITHOUT:
            ctx.error(where, f'"{WITHOUT}" is a built-in result field (for ablations)', "pick another name")
            continue
        if v is None:
            v = {}
        if not isinstance(v, dict) or set(v) - {"fields"}:
            ctx.error(where, "a kind should be written as {fields: {name: type, ...}}")
            continue
        fields = v.get("fields") or {}
        if not isinstance(fields, dict):
            ctx.error(where + " › fields", "fields should be a set of name: type")
            continue
        merged = dict(raw_kinds.get(k, {}))
        for fname, spec in fields.items():
            old = merged.get(fname)
            # a user type without a range keeps the base schema's range for the same field
            if isinstance(spec, str) and isinstance(old, dict) and old.get("type") == spec and "range" in old:
                spec = {"type": spec, "range": old["range"]}
            merged[fname] = spec
        raw_kinds[k] = merged
    kinds: dict[str, dict[str, Field]] = {}
    for k, fields in raw_kinds.items():
        kinds[k] = {}
        for fname, spec in fields.items():
            f = _field(ctx, f"schema › kinds › {k} › {fname}", spec, set(raw_kinds))
            if f:
                kinds[k][fname] = f
    result = dict(base.get("result") or {})
    ur = s.get("result")
    if ur is not None:
        if not isinstance(ur, dict):
            ctx.error("schema › result", "result should be {about: [kinds], measure: kind}")
        else:
            ctx.unknown_keys(ur, ("about", "measure"), "schema › result", "result key")
            result.update(ur)
    about = result.get("about")
    measure = result.get("measure")
    sch = Schema(kinds, [], None, {}, s.get("base"))
    ctx.schema = sch
    if not isinstance(about, list) or not about:
        ctx.error("schema › result › about", "say what one result is about, as a list of kinds",
                  "e.g. about: [approach, workload, condition]")
    else:
        for k in about:
            if ctx.is_kind(k, "schema › result › about") and k in BUILTIN_KINDS:
                ctx.error("schema › result › about", f'"{k}" is built in; every result already belongs to one')
            elif k in kinds:
                sch.result_about.append(k)
    if measure is None:
        ctx.error("schema › result › measure", "say which kind is the measure", "e.g. measure: measure")
    elif ctx.is_kind(measure, "schema › result › measure"):
        mf = kinds[measure]
        if "unit" not in mf or "better" not in mf or sorted(mf["better"].choices) != ["higher", "lower"]:
            ctx.error(f"schema › kinds › {measure}", "the measure kind needs the fields unit and better",
                      f"write: {measure}: {{fields: {{unit: text, better: [lower, higher]}}}}")
        sch.measure_kind = measure
    _entities(ctx, base.get("entities") or {}, ents)


def _field(ctx: Ctx, where: str, spec: Any, kind_names: set[str]) -> Field | None:
    rng = None
    if isinstance(spec, dict):
        bad = set(spec) - {"type", "range"}
        if bad or "type" not in spec:
            ctx.error(where, "a field with details should be {type: ..., range: [low, high]}")
            return None
        rng, spec = spec.get("range"), spec["type"]
    if isinstance(spec, list):
        if not spec or not all(isinstance(c, (str, int)) for c in spec):
            ctx.error(where, "a list of choices should list at least one word")
            return None
        if rng is not None:
            ctx.error(where, "a list of choices cannot have a range")
        return Field("choice", choices=[str(c) for c in spec])
    if not isinstance(spec, str):
        ctx.error(where, f"unknown field type {spec!r}", f"types: {choices_text(BASIC_TYPES)}, a list, or a kind")
        return None
    if spec in kind_names:
        if rng is not None:
            ctx.error(where, "a reference to another kind cannot have a range")
        return Field("ref", ref=spec)
    if spec not in BASIC_TYPES:
        hint = did_you_mean(spec, list(BASIC_TYPES) + sorted(kind_names))
        ctx.error(where, f'"{spec}" is not a field type. {hint}'.strip(),
                  f"types: {choices_text(BASIC_TYPES)}, a list of choices, or the name of a kind")
        return None
    if rng is not None:
        if spec not in NUMERIC:
            ctx.error(where, f"a {spec} field cannot have a range")
            return None
        if not isinstance(rng, list) or len(rng) != 2 or not all(is_number(x) for x in rng) or rng[0] >= rng[1]:
            ctx.error(where, f"range should be [low, high] with low below high, got {rng!r}")
            return None
        return Field(spec, range=(rng[0], rng[1]))
    if spec == "count":
        return Field(spec, range=(0, float("inf")))
    if spec == "fraction":
        return Field(spec, range=(0, 1))
    return Field(spec)


def _entities(ctx: Ctx, base: dict[str, Any], user: Any) -> None:
    sch = ctx.schema
    assert sch is not None
    for k, items in base.items():
        for e in items or []:
            n = entity_name(e)
            if n is not None:
                sch.entities.setdefault(k, {})[n] = dict(e) if isinstance(e, dict) else {"name": n}
    if user is None:
        return
    if not isinstance(user, dict):
        ctx.error("entities", "entities should be listed per kind, e.g. approach: [AdaptiveCache]")
        return
    for k, items in user.items():
        where = f"entities › {k}"
        if not ctx.is_kind(k, where):
            continue
        if k in BUILTIN_KINDS:
            ctx.error(where, f"{k}s are invented by the build and cannot be listed")
            continue
        if not isinstance(items, list):
            ctx.error(where, "should be a list, e.g. [LRU, {name: ARC, family: adaptive}]")
            continue
        seen: set[str] = set()
        for e in items:
            n = entity_name(e)
            if n is None:
                ctx.error(where, f"{e!r} has no name", "write a name, or {name: ..., field: value}")
                continue
            if n in seen:
                ctx.error(where, f'"{n}" is listed twice')
            seen.add(n)
            # a name the base schema already has: your fields add to (or override) the base's
            base_e = sch.entities.get(k, {}).get(n, {})
            sch.entities.setdefault(k, {})[n] = base_e | (dict(e) if isinstance(e, dict) else {"name": n})
    # check every entity's fields once all names are known (references may point forward)
    for k, named in sch.entities.items():
        fields = sch.kinds.get(k, {})
        allowed = ["name"] + list(fields) + (["range"] if k == sch.measure_kind else [])
        for n, e in named.items():
            where = f"entities › {k} › {n}"
            ctx.unknown_keys(e, allowed, where, f"field of {k}")
            for fname, v in e.items():
                if fname in fields:
                    ctx.check_value(fields[fname], v, where, fname)
            if k == sch.measure_kind:
                for need in ("unit", "better"):
                    if need not in e:
                        ctx.error(where, f"a measure needs {need}", f"add {need}: ..." +
                                  (" (lower or higher)" if need == "better" else ""))
                r = e.get("range")
                if r is not None and (not isinstance(r, list) or len(r) != 2 or not all(is_number(x) for x in r)
                                      or r[0] >= r[1]):
                    ctx.error(where, f"range should be [low, high] with low below high, got {r!r}")


# ------------------------------------------------------------------ questions
def qname(i: int, q: Any) -> str:
    return f"questions › {q.get('id')}" if isinstance(q, dict) and q.get("id") is not None else f"questions › #{i + 1}"


def _question(ctx: Ctx, i: int, q: Any) -> None:
    where = qname(i, q)
    if not isinstance(q, dict):
        ctx.error(where, "a question should be a set of keys (id, text, about, answer)")
        return
    for k in q:
        if k in ("background_share", "years", "citations", "words_per_page"):
            ctx.error(where, f'"{k}" is set for the whole dataset, not per question', f"move it to defaults › {k}")
        elif k not in QUESTION_KEYS:
            ctx.error(where, f'"{k}" is not a question key. {did_you_mean(k, QUESTION_KEYS)}'.strip(),
                      f"question keys: {choices_text(QUESTION_KEYS)}")
    for k in ("id", "text", "about", "answer"):
        if k not in q:
            ctx.error(where, f'"{k}" is missing')
    if "text" in q and (not isinstance(q["text"], str) or not q["text"].strip()):
        ctx.error(where + " › text", "text should be the question, written out")
    papers = q.get("papers_per_question", ctx.defaults.get("papers_per_question", 4))
    for k in PER_QUESTION:
        if k in q:
            _setting(ctx, f"{where} › {k}", k, q[k])
    if not isinstance(papers, int):
        papers = 4
    about = q.get("about")
    if about is not None and not isinstance(about, dict):
        ctx.error(where + " › about", "about should be a set of kind: name, e.g. {approach: LRU, measure: p99 latency}")
        about = None
    if about is not None:
        check_about(ctx, about, where + " › about")
    ans = q.get("answer")
    if ans is None or about is None:
        return
    if not isinstance(ans, dict) or "op" not in ans:
        ctx.error(where + " › answer", "the answer should name an op, e.g. answer: {op: compare, ...}",
                  f"ops: {choices_text(ops_.registry())}")
        return
    op = ops_.registry().get(str(ans["op"]))
    if op is None:
        ctx.error(where + " › answer › op", f'"{ans["op"]}" is not a known op. '
                  f'{did_you_mean(ans["op"], ops_.registry())}'.strip(), f"ops: {choices_text(ops_.registry())}")
        return
    ctx.unknown_keys(ans, ("op",) + op.required + op.optional, where + " › answer", f"key of the {op.name} answer")
    for k in op.required:
        if k not in ans:
            ctx.error(where + " › answer", f'the {op.name} answer needs "{k}"', f"see docs/ops.md#{op.name}")
    if any(k not in ans for k in op.required):
        return
    op.check(ctx, q, about, ans, papers, where)
    precision_notes(ctx, ans, where + " › answer")
    ev = q.get("evidence_level")
    if ev is not None and not isinstance(ev, bool):
        ctx.error(where + " › evidence_level", f"should be true or false, got {ev!r}")
    elif ev and not op.evidence_level:
        ctx.error(where + " › evidence_level", f"a {op.name} answer cannot be spread over several papers",
                  "set evidence_level: false or remove it")
    oc = q.get("overclaiming_papers")
    if oc is not None:
        if not op.overclaim:
            ctx.error(where + " › overclaiming_papers", f"overclaiming works only with compare and best, not {op.name}",
                      "remove overclaiming_papers")
        elif not isinstance(oc, int) or isinstance(oc, bool) or not 0 <= oc <= papers:
            ctx.error(where + " › overclaiming_papers",
                      f"should be a whole number from 0 to the question's papers ({papers}), got {oc!r}")


def precision_notes(ctx: Ctx, ans: dict[str, Any], where: str) -> None:
    """Each number of an answer is read at the precision written: +- half a unit of its last decimal. Papers report
    it at that precision; gold uses it and also keeps the exact value."""
    from paperbuilder.facts import answer_decimals
    for path, d in answer_decimals(ans).items():
        v: Any = ans
        for part in path.split("."):
            v = v[int(part)] if isinstance(v, list) else v[part]
        text = getattr(v, "text", None) or (f"{v:.{d}f}" if isinstance(v, float) else str(v))
        half = 0.5 * 10.0 ** -d
        ctx.note(f"{where} › {path.replace('.', ' › ')}",
                 f"{text} is read as {text} ± {half:.{d + 1}f} (from {v - half:.{d + 1}f} to {v + half:.{d + 1}f}): "
                 f"papers report it with {d} decimal{'s' if d != 1 else ''}, and gold keeps it as written plus the "
                 "exact value; write more decimals for a tighter answer")


def check_about(ctx: Ctx, about: dict[str, Any], where: str) -> None:
    """Each key is a kind (or `without`); each value is a name, field values, or {all: [...]} / {any: [...]}."""
    if not about:
        ctx.error(where, "about is empty", "name at least one thing the question is about")
    sy, py = (about.get(k).get("year") if isinstance(about.get(k), dict) else None for k in ("study", "paper"))
    if sy is not None and py is not None and str(sy) != str(py):
        ctx.error(where, f"a study's year is the year of the paper that reports it, so study year {sy} and paper "
                  f"year {py} cannot both hold", f"give the year once, e.g. study: {{year: {sy}}}")
    for k, v in about.items():
        w = f"{where} › {k}"
        if k == WITHOUT:
            if "component" not in ctx.kinds:
                ctx.error(w, f'"{WITHOUT}" needs a component kind in the schema')
            elif not isinstance(v, (str, int, float)):
                ctx.error(w, f"{WITHOUT} takes one component name")
            else:
                ctx.check_name("component", v, w)
            continue
        if not ctx.is_kind(k, w):
            continue
        if isinstance(v, list):
            ctx.error(w, "several names must say how they combine",
                      f"write {k}: {{all: [...]}} (each of these) or {k}: {{any: [...]}} (one of these)")
        elif isinstance(v, dict) and len(v) == 1 and next(iter(v)) in ("all", "any"):
            names = next(iter(v.values()))
            if not isinstance(names, list) or len(names) < 2:
                ctx.error(w, "all / any should list at least two names")
            else:
                for n in names:
                    ctx.check_name(k, n, w, must_exist=(k == ctx.measure_kind))
        elif isinstance(v, dict):
            fields = ctx.kinds[k]
            for fname, fv in v.items():
                if fname in fields:
                    ctx.check_value(fields[fname], fv, w, fname)
                else:
                    ctx.error(w, f'{k} has no field "{fname}". {did_you_mean(fname, fields)}'.strip(),
                              f"fields of {k}: {choices_text(fields) or '(none)'}")
        elif isinstance(v, (str, int, float)) and not isinstance(v, bool):
            ctx.check_name(k, v, w, must_exist=(k == ctx.measure_kind))
        else:
            ctx.error(w, f"{v!r} is not a name or a set of field values")


def _across(ctx: Ctx, qs: list[Any]) -> None:
    """Duplicate ids, and the same question asked twice with different answers."""
    seen: dict[str, int] = {}
    asked: dict[str, tuple[str, str]] = {}
    for i, q in enumerate(qs):
        if not isinstance(q, dict) or q.get("id") is None:
            continue
        qid = str(q["id"])
        if qid in seen:
            ctx.error(qname(i, q), f'the id "{qid}" is used twice', "give each question its own id")
        seen[qid] = i
        ans = q.get("answer")
        if not isinstance(ans, dict) or "op" not in ans:
            continue
        op = ops_.registry().get(str(ans["op"]))
        if op is None:
            continue
        key = json.dumps([q.get("about"), ans["op"], {k: ans.get(k) for k in op.asks}], sort_keys=True, default=str)
        got = json.dumps({k: v for k, v in ans.items() if k not in op.asks and k != "op"}, sort_keys=True, default=str)
        if key in asked and asked[key][1] != got:
            ctx.error(qname(i, q), f'asks the same as {asked[key][0]} but gives a different answer; both cannot hold',
                      "make the answers equal, or change what one of them is about")
        asked.setdefault(key, (qid, got))
