"""Ops: the answer types. Each op documents the answer shape it expects (docs/ops.md) and checks it here.

Phase 1 has the shape checks only; solving (answer -> facts) and recomputing (facts -> answer) come in Phase 2.
New ops are plugins: a class like `Op`, registered under the entry point group "paperbuilder.ops".
"""
from __future__ import annotations

from functools import cache
from importlib.metadata import entry_points
from typing import Any, ClassVar

from paperbuilder.schema import BUILTIN_KINDS, WITHOUT, is_number

DIRECTIONS = ("improves", "no_effect", "worsens")


class Op:
    name: ClassVar[str] = ""
    required: ClassVar[tuple[str, ...]] = ()
    optional: ClassVar[tuple[str, ...]] = ()
    asks: ClassVar[tuple[str, ...]] = ()          # op keys that are part of the question (not the answer)
    evidence_level: ClassVar[bool] = True         # may the answer be spread so no single paper states it?
    overclaim: ClassVar[bool] = False             # may papers overclaim on it?
    needs_measure: ClassVar[bool] = True

    def check(self, ctx, q: dict[str, Any], about: dict[str, Any], ans: dict[str, Any], papers: int,
              where: str) -> None:
        """Add problems to ctx. `where` is the question's place, e.g. 'questions › q1'."""
        if self.needs_measure:
            measure(ctx, about, where, self.name)
        result_kinds_only(ctx, about, where, self.name)


# ------------------------------------------------------------------ helpers
def measure(ctx, about: dict[str, Any], where: str, op: str) -> dict[str, Any] | None:
    mk = ctx.measure_kind
    v = about.get(mk) if mk else None
    if v is None:
        ctx.error(where + " › about", f"a {op} question must name one {mk}", f"add {mk}: <name> to about")
        return None
    if not isinstance(v, (str, int, float)) or isinstance(v, bool):
        ctx.error(where + f" › about › {mk}", f"a {op} question must name exactly one {mk}",
                  "results are only pooled or ranked on one measure")
        return None
    return ctx.names(mk).get(str(v))


def result_kinds_only(ctx, about: dict[str, Any], where: str, op: str) -> None:
    allowed = set(ctx.schema.result_about) | {ctx.measure_kind, WITHOUT} | set(BUILTIN_KINDS)
    for k in about:
        if k in ctx.kinds and k not in allowed:
            ctx.error(where + f" › about › {k}",
                      f"a result is about {', '.join(ctx.schema.result_about)}; {k} cannot be used in a {op} question",
                      f"use {WITHOUT}: <{k}> for an ablation" if k == "component" else
                      "add it to schema › result › about, or remove it here")


def single_name(v: Any) -> bool:
    return isinstance(v, (str, int, float)) and not isinstance(v, bool)


def change(ctx, w: str, v: Any, positive: bool = False) -> float | None:
    """A {value, unit: "%"} change."""
    if not isinstance(v, dict) or set(v) != {"value", "unit"}:
        ctx.error(w, f"should be {{value: number, unit: \"%\"}}, got {v!r}")
        return None
    if v["unit"] != "%":
        ctx.error(w, f'the unit should be "%", got {v["unit"]!r}', "changes are given in percent")
    x = v["value"]
    if not is_number(x):
        ctx.error(w, f"value should be a number, got {x!r}")
        return None
    if positive and x <= 0:
        ctx.error(w, f"should be above 0, got {x}")
    if x <= -100:
        ctx.error(w, f"a change of {x}% would make the value zero or negative", "use a change above -100%")
    return x


def value_in_unit(ctx, w: str, v: Any, m: dict[str, Any] | None) -> None:
    """A reported {value, unit} of measure m."""
    if not isinstance(v, dict) or "value" not in v or "unit" not in v:
        ctx.error(w, f"should be {{value: number, unit: ...}}, got {v!r}")
        return
    unit_and_range(ctx, w, v["value"], v["unit"], m)


def unit_and_range(ctx, w: str, value: Any, unit: Any, m: dict[str, Any] | None) -> None:
    if not is_number(value):
        ctx.error(w, f"value should be a number, got {value!r}")
        return
    if m is None:
        return
    if str(unit) != str(m.get("unit")):
        ctx.error(w, f'the unit "{unit}" does not match {m["name"]}, which is measured in "{m.get("unit")}"',
                  f'write unit: {m.get("unit")}')
    r = m.get("range")
    if isinstance(r, list) and len(r) == 2 and not r[0] <= value <= r[1]:
        ctx.error(w, f'{value} is outside the range of {m["name"]} ({r[0]:g}–{r[1]:g} {m.get("unit")})',
                  "change the value, or the measure's range")


def kind_key(ctx, w: str, kind: Any, about: dict[str, Any], *, builtin: bool = False) -> bool:
    if kind in BUILTIN_KINDS and not builtin:
        ctx.error(w, f"{kind}s cannot be used here")
        return False
    if not ctx.is_kind(kind, w):
        return False
    if kind in about:
        ctx.error(w, f"about already fixes {kind}, so there is nothing left to rank or list",
                  f"remove {kind} from about")
        return False
    return True


# ------------------------------------------------------------------ built-in ops
class Compare(Op):
    name = "compare"
    required = ("against", "studies", "pooled_change")
    optional = ("direction",)
    asks = ("against",)
    overclaim = True

    def check(self, ctx, q, about, ans, papers, where):
        super().check(ctx, q, about, ans, papers, where)
        w = where + " › answer"
        m = ctx.measure_of(about)
        ag = ans["against"]
        if not isinstance(ag, dict) or not ag:
            ctx.error(w + " › against", "against should list what differs on the other side, e.g. {approach: LRU}")
        else:
            for k, v in ag.items():
                wk = f"{w} › against › {k}"
                if k == ctx.measure_kind:
                    ctx.error(wk, f"a compare holds the {k} fixed; it cannot change",
                              f"ask two questions, one per {k}")
                elif k != WITHOUT and k not in ctx.schema.result_about:
                    if ctx.is_kind(k, wk):
                        ctx.error(wk, f"{k} is not something a result is about, so it cannot change",
                                  f"use one of: {', '.join(ctx.schema.result_about)}, or {WITHOUT}")
                elif not single_name(v):
                    ctx.error(wk, "against takes one name per field")
                elif k == WITHOUT:
                    if "component" not in ctx.kinds:
                        ctx.error(wk, f'"{WITHOUT}" needs a component kind in the schema')
                    elif ctx.check_name("component", v, wk):
                        part = ctx.names("component").get(str(v), {}).get("part_of")
                        if part is not None and single_name(about.get("approach")) and \
                                str(part) != str(about["approach"]):
                            ctx.error(wk, f'"{v}" is part of {part}, not of {about["approach"]}')
                else:
                    ctx.check_name(k, v, wk)
                    if k not in about:
                        ctx.error(wk, f"against changes {k}, but about does not say which {k} the first side uses",
                                  f"add {k} to about")
                    elif str(about[k]) == str(v):
                        ctx.error(wk, f"against gives the same {k} as about, so nothing differs",
                                  "name a different one")
        st = ans["studies"]
        total = None
        if not isinstance(st, dict):
            ctx.error(w + " › studies", "should count studies per outcome, e.g. {improves: 3, no_effect: 1, worsens: 0}")
        else:
            ctx.unknown_keys(st, DIRECTIONS, w + " › studies", "study outcome")
            if any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in st.values()):
                ctx.error(w + " › studies", "each count should be a whole number of at least 0")
            else:
                n = {d: st.get(d, 0) for d in DIRECTIONS}
                total = sum(n.values())
                if total == 0:
                    ctx.error(w + " › studies", "there should be at least one study")
                elif total > papers:
                    ctx.error(w + " › studies", f"{total} studies do not fit in {papers} papers (one study per paper)",
                              f"set papers_per_question: {total} or more")
                elif q.get("evidence_level") is True and total < 2:
                    ctx.error(where + " › evidence_level",
                              "with one study, that study's paper states the answer, so it cannot be evidence-level",
                              "add studies, or set evidence_level: false")
                derived = next((d for d in DIRECTIONS if n[d] == total), "mixed")
                if "direction" in ans:
                    d = ans["direction"]
                    if d not in DIRECTIONS + ("mixed",):
                        ctx.error(w + " › direction", f'"{d}" is not a direction', "improves, no_effect, worsens, mixed")
                    elif d != derived:
                        ctx.error(w + " › direction", f'the studies give "{derived}", not "{d}"',
                                  f"write direction: {derived}, or remove it (it is derived from studies)")
                x = change(ctx, w + " › pooled_change", ans["pooled_change"])
                if x is not None and m is not None and m.get("better") in ("lower", "higher") and total:
                    better_sign = -1 if m["better"] == "lower" else 1
                    side = 0 if x == 0 else (1 if x * better_sign > 0 else -1)   # 1 = improving side
                    if side == 1 and n["improves"] == 0:
                        ctx.error(w + " › pooled_change", f"a pooled {x:+g}% is an improvement for {m['name']} "
                                  f"({m['better']} is better), but no study improves",
                                  "flip the sign, or make at least one study improve")
                    if side == -1 and n["worsens"] == 0:
                        ctx.error(w + " › pooled_change", f"a pooled {x:+g}% is a worsening for {m['name']} "
                                  f"({m['better']} is better), but no study worsens",
                                  "flip the sign, or make at least one study worsen")
        if total is None:
            change(ctx, w + " › pooled_change", ans["pooled_change"])


class Best(Op):
    name = "best"
    required = ("among", "item", "margin_over_second")
    asks = ("among",)
    overclaim = True

    def check(self, ctx, q, about, ans, papers, where):
        super().check(ctx, q, about, ans, papers, where)
        w = where + " › answer"
        among = ans["among"]
        if kind_key(ctx, w + " › among", among, about):
            if among not in ctx.schema.result_about:
                ctx.error(w + " › among", f"results are not about {among}, so they cannot be ranked by it",
                          f"use one of: {', '.join(ctx.schema.result_about)}")
            elif single_name(ans["item"]):
                ctx.check_name(among, ans["item"], w + " › item")
            else:
                ctx.error(w + " › item", "item should be one name")
        change(ctx, w + " › margin_over_second", ans["margin_over_second"], positive=True)


class Lookup(Op):
    name = "lookup"
    required = ("value", "unit")
    optional = ("spread",)
    evidence_level = False

    def check(self, ctx, q, about, ans, papers, where):
        super().check(ctx, q, about, ans, papers, where)
        w = where + " › answer"
        unit_and_range(ctx, w, ans["value"], ans["unit"], ctx.measure_of(about))
        if "spread" in ans and (not is_number(ans["spread"]) or ans["spread"] < 0):
            ctx.error(w + " › spread", f"spread should be a number of at least 0, got {ans['spread']!r}")
        open_ = [k for k in ctx.schema.result_about if k not in about]
        if open_ and "study" not in about:
            ctx.warn(where + " › about", f"about leaves {', '.join(open_)} open, so it may match more than one result",
                     f"add {', '.join(open_)} or a study (e.g. study: {{year: 2021}}) to about")


class Trend(Op):
    name = "trend"
    required = ("direction", "from", "to")
    optional = ("over",)
    asks = ("over",)

    def check(self, ctx, q, about, ans, papers, where):
        super().check(ctx, q, about, ans, papers, where)
        w = where + " › answer"
        if ans["direction"] not in ("rising", "falling", "flat"):
            ctx.error(w + " › direction", f'"{ans["direction"]}" is not a trend direction', "rising, falling, flat")
        lo, hi = ctx.defaults["years"]
        a, b = ans["from"], ans["to"]
        if not all(isinstance(x, int) and not isinstance(x, bool) for x in (a, b)):
            ctx.error(w, "from and to should be years")
        elif a >= b:
            ctx.error(w, f"from ({a}) should be before to ({b})")
        elif a < lo or b > hi:
            ctx.error(w, f"{a}–{b} is outside the dataset's years {lo}–{hi}", "change the years, or defaults › years")
        if papers < 2:
            ctx.error(where, "a trend needs results from at least 2 papers", "set papers_per_question: 2 or more")
        over = ans.get("over", "study.year")
        kind, _, fname = str(over).partition(".")
        if kind not in ctx.kinds or ctx.kinds[kind].get(fname) is None or \
                ctx.kinds[kind][fname].type not in ("year", "number", "count"):
            ctx.error(w + " › over", f'"{over}" is not a year or number field', "e.g. over: study.year")


class List(Op):
    name = "list"
    required = ("of", "items")
    asks = ("of",)
    needs_measure = False

    def check(self, ctx, q, about, ans, papers, where):
        super().check(ctx, q, about, ans, papers, where)
        w = where + " › answer"
        ok = kind_key(ctx, w + " › of", ans["of"], about)
        items = ans["items"]
        if not isinstance(items, list) or not items:
            ctx.error(w + " › items", "items should be a list of at least one name")
            return
        if len(set(map(str, items))) != len(items):
            ctx.error(w + " › items", "a name is listed twice")
        if ok:
            for n in items:
                ctx.check_name(ans["of"], n, w + " › items", must_exist=(ans["of"] == ctx.measure_kind))


class Count(Op):
    name = "count"
    required = ("of", "n")
    asks = ("of",)
    needs_measure = False

    def check(self, ctx, q, about, ans, papers, where):
        super().check(ctx, q, about, ans, papers, where)
        w = where + " › answer"
        of = ans["of"]
        kind_key(ctx, w + " › of", of, about, builtin=True)
        n = ans["n"]
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            ctx.error(w + " › n", f"n should be a whole number of at least 0, got {n!r}")
        elif of in BUILTIN_KINDS and n > papers:
            ctx.error(w + " › n", f"{n} {of}s do not fit in {papers} papers (one study per paper)",
                      f"set papers_per_question: {n} or more")


class Conflict(Op):
    name = "conflict"
    required = ("values",)
    optional = ("cited",)

    def check(self, ctx, q, about, ans, papers, where):
        super().check(ctx, q, about, ans, papers, where)
        w = where + " › answer › values"
        m = ctx.measure_of(about)
        vs = ans["values"]
        if not isinstance(vs, list) or len(vs) != 2:
            ctx.error(w, "should list exactly two results, e.g. [{value: 9.8, unit: ms}, {value: 21.5, unit: ms}]")
        else:
            for v in vs:
                value_in_unit(ctx, w, v, m)
            if all(isinstance(v, dict) for v in vs) and vs[0].get("value") == vs[1].get("value"):
                ctx.error(w, "the two values are equal, so they do not disagree")
        if "cited" in ans and not isinstance(ans["cited"], bool):
            ctx.error(where + " › answer › cited", "cited should be true or false")
        if papers < 2:
            ctx.error(where, "a conflict needs at least 2 papers", "set papers_per_question: 2 or more")


class Absent(Op):
    name = "absent"
    evidence_level = False
    needs_measure = False


BUILTIN: dict[str, Op] = {o.name: o for o in (Compare(), Best(), Lookup(), Trend(), List(), Count(), Conflict(),
                                               Absent())}


@cache
def registry() -> dict[str, Op]:
    """Built-in ops plus plugins from the entry point group "paperbuilder.ops" (a plugin cannot replace a built-in)."""
    out = dict(BUILTIN)
    for ep in entry_points(group="paperbuilder.ops"):
        op = ep.load()()
        out.setdefault(op.name, op)
    return out
