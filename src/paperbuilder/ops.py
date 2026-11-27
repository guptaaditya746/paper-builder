"""Ops: the answer types. Each op documents the answer shape it expects (docs/ops.md) and checks it here.

Each op has three parts: check (the answer's shape, used by lint), solve (answer -> facts in the solution) and
recompute (facts -> answer). The rules for reading facts back are in facts.py. New ops are plugins: a class like `Op`, registered under the entry point group "paperbuilder.ops".
"""
from __future__ import annotations

import copy
import math
from functools import cache
from importlib.metadata import entry_points
from typing import Any, ClassVar

from paperbuilder import facts as F
from paperbuilder.facts import Impossible, NotYet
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

    def solve(self, sc, q: dict[str, Any]) -> None:
        """Add facts to sc.sol that make q's answer true, or raise Impossible with a reason."""
        raise NotYet(f"{self.name} questions")

    def recompute(self, sc, q: dict[str, Any], sol: F.Solution) -> dict[str, Any]:
        """The answer as read back from the facts in sol."""
        raise NotYet(f"{self.name} questions")

    def differences(self, given: dict[str, Any], got: dict[str, Any]) -> list[str]:
        """Plain-word differences between the given answer and the recomputed one; empty when they agree."""
        return []

    def matching(self, sc, q: dict[str, Any], sol: F.Solution) -> list[F.Result]:
        return [r for r in sol.results if F.result_matches(sol, r, q["about"], sc.mk)]

    def keep_if_right(self, sc, q: dict[str, Any], trial: F.Solution) -> bool:
        """Keep the trial solution when the answer recomputed from it equals the given answer."""
        if self.differences(q["answer"], self.recompute(sc, q, trial)):
            return False
        sc.sol = trial
        return True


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


def same_number(given: Any, got: Any) -> bool:
    """got, rounded to the decimals given was written with, equals given."""
    return got is not None and F.rounded(got, F.decimals_of(given)) == float(given)


def name_of(sol: F.Solution, eid: str) -> str:
    e = sol.entities.get(eid)
    return (e.name if e and e.name else eid)


def sd_for(rng, value: float, d: int) -> float:
    """A reported standard deviation of 2-10% of the value, at the value's decimals (at least one last digit)."""
    return max(F.rounded(value * rng.uniform(0.02, 0.10), d), 10.0 ** -d)


def pct(y: float) -> float:
    return (math.exp(y) - 1) * 100


YMAX = math.log(3)       # a study's change is at most 3x either way
CV = (0.02, 0.10)        # a result's spread (standard deviation) is 2-10% of its value
RUNS = (3, 5, 10)
A_SAFE, B_SAFE = 1.1 * F.Z, 0.9 * F.Z   # improves/worsens: |y| >= 1.1*1.96*se; no_effect: |y| <= 0.9*1.96*se


# ---- compare: exact bounds of the pooled change
# A study's log ratio y must lie in a box that depends on its standard error se: [k_lo*se + c_lo, k_hi*se + c_hi].
# The pooled change is the weighted mean sum(w*y)/sum(w), w = 1/se^2, so its largest value is
#   max over se_i in [smin, smax] of sum(w_i * hi_i(se_i)) / sum(w_i),
# a ratio of separable sums: Dinkelbach's method finds it exactly, because each study's inner problem
#   max over se of (k*se + c - lam) / se^2
# has its maximum at an end of [smin, smax] or at se = -2(c - lam)/k.

def box_ends(d: str, sign: int, ymax: float) -> tuple[tuple[float, float], tuple[float, float]]:
    """((k_lo, c_lo), (k_hi, c_hi)) of the box for outcome d; sign = +1 when higher is better."""
    if d == "no_effect":
        return (-B_SAFE, 0.0), (B_SAFE, 0.0)
    s = sign if d == "improves" else -sign
    return ((A_SAFE, 0.0), (0.0, ymax)) if s > 0 else ((0.0, -ymax), (-A_SAFE, 0.0))


def box(e, se: float) -> tuple[float, float]:
    (kl, cl), (kh, ch) = e
    return kl * se + cl, kh * se + ch


def se_range(runs: tuple[int, ...]) -> tuple[float, float]:
    """Standard errors a study can have: sqrt(cv_a^2 + cv_b^2) / sqrt(runs), cv in CV. Contiguous for RUNS."""
    return math.sqrt(2) * CV[0] / math.sqrt(max(runs)), math.sqrt(2) * CV[1] / math.sqrt(min(runs))


def extreme(ends, smin: float, smax: float, upper: bool) -> tuple[float, list[float]]:
    """The exact largest (upper) or smallest pooled y, and the standard errors that reach it."""
    sgn = 1 if upper else -1
    lines = [(sgn * e[1 if upper else 0][0], sgn * e[1 if upper else 0][1]) for e in ends]

    def value(ses):
        ws = [1 / s ** 2 for s in ses]
        return sum(w * (k * s + c) for w, s, (k, c) in zip(ws, ses, lines)) / sum(ws)

    ses = [smin] * len(lines)
    lam = value(ses)
    for _ in range(200):
        best = []
        for k, c in lines:
            cands = [smin, smax]
            if k:
                x = -2 * (c - lam) / k
                if smin < x < smax:
                    cands.append(x)
            best.append(max(cands, key=lambda s: (k * s + c - lam) / s ** 2))
        new = value(best)
        ses = best
        if abs(new - lam) < 1e-13:
            break
        lam = new
    return sgn * value(ses), ses


def bounds_at(ends, ses) -> tuple[float, float]:
    ws = [1 / s ** 2 for s in ses]
    boxes = [box(e, s) for e, s in zip(ends, ses)]
    return (sum(w * x for w, (x, _) in zip(ws, boxes)) / sum(ws), sum(w * y for w, (_, y) in zip(ws, boxes)) / sum(ws))


def path_point(ends, se_low, se_high, target: float, jitter: float) -> list[float]:
    """Standard errors on the straight path from the lowest-reaching to the highest-reaching studies at which the
    target lies inside [low, high]. One exists because both ends are continuous in the path and low <= high."""
    def at(t):
        return [a + t * (b - a) for a, b in zip(se_low, se_high)]
    if bounds_at(ends, at(0))[1] >= target:
        t_ok = 0.0
    else:
        a, b = 0.0, 1.0                         # first t whose high reaches the target; there low <= high = target
        for _ in range(100):
            mid = (a + b) / 2
            a, b = (a, mid) if bounds_at(ends, at(mid))[1] >= target else (mid, b)
        t_ok = b
    t = min(1.0, t_ok + jitter)                 # move a little inward when that still contains the target
    lo_, hi_ = bounds_at(ends, at(t))
    return at(t) if lo_ <= target <= hi_ else at(t_ok)


def shift_to(boxes, ws, target: float, y0: list[float]) -> list[float] | None:
    """y_i = clamp(y0_i + lam) with the weighted mean equal to target; None if the boxes cannot reach it."""
    W = sum(ws)
    if not sum(w * a for w, (a, _) in zip(ws, boxes)) / W <= target <= sum(w * b for w, (_, b) in zip(ws, boxes)) / W:
        return None
    span = max(b - a for a, b in boxes) + max(abs(y) for y in y0) + abs(target) + 1
    a_, b_ = -span, span
    for _ in range(200):
        mid = (a_ + b_) / 2
        m_ = sum(w * min(max(y + mid, a), b) for w, y, (a, b) in zip(ws, y0, boxes)) / W
        a_, b_ = (mid, b_) if m_ < target else (a_, mid)
    return [min(max(y + b_, a), b) for y, (a, b) in zip(y0, boxes)]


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
                # whether the pooled change can come from these studies is decided exactly by the solver
                change(ctx, w + " › pooled_change", ans["pooled_change"])
        if total is None:
            change(ctx, w + " › pooled_change", ans["pooled_change"])

    def solve(self, sc, q):
        qid, about, ans = str(q["id"]), q["about"], q["answer"]
        _, m, (lo, hi) = sc.measure(about)
        sign = -1 if m["better"] == "lower" else 1
        against = ans["against"]
        wo = against.get(WITHOUT)
        if wo is not None:
            sc.named("component", wo)
        side_a = sc.setting(qid, about)
        side_b = dict(side_a) | {k: sc.named(k, v) for k, v in against.items() if k != WITHOUT}
        counts = {d: int(ans["studies"].get(d, 0)) for d in DIRECTIONS}
        p = float(ans["pooled_change"]["value"])
        target = math.log(1 + p / 100)
        study_f = dict(about.get("study") or {})
        runs_opts = (int(study_f["runs"]),) if "runs" in study_f else RUNS
        ymax = min(YMAX, math.log(hi / lo))
        outs = [d for d in DIRECTIONS for _ in range(counts[d])]
        ends = [box_ends(d, sign, ymax) for d in outs]
        smin, smax = se_range(runs_opts)
        low, se_low = extreme(ends, smin, smax, upper=False)
        high, se_high = extreme(ends, smin, smax, upper=True)
        said = ", ".join(f"{n} {d.replace('_', ' ')}" for d, n in counts.items() if n)
        if not low <= target <= high:          # exact: no choice of numbers within the limits can reach it
            raise Impossible(f"a pooled change of {p:+g}% is not possible with these studies ({said}): they pool to "
                             f"between {pct(low):+.1f}% and {pct(high):+.1f}% (limits: one study per paper, a "
                             f"study's change at most {math.exp(ymax):.3g}x, noise 2-10% over {min(runs_opts)}-"
                             f"{max(runs_opts)} runs). Change pooled_change, or the number of studies per outcome")
        def place(ses, rng):
            boxes = [box(e, se) for e, se in zip(ends, ses)]
            return shift_to(boxes, [1 / se ** 2 for se in ses], target, [rng.uniform(x, y) for x, y in boxes])

        for attempt in range(sc_attempts()):
            rng = sc.rng(qid, attempt)
            if attempt < sc_attempts() // 2:    # random studies first: varied numbers
                runs = [rng.choice(runs_opts) for _ in outs]
                cvs = [(rng.uniform(*CV), rng.uniform(*CV)) for _ in outs]
                ses = [math.sqrt((x * x + y * y) / r) for (x, y), r in zip(cvs, runs)]
            else:                               # then studies on the path between the two extremes: always reachable
                ses = path_point(ends, se_low, se_high, target, rng.uniform(0, 0.15))
                runs, cvs = [], []
                for se in ses:
                    r = next(r for r in sorted(runs_opts, reverse=True) if se * math.sqrt(r / 2) <= CV[1] + 1e-12)
                    cv = min(max(se * math.sqrt(r / 2), CV[0]), CV[1])
                    runs.append(r)
                    cvs.append((cv, cv))
            ys = place(ses, rng)
            if ys is None:
                continue
            trial = copy.deepcopy(sc.sol)
            level = math.log(lo) + rng.uniform(0.2, 0.8) * (math.log(hi) - math.log(lo))   # one level per setting
            if self._numbers(sc, q, trial, rng, ys, runs, cvs, level, (lo, hi), m, side_a, side_b, wo) and \
                    self.keep_if_right(sc, q, trial):
                return
        raise Impossible(f"a pooled change of {p:+g}% is possible with these studies ({said}), but no reported numbers "
                         f"rounded to it after {sc_attempts()} tries; give pooled_change with fewer decimals, or "
                         "change the seed")

    def _numbers(self, sc, q, trial, rng, ys, runs, cvs, level, rng_lohi, m, side_a, side_b, wo) -> bool:
        """Reported numbers for each study: the other side near the setting's level, the about side e^y times it."""
        qid, about = str(q["id"]), q["about"]
        lo, hi = rng_lohi
        study_f = dict(about.get("study") or {})
        unit = str(m["unit"])
        for y, r, (cva, cvb) in zip(ys, runs, cvs):
            lo_b, hi_b = max(lo, lo / math.exp(y)), min(hi, hi / math.exp(y))
            if lo_b > hi_b:
                return False
            mb = min(max(math.exp(level + rng.uniform(-0.3, 0.3)), lo_b), hi_b)   # within about +-30% of the level
            ma = mb * math.exp(y)
            d = F.report_decimals(min(ma, mb))
            va, vb = F.rounded(ma, d), F.rounded(mb, d)
            if va <= 0 or vb <= 0:
                return False
            st = trial.add_study(qid, int(study_f.get("year", rng.randint(*sc.ctx.defaults["years"]))), r,
                                 about.get("paper"))
            trial.add_result(study=st.id, about=dict(side_a), measure=str(about[sc.mk]), value=va,
                             spread=max(F.rounded(va * cva, d), 10.0 ** -d), unit=unit, questions=[qid])
            trial.add_result(study=st.id, about=dict(side_b), measure=str(about[sc.mk]), value=vb,
                             spread=max(F.rounded(vb * cvb, d), 10.0 ** -d), unit=unit, without=wo, questions=[qid])
        return True

    def recompute(self, sc, q, sol):
        about, ans = q["about"], q["answer"]
        m = sc.ctx.names(sc.mk)[str(about[sc.mk])]
        against = ans["against"]
        wo = against.get(WITHOUT)
        change_kinds = [k for k in against if k != WITHOUT]
        counts = dict.fromkeys(DIRECTIONS, 0)
        pairs = []
        for a in self.matching(sc, q, sol):
            for b in sol.results:
                if b is a or b.study != a.study or b.measure != a.measure or b.without != wo:
                    continue
                if any(b.about.get(k) != str(against[k]) for k in change_kinds):
                    continue
                if any(b.about.get(k) != v for k, v in a.about.items() if k not in change_kinds):
                    continue
                y, se = F.log_ratio(a, b, sol.studies[a.study].runs)
                counts[F.outcome(y, se, m["better"])] += 1
                key = [a.measure, a.unit, sorted((k, v) for k, v in a.about.items() if k not in change_kinds)]
                pairs.append((y, se, key))
        if not pairs:
            return {"studies": counts, "pooled_change": None, "direction": None}
        total = sum(counts.values())
        direction = next((d for d in DIRECTIONS if counts[d] == total), "mixed")
        return {"studies": counts, "pooled_change": {"value": F.pooled_percent(pairs), "unit": "%"},
                "direction": direction}

    def differences(self, given, got):
        out = []
        want = {d: int(given["studies"].get(d, 0)) for d in DIRECTIONS}
        if got["studies"] != want:
            out.append(f"studies are {got['studies']}, not {want}")
        pc = got.get("pooled_change")
        if pc is None or not same_number(given["pooled_change"]["value"], pc["value"]):
            out.append(f"pooled change is {pc and round(pc['value'], 3)}%, not {given['pooled_change']['value']}%")
        if "direction" in given and got.get("direction") != given["direction"]:
            out.append(f"direction is {got.get('direction')}, not {given['direction']}")
        return out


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
        x = change(ctx, w + " › margin_over_second", ans["margin_over_second"], positive=True)
        m = ctx.measure_of(about)
        if x is not None and m is not None and m.get("better") == "lower" and x >= 100:
            ctx.error(w + " › margin_over_second", f"{m['name']} is better when lower, so the best can be at most "
                      f"100% below the second; {x:g}% would need a value of zero or less", "use a margin below 100%")
        if q.get("evidence_level") is True and papers < 2:
            ctx.error(where + " › evidence_level", "with one paper, that paper states the answer",
                      "set papers_per_question: 2 or more, or evidence_level: false")

    def solve(self, sc, q):
        qid, about, ans = str(q["id"]), q["about"], q["answer"]
        _, m, (lo, hi) = sc.measure(about)
        among = ans["among"]
        lower = m["better"] == "lower"
        margin = float(ans["margin_over_second"]["value"]) / 100
        spread = q.get("evidence_level") is True
        setting = sc.setting(qid, about, skip=(among,))
        item = sc.named(among, ans["item"])
        study_f = dict(about.get("study") or {})
        for attempt in range(sc_attempts()):
            rng = sc.rng(qid, attempt)
            k = rng.randint(4 if spread else 3, 5)
            named = [n for n in sc.ctx.names(among) if n != item]
            rng.shuffle(named)
            rivals = [sc.named(among, n) for n in named[:k - 1]]
            rivals += [sc.new(among, f"{qid}-{i}") for i in range(1, k - len(rivals))]
            # ratios to the best: second by the margin, the others further behind
            factors = [1.0, 1 / (1 - margin) if lower else 1 / (1 + margin)]
            for _ in rivals[1:]:
                step = 1 + rng.uniform(0.04, 0.4)
                factors.append(factors[-1] * (step if lower else 1 / step))
            span_lo, span_hi = min(factors), max(factors)
            v_lo, v_hi = lo / span_lo, hi / span_hi
            if v_lo >= v_hi:
                continue
            best = math.exp(rng.uniform(math.log(v_lo), math.log(v_hi)))
            values = [best * f for f in factors]
            d = F.report_decimals(min(values))
            values = [F.rounded(v, d) for v in values]
            ids = [item] + rivals
            trial = copy.deepcopy(sc.sol)
            groups = ([[0] + list(range(2, len(ids), 2)), [1] + list(range(3, len(ids), 2))] if spread
                      else [list(range(len(ids)))])
            for g in groups:
                st = trial.add_study(qid, int(study_f.get("year", rng.randint(*sc.ctx.defaults["years"]))),
                                     int(study_f.get("runs", rng.choice((3, 5, 10)))), about.get("paper"))
                for i in g:
                    trial.add_result(study=st.id, about=setting | {among: ids[i]}, measure=str(about[sc.mk]),
                                     value=values[i], spread=sd_for(rng, values[i], d), unit=str(m["unit"]),
                                     questions=[qid])
            if self.keep_if_right(sc, q, trial):
                return
        raise Impossible(f"a margin of {ans['margin_over_second']['value']}% does not fit the range of "
                         f"{about[sc.mk]} ({lo:g}–{hi:g} {m['unit']}); lower the margin or widen the measure's range")

    def recompute(self, sc, q, sol):
        ans = q["answer"]
        lower = sc.ctx.names(sc.mk)[str(q["about"][sc.mk])]["better"] == "lower"
        by: dict[str, list[float]] = {}
        for r in self.matching(sc, q, sol):
            if ans["among"] in r.about:
                by.setdefault(r.about[ans["among"]], []).append(r.value)
        if len(by) < 2:
            return {"item": None, "margin_over_second": None, "items": len(by)}
        means = sorted(((sum(v) / len(v), e) for e, v in by.items()), reverse=not lower)
        (b, e1), (s, _) = means[0], means[1]
        margin = (s - b) / s * 100 if lower else (b - s) / s * 100
        return {"item": name_of(sol, e1), "margin_over_second": {"value": margin, "unit": "%"}, "items": len(by)}

    def differences(self, given, got):
        out = []
        if got.get("item") != str(given["item"]):
            out.append(f"the best is {got.get('item')}, not {given['item']}")
        mg = got.get("margin_over_second")
        if mg is None or not same_number(given["margin_over_second"]["value"], mg["value"]):
            out.append(f"margin is {mg and round(mg['value'], 3)}%, not {given['margin_over_second']['value']}%")
        return out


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

    def solve(self, sc, q):
        qid, about, ans = str(q["id"]), q["about"], q["answer"]
        _, m, _ = sc.measure(about)
        setting = sc.setting(qid, about)
        value = float(ans["value"])
        d = F.decimals_of(ans["value"])
        study_f = dict(about.get("study") or {})
        for attempt in range(sc_attempts()):
            rng = sc.rng(qid, attempt)
            trial = copy.deepcopy(sc.sol)
            st = trial.add_study(qid, int(study_f.get("year", rng.randint(*sc.ctx.defaults["years"]))),
                                 int(study_f.get("runs", rng.choice((3, 5, 10)))), about.get("paper"))
            spread = float(ans["spread"]) if "spread" in ans else sd_for(rng, value, d)
            trial.add_result(study=st.id, about=setting, measure=str(about[sc.mk]), value=value, spread=spread,
                             unit=str(m["unit"]), questions=[qid])
            if self.keep_if_right(sc, q, trial):
                return
        n = len(self.matching(sc, q, sc.sol))
        raise Impossible(f"{n} result(s) from other questions already match this about, so one value cannot be "
                         "looked up; make about more specific (e.g. add a study year)")

    def recompute(self, sc, q, sol):
        rs = self.matching(sc, q, sol)
        if len(rs) != 1:
            return {"matches": len(rs)}
        r = rs[0]
        return {"value": r.value, "unit": r.unit, "spread": r.spread}

    def differences(self, given, got):
        if "matches" in got:
            return [f"{got['matches']} results match about, not exactly one"]
        out = []
        if not same_number(given["value"], got["value"]):
            out.append(f"value is {got['value']}, not {given['value']}")
        if str(given["unit"]) != got["unit"]:
            out.append(f"unit is {got['unit']}, not {given['unit']}")
        if "spread" in given and not same_number(given["spread"], got["spread"]):
            out.append(f"spread is {got['spread']}, not {given['spread']}")
        return out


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

    def solve(self, sc, q):
        n = len(self.matching(sc, q, sc.sol))
        if n:
            raise Impossible(f"{n} result(s) made for other questions already answer this; change about, or the "
                             "other questions")

    def recompute(self, sc, q, sol):
        return {"matches": len(self.matching(sc, q, sol))}

    def differences(self, given, got):
        return [f"{got['matches']} result(s) report it"] if got["matches"] else []


def sc_attempts() -> int:
    from paperbuilder.solve import ATTEMPTS
    return ATTEMPTS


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
