"""The whole build: input file -> papers, world, facts, verification and report.html.

    estimate(data, settings)  model calls, tokens, cost and time, before anything is paid for (no model calls)
    build(data, settings, out) every step, writing into `out` (runs/<dataset>/ by default):
      lint -> solve -> world -> distractors -> study setups and titles -> plans          code only
      write (writer, one call per paragraph) -> check -> one repair per failed paragraph
      verify spans (verifier) -> blind reader (reader) -> contradictions (code)
      report.json + report.html

Calls are cached by input (llm.Caller), so a stopped build resumes where it stopped.
"""
from __future__ import annotations

import html
import json
import math
import time
from collections import Counter
from pathlib import Path
from typing import Any

from paperbuilder import (checkstep, config, contradict, distract, files, lint, llm, planmake, reader, solve,
                          studies, verifyspans, worldstep, write)

WRITER_SYSTEM = "You write one paragraph of a computer-science research paper, exactly as the request says."
REPAIR_SHARE = 0.3          # estimate: share of paragraphs that need one repair call
OUT_TOKENS = {"writer": 250, "verifier": 80, "reader": 300}
SECONDS_PER_CALL = 25.0     # measured through the Claude gateway (claude -p): ~23 s per call


def plans_for(data: dict[str, Any]) -> dict[str, Any]:
    """Everything before the first model call: solution, world (with distractors and background) and plans."""
    seed = int(data["seed"])
    sol, outcomes = solve.solve(data)
    bad = [f"{o.question}: {o.message}" for o in outcomes if not o.ok]
    if bad:
        raise solve.Impossible("some answers could not be made true:\n" + "\n".join(bad))
    solution = sol.to_json() | {"questions": [o.__dict__ for o in outcomes]}
    world = distract.add(worldstep.build(solution, data, seed), data, seed)
    world = studies.add(world, data, seed)
    plans = planmake.make(world, data, seed)
    return {"solution": solution, "world": world, "plans": plans}


def _tokens(text: str) -> int:
    return max(1, len(text) // 4)


def estimate(data: dict[str, Any], s: config.Settings) -> dict[str, Any]:
    """Calls, tokens, cost and time of a build, from the real plans and the real prompts (no model calls)."""
    st = plans_for(data)
    world, plans = st["world"], st["plans"]
    writer_in, paragraphs, spans, prose = 0, 0, 0, 0
    for plan in plans:
        reqs, _, _ = write.requests(plan, world)
        for r in reqs:
            writer_in += _tokens(WRITER_SYSTEM + write.render_prompt(r))
            paragraphs += 1
        for sec in plan["sections"]:
            for g in sec["paragraphs"]:
                spans += sum(1 for pl in g["placements"] if pl["form"] == "sentence")
                prose += 1
        spans += sum(len(c["paragraphs"]) for c in plan["author_claims"])
    prompts = Path(write.__file__).parent / "prompts"
    ver_in = _tokens((prompts / "verify_span_v1.md").read_text(encoding="utf-8")) + 250
    read_in = _tokens((prompts / "read_paragraph_v1.md").read_text(encoding="utf-8")) + 250
    repairs = math.ceil(REPAIR_SHARE * paragraphs)
    rows = {
        "writer": {"calls": paragraphs + repairs, "tokens_in": writer_in + repairs * (writer_in // max(1, paragraphs)
                                                                                      + 400)},
        "verifier": {"calls": spans, "tokens_in": spans * ver_in},
        "reader": {"calls": prose, "tokens_in": prose * read_in},
    }
    total = {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "minutes": 0.0}
    unknown = []
    for role, row in rows.items():
        r = s.role(role)
        row["tokens_out"] = row["calls"] * OUT_TOKENS[role]
        row["model"] = r.model
        row["cost_usd"] = (None if r.price is None and r.provider != "fake" else
                           0.0 if r.provider == "fake" else
                           round((row["tokens_in"] * r.price["input"] + row["tokens_out"] * r.price["output"]) / 1e6, 4))
        row["minutes"] = 0.0 if r.provider == "fake" else round(row["calls"] * SECONDS_PER_CALL / r.max_parallel / 60, 1)
        for k in ("calls", "tokens_in", "tokens_out", "minutes"):
            total[k] += row[k]
        if row["cost_usd"] is None:
            unknown.append(role)
        else:
            total["cost_usd"] += row["cost_usd"]
    total["cost_usd"] = None if unknown else round(total["cost_usd"], 4)
    return {"papers": len(plans), "paragraphs": paragraphs, "spans": spans, "roles": rows, "total": total,
            "assumptions": [f"{int(REPAIR_SHARE * 100)}% of paragraphs need one repair call",
                            f"output tokens per call: {OUT_TOKENS}",
                            f"{SECONDS_PER_CALL:.0f} s per call, max_parallel calls at once per role",
                            "tokens = characters / 4; cost from each role's price in config.yaml"],
            "notes": list(s.notes)}


class LLMWriter:
    """The writer role behind write.Writer: one call per paragraph, plain text back."""
    prompt = "paragraph_v1"

    def __init__(self, caller: llm.Caller) -> None:
        self.caller = caller
        self.model = caller.s.role("writer").model

    def write(self, request: write.ParagraphRequest) -> str:
        out = self.caller("writer", f"write:{request.paper}:{request.paragraph}", WRITER_SYSTEM,
                          write.render_prompt(request), None,
                          check=lambda o: None if o["text"].strip() else "the paragraph is empty")
        return out["text"] if out else ""


def repairer(caller: llm.Caller, plan: dict[str, Any], world: dict[str, Any]):
    """checkstep's repair(paragraph_text, problems): the paragraph's own request, the rejected text, and only its
    failed checks (prompt policy: give the failed task, the rejected output, and the specific failed checks)."""
    reqs = {r.paragraph: r for r in write.requests(plan, world)[0]}

    def repair(text: str, problems: list[Any]) -> str:
        pid = problems[0].paragraph
        failed = "\n".join(f"- {p.message}" + (f" Fix: {p.fix}" if p.fix else "") for p in problems)
        user = (write.render_prompt(reqs[pid]) + "\n\nYour paragraph was:\n" + text
                + "\n\nIt failed these checks:\n" + failed
                + "\n\nWrite the paragraph again with the same markers, fixing only these problems. "
                  "Output only the paragraph text.")
        out = caller("writer", f"repair:{plan['paper']}:{pid}", WRITER_SYSTEM, user, None,
                     check=lambda o: None if o["text"].strip() else "the paragraph is empty")
        return out["text"] if out else text
    return repair


def build(data: dict[str, Any], s: config.Settings, out: Path, fake: llm.FakeModel | None = None,
          writer: Any | None = None, only: set[str] | None = None) -> dict[str, Any]:
    """Run every step and write the outputs into `out`. Returns report.json's content. With `only` (paper ids), only
    those papers are written again; the others are read from `out` as an earlier build left them (their plans must
    not have changed), and every paper is verified again (unchanged calls come from the cache)."""
    t0 = time.monotonic()
    out = Path(out)
    probs = [p for p in lint.lint(data) if p.level == "error"]
    if probs:
        raise ValueError("the input does not pass lint:\n" + "\n".join(map(str, probs)))
    st = plans_for(data)
    world, plans = st["world"], st["plans"]
    files.write_json(out / "solution.json", st["solution"])
    files.write_json(out / "world.json", world)
    old_plans = {p["paper"]: p for p in json.loads((out / "plans.json").read_text(encoding="utf-8"))} \
        if only and (out / "plans.json").is_file() else {}
    files.write_json(out / "plans.json", plans)
    caller = llm.Caller(s, out, fake=fake)
    wr = writer or (write.FakeWriter() if s.role("writer").provider == "fake" else LLMWriter(caller))
    par = max(1, s.role("writer").max_parallel)

    def one(plan: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        d = write.draft(plan, world, wr)
        files.write_json(out / "drafts" / f"{plan['paper']}.json", d)          # as written, before any repair
        rep = None if s.role("writer").provider == "fake" else repairer(caller, plan, world)
        fixed: dict[str, str] = {}
        if rep is not None:
            inner = rep

            def rep(text: str, problems: list[Any]) -> str:     # noqa: F811  (keeps every repaired paragraph)
                new = inner(text, problems)
                fixed[problems[0].paragraph] = new
                return new
        paper = checkstep.run(d, plan, world, rep)
        if fixed:                                                             # the draft after repair
            after = json.loads(json.dumps(d))
            for g in after["paragraphs"]:
                if g["id"] in fixed:
                    g["text"], g["attempt"] = fixed[g["id"]], 2
            files.write_json(out / "drafts" / f"{plan['paper']}.repaired.json", after)
        return d, paper
    if only:
        for pl in plans:
            if pl["paper"] not in only and old_plans.get(pl["paper"], pl) != pl:
                raise ValueError(f"{pl['paper']}: its plan changed since the last build; rebuild it too")
    todo = [pl for pl in plans if not only or pl["paper"] in only]
    done = {p["paper"]: p for _, p in llm.pmap(one, todo, workers=par)}
    papers = [done.get(pl["paper"]) or json.loads((out / "papers" / f"{pl['paper']}.json").read_text(encoding="utf-8"))
              for pl in plans]
    for p in done.values():
        files.write_json(out / "papers" / f"{p['paper']}.json", p)
        if p["status"] == "ok":
            files.write_text(out / "papers" / f"{p['paper']}.md", p["text"])
    return verify_all(data, s, out, world, plans, papers, caller, t0)


def verify_all(data, s, out: Path, world, plans, papers, caller, t0: float) -> dict[str, Any]:
    """Steps 7a-7c and the report, for papers already written and checked."""
    ok = [(p, pl) for p, pl in zip(papers, plans) if p["status"] == "ok"]
    vpar = max(1, s.role("verifier").max_parallel)
    verdicts = llm.pmap(lambda x: verifyspans.verify(x[0], world, x[1], caller, s.notes), ok, workers=vpar)
    claims = llm.pmap(lambda x: reader.read(x[0], world, caller, s.notes), ok,
                      workers=max(1, s.role("reader").max_parallel))
    contra = contradict.check(world, [pl for _, pl in ok], [p for p, _ in ok], claims)
    for v, c, k in zip(verdicts, claims, contra):
        files.write_json(out / "verdicts" / f"{v['paper']}.json", v)
        files.write_json(out / "readclaims" / f"{c['paper']}.json", c)
        files.write_json(out / "contradictions" / f"{c['paper']}.json", k)
    report = make_report(data, s, world, plans, papers, verdicts, claims, contra, out, time.monotonic() - t0)
    files.write_json(out / "report.json", report)
    files.write_text(out / "report.html", report_html(report))
    return report


def reverify(data: dict[str, Any], s: config.Settings, out: Path, fake: llm.FakeModel | None = None
             ) -> dict[str, Any]:
    """Verify again from what a build wrote (world, plans, checked papers): no writing, no new papers. Model calls
    whose input did not change come from the cache. The old report is kept as report.before.json."""
    out = Path(out)
    if (out / "report.json").is_file():
        files.write_text(out / "report.before.json", (out / "report.json").read_text(encoding="utf-8"))
    world = json.loads((out / "world.json").read_text(encoding="utf-8"))
    plans = json.loads((out / "plans.json").read_text(encoding="utf-8"))
    papers = [json.loads((out / "papers" / f"{pl['paper']}.json").read_text(encoding="utf-8")) for pl in plans]
    return verify_all(data, s, out, world, plans, papers, llm.Caller(s, out, fake=fake), time.monotonic())


def make_report(data, s, world, plans, papers, verdicts, claims, contra, out: Path, secs: float) -> dict[str, Any]:
    ok_papers = [p for p in papers if p["status"] == "ok"]
    calls = llm.calls(out)
    by_role: dict[str, dict[str, Any]] = {}
    for c in calls:
        r = by_role.setdefault(c["role"], {"calls": 0, "cached": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
                                           "rejected": 0})
        r["calls"] += 1
        r["cached"] += c["cached"]
        r["rejected"] += c["outcome"] != "ok"
        r["tokens_in"] += c["tokens_in"]
        r["tokens_out"] += c["tokens_out"]
        r["cost_usd"] = None if r["cost_usd"] is None or c["cost_usd"] is None else r["cost_usd"] + c["cost_usd"]
    check_reasons = Counter(pr["check"] for p in papers for pr in p.get("problems", []) if pr.get("level") == "error")
    return {
        "dataset": data["dataset"], "seed": data["seed"], "notes": list(s.notes),
        "models": {r: {"provider": s.role(r).provider, "model": s.role(r).model} for r in config.ROLES if r in s.roles},
        "papers": {"planned": len(plans), "ok": len(ok_papers), "failed": len(papers) - len(ok_papers),
                   "repaired_paragraphs": sum(len(p.get("repairs", [])) for p in papers),
                   "failed_checks": dict(check_reasons.most_common(5))},
        "fact_recall": verifyspans.rates(verdicts, plans=[pl for p, pl in zip(papers, plans)], top=5),
        "writer_precision": reader.precision(claims, ok_papers),
        "contradictions": contradict.rates(contra, ok_papers),
        "questions": [{"id": q["id"], "op": q["answer"]["op"], "exact": q.get("exact", {})} for q in world["questions"]],
        "calls": by_role, "seconds": round(secs, 1),
        "cost_usd": (None if any(r["cost_usd"] is None for r in by_role.values())
                     else round(sum(r["cost_usd"] for r in by_role.values()), 4)),
    }


def top_reasons(fact_recall: dict[str, Any], n: int = 5) -> list[tuple[str, str, int]]:
    """The n most common reasons spans were not verified: (failed | unclear, reason, spans)."""
    rows = [(kind, str(reason), int(count)) for kind in ("failed", "unclear")
            for reason, count in (fact_recall.get("top_reasons") or {}).get(kind, [])]
    return sorted(rows, key=lambda x: -x[2])[:n]


def _rate(x: Any) -> str:
    if not isinstance(x, dict):
        return html.escape(str(x))
    k, n = x.get("k", x.get("verified")), x.get("n", x.get("of"))
    ci = x.get("ci95") or x.get("ci95_exact")
    s = f"{k} / {n}" if k is not None and n is not None else ""
    if x.get("rate") is not None:
        s += f" = {x['rate']:.1%}"
    if ci:
        s += f" (95% interval {ci[0]:.1%} to {ci[1]:.1%})"
    return html.escape(s or json.dumps(x)[:200])


def report_html(r: dict[str, Any]) -> str:
    """A plain, self-contained report page."""
    e = html.escape
    rows = []

    def row(name: str, val: str) -> None:
        rows.append(f"<tr><th>{e(name)}</th><td>{val}</td></tr>")
    fr, wp, co = r["fact_recall"], r["writer_precision"], r["contradictions"]
    row("Papers written and checked", f"{r['papers']['ok']} of {r['papers']['planned']} "
        f"({r['papers']['failed']} failed; {r['papers']['repaired_paragraphs']} paragraphs repaired)")
    row("Fact recall (verified fact spans)", _rate(fr["facts"]) + e(f"; failed {fr['facts']['failed']}, "
        f"unclear {fr['facts']['unclear']}, missing {fr['facts']['missing']}"))
    row("Author claims verified", _rate(fr["claims"]))
    row("Writer precision (planted / planted + additions)", _rate(wp["writer_precision"])
        + e(f"; {wp['additions']} additions"))
    row("Reader coverage (planted spans the reader found)", _rate(wp["reader_coverage"]))
    rc = co["reader_claims"]
    row("Papers with a contradiction", _rate(co["papers_with_contradiction"])
        + e(f"; {co['contradictions']} in all, by kind {co['by_kind']}; intended overclaims "
            f"{co['intended']['overclaims']}"))
    jj = rc.get("judgeable_judged", {})
    row("Contradictions per judgeable claim",
        e(f"{rc.get('contradicted', {}).get('k', 0)} of {rc.get('judgeable', 0)} judgeable claims "
          f"(linked to a world entity, with a value or direction); {jj.get('k', 0)} of them judged"))
    row("Reader claims linked to the world", _rate(rc.get("linked", {})) + e(f"; by {rc.get('linked_by', {})}"))
    row("Model calls", e(", ".join(f"{k}: {v['calls']} ({v['cached']} cached, {v['rejected']} rejected)"
                                   for k, v in r["calls"].items())))
    row("Cost", e("unknown (a role has no price)" if r["cost_usd"] is None else f"${r['cost_usd']:.4f}"))
    row("Time", e(f"{r['seconds'] / 60:.1f} min"))
    items = "".join(f"<li>{e(str(reason))}: {n} span{'s' if n != 1 else ''} ({e(kind)})</li>"
                    for kind, reason, n in top_reasons(fr))
    notes = "".join(f'<p class="note">{e(n)}</p>' for n in r["notes"])
    models = ", ".join(f"{k}: {v['model']}" for k, v in r["models"].items())
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Build report</title><style>
body{{font:15px/1.5 system-ui,sans-serif;max-width:860px;margin:2rem auto;padding:0 16px;background:#fff;color:#222}}
table{{border-collapse:collapse;width:100%}}th,td{{text-align:left;padding:.4rem .6rem;border-bottom:1px solid #ddd;
vertical-align:top}}th{{width:16rem;font-weight:600}}.note{{background:#fff3cd;border:1px solid #e0c36a;padding:.5rem .8rem}}
@media (prefers-color-scheme:dark){{body{{background:#161616;color:#ddd}}th,td{{border-color:#333}}
.note{{background:#3a3214;border-color:#7a6a2a}}}}</style></head><body>
<h1>Build report: {e(str(r['dataset']))}</h1>{notes}<p>Seed {e(str(r['seed']))}. Models: {e(models)}.</p>
<table>{''.join(rows)}</table>
<h2>Most common reasons spans failed</h2><ol>{items or '<li>none</li>'}</ol>
</body></html>"""
