"""Variants: change one result value of a finished build and rebuild only what that change touches (docs/variants.md).

    variant(data, settings, base, out, "R1=53.0")   -> variant.json's content; writes a full build folder in `out`

1. Read the base build (world.json, plans.json, drafts, papers, verdicts, reader claims).
2. Change one result fact's value (other fact kinds are refused). Comparison facts built on it are recomputed.
3. Re-solve: every question's answer is recomputed from the changed world (formats.recompute_in_world). The new
   answer becomes the question's gold in the variant's world; old -> new per question is the pair's expected change.
4. Author claims that depend on the changed numbers are recomputed (a paper's own direction or best item, a summary's
   study counts and pooled change, an overclaim's numbers = new truth + its gap). A change that would make an
   overclaim true, or leave a claim with no truthful wording, is refused; plancheck.check must pass on the result.
5. Writer requests of the base and the variant are compared paragraph by paragraph (write.requests, render_prompt):
   only paragraphs whose prompt changed are written again. Numbers are placeholders in the prompt, so a paragraph
   that only holds the changed number keeps its text and gets the new number when the check step fills it.
6. Check step, span verifier and blind reader run on the affected papers only; every other paper is copied.
   Contradictions (code only, no model calls) are checked again for every paper, because a claim in an untouched
   paper can now disagree with the new gold.
7. The changed fact's planted spans must be verified and print the new value; variant.json says so.
"""
from __future__ import annotations

import copy
import json
import math
import shutil
import time
from pathlib import Path
from typing import Any

from paperbuilder import (build, checkstep, config, contradict, files, formats, llm, ops, plancheck, reader,
                          verifyspans, write)
from paperbuilder import facts as F

FORMAT = "paperbuilder.variant/1"


class Refused(ValueError):
    """The change cannot be made; the message says why and what to do instead."""


# ------------------------------------------------------------------ reading
def _load(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def parse_change(change: str) -> tuple[str, str]:
    """'R1=53.0' -> ('R1', '53.0')."""
    fid, sep, val = change.partition("=")
    if not sep or not fid.strip() or not val.strip():
        raise Refused(f"--change {change!r} is not <fact-id>=<new value>. Fix: write it like --change R1=53.0")
    return fid.strip(), val.strip()


def new_value(fact: dict[str, Any], text: str) -> tuple[float, int | None]:
    """The new value as a number, and the decimals it prints with (the fact's own, or more if the user wrote more)."""
    try:
        v = float(text)
    except ValueError:
        raise Refused(f"{fact['id']}: {text!r} is not a number. Fix: give the new value as a plain number, "
                      f"e.g. {fact['id']}={fact['value']}") from None
    if not math.isfinite(v) or v <= 0:
        raise Refused(f"{fact['id']}: a result value must be above 0 (changes are compared as ratios), not {text}. "
                      f"Fix: give a positive number")
    if v == float(fact["value"]):
        raise Refused(f"{fact['id']} already has the value {fact['value']}, so nothing would change. "
                      "Fix: give a different value")
    d = fact.get("decimals")
    dd = F.decimals_of(text)
    d = dd if d is None else max(int(d), dd)
    return (int(v) if d == 0 and v.is_integer() else F.rounded(v, d)), d


# ------------------------------------------------------------------ world
def change_world(world: dict[str, Any], fid: str, text: str) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """(new world, change record, ids of comparison facts recomputed). The base world is not changed."""
    facts = {f["id"]: f for f in world["facts"]}
    f = facts.get(fid)
    if f is None:
        results = [x["id"] for x in world["facts"] if x["kind"] == "result"]
        raise Refused(f"{fid} is not a fact of the base world. Fix: use a result fact id from world.json, "
                      f"e.g. {', '.join(results[:5])}")
    if f["kind"] != "result":
        raise Refused(f"{fid} is a {f['kind']} fact; a variant changes one result value only. Fix: pick a result "
                      f"fact (kind: result in world.json); to change a {f['kind']}, change the input file and build "
                      "again")
    v, d = new_value(f, text)
    w = copy.deepcopy(world)
    nf = next(x for x in w["facts"] if x["id"] == fid)
    old = nf["value"]
    nf["value"] = v
    if d is not None:
        nf["decimals"] = d
    redone = []
    for c in w["facts"]:
        if c["kind"] == "comparison" and fid in c.get("results", []):
            a, b = (next(x for x in w["facts"] if x["id"] == r) for r in c["results"])
            dec = F.decimals_of(c["change"]["value"])
            c["change"] = dict(c["change"]) | {"value": F.rounded((a["value"] / b["value"] - 1) * 100, dec)}
            redone.append(c["id"])
    rec = {"fact": fid, "kind": "result", "measure": f["measure"], "unit": f["unit"], "study": f["study"],
           "paper": world["studies"][f["study"]]["paper"], "old": old, "new": v, "decimals": d}
    return w, rec, redone


def _plain(x: Any) -> Any:
    """JSON-safe copy of a recomputed answer (floats stay exact)."""
    return json.loads(json.dumps(x))


def _merge(given: Any, got: Any, decimals: dict[str, int], path: str = "") -> Any:
    """The given answer with every number the recomputed answer also has replaced by the new one, rounded to the
    decimals the user wrote (a whole number stays whole)."""
    if isinstance(given, dict) and isinstance(got, dict):
        out = dict(given)
        for k, v in got.items():
            if k in given:
                out[k] = _merge(given[k], v, decimals, f"{path}{k}.")
        return out
    if isinstance(got, (int, float)) and not isinstance(got, bool) and path[:-1] in decimals:
        d = decimals[path[:-1]]
        r = F.rounded(float(got), d)
        return int(r) if d == 0 else r
    return got


def resolve(base: dict[str, Any], world: dict[str, Any]) -> list[dict[str, Any]]:
    """Recompute every question in the changed world; the new answer becomes its gold. Returns old -> new rows."""
    rows = []
    for q, bq in zip(world["questions"], base["questions"]):
        op = q["answer"]["op"]
        try:
            before = _plain(formats.recompute_in_world(base, q["id"]))
            after = _plain(formats.recompute_in_world(world, q["id"]))
        except F.NotYet:
            rows.append({"question": q["id"], "op": op, "before": None, "after": None, "changed": False,
                         "note": f"{op} has no solver yet; its answer is not recomputed"})
            continue
        gold_before = bq["answer"]
        gold_after = _merge(gold_before, after, q.get("decimals") or {})
        q["answer"] = gold_after
        if "exact" in q:
            q["exact"] = after
        rows.append({"question": q["id"], "op": op, "before": before, "after": after,
                     "gold_before": gold_before, "gold_after": gold_after, "changed": before != after})
    return rows


# ------------------------------------------------------------------ claims
def _own(world: dict[str, Any], plan: dict[str, Any], q: dict[str, Any], whole: bool = False) -> dict[str, Any]:
    """q recomputed from the results placed in this plan (whole: from all results of the world)."""
    sol = formats.solution_from_world(world)
    if not whole:
        placed = {pl["fact"] for s in plan["sections"] for g in s["paragraphs"] for pl in g["placements"]}
        sol.results = [r for r in sol.results if r.id in placed]
    return ops.registry()[q["answer"]["op"]].recompute(formats.world_sc(world), q, sol)


def fix_claims(world: dict[str, Any], plans: list[dict[str, Any]], data: dict[str, Any]
               ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(new plans, claim changes). Every author claim is recomputed from the changed world (an unaffected claim
    comes out the same); a claim that cannot stay what it was (truthful, or an overclaim) is refused. plancheck.check
    must pass on the result."""
    qs = {q["id"]: q for q in world["questions"]}
    out, log = copy.deepcopy(plans), []
    for plan in out:
        for c in plan["author_claims"]:
            q = qs.get(c["question"])
            if q is None:
                continue
            before = copy.deepcopy(c["statement"])
            st = c["statement"]
            op = st.get("op")
            where = f"{plan['paper']} claim {c['id']} ({c['question']})"
            if op == "compare":
                own = _own(world, plan, q).get("direction")
                if c["overclaims"]:
                    if own == "improves":
                        raise Refused(f"{where} is an overclaim ('improves' when its own studies do not), but after "
                                      "the change its own studies do improve, so it would no longer overclaim and "
                                      f"{c['question']} would have fewer overclaiming papers than the input asks. "
                                      "Fix: change a result of a study that does not hold an overclaim")
                    ans = q["answer"]
                    if "studies" in st:
                        true_s = {d: int(ans["studies"].get(d, 0)) for d in ops.DIRECTIONS}
                        st["studies"] = {"improves": sum(true_s.values()), "no_effect": 0, "worsens": 0}
                        gs = {d: st["studies"][d] - true_s[d] for d in ops.DIRECTIONS}
                        gap = dict(c.get("gap") or {})
                        if any(gs.values()):
                            gap["studies"] = gs
                        else:
                            gap.pop("studies", None)
                        c["gap"] = gap
                    if "pooled_change" in st:
                        gp = float((c.get("gap") or {}).get("pooled_change", 0))
                        dec = F.decimals_of(st["pooled_change"]["value"])
                        v = F.rounded(float(ans["pooled_change"]["value"]) + gp, dec)
                        st["pooled_change"] = dict(st["pooled_change"]) | {"value": int(v) if dec == 0 else v}
                    if not c.get("gap"):
                        c.pop("gap", None)
                else:
                    if own not in ops.DIRECTIONS:
                        raise Refused(f"{where}: after the change the paper's own numbers give no direction, so the "
                                      "claim has no truthful wording. Fix: choose another value")
                    st["direction"] = own
                    ans = q["answer"]
                    if "studies" in st:
                        st["studies"] = {d: int(ans["studies"].get(d, 0)) for d in ops.DIRECTIONS}
                    if "pooled_change" in st:
                        st["pooled_change"] = {"value": ans["pooled_change"]["value"], "unit": "%"}
            elif op == "best":
                ev = q.get("evidence_level") is True
                own = _own(world, plan, q).get("item")
                best = _own(world, plan, q, whole=True).get("item")
                if c["overclaims"]:
                    if st.get("item") == best:
                        raise Refused(f"{where} overclaims that {st.get('item')} is the best known, but after the "
                                      "change it is the best, so the claim would be true and the overclaim lost. "
                                      "Fix: choose a value that keeps the best item, or change another result")
                elif own is not None:
                    st["item"] = own
                    st["over"] = "all" if own == best and not ev else "own"
                elif st.get("over") == "all" and st.get("item") != best:
                    raise Refused(f"{where} says {st.get('item')} is the best known, but after the change "
                                  f"{best} is. Fix: choose a value that keeps the best item")
            if st != before:
                log.append({"paper": plan["paper"], "claim": c["id"], "question": c["question"],
                            "before": before, "after": copy.deepcopy(st)})
    probs = [p for p in plancheck.check(world, out, data) if p.level == "error"]
    if probs:
        raise Refused("the changed world breaks the plans' rules, so this variant is refused:\n"
                      + "\n".join(map(str, probs[:8])))
    return out, log


# ------------------------------------------------------------------ which paragraphs
def compare_requests(base_plan, base_world, plan, world) -> dict[str, Any]:
    """Per paragraph of one paper: rewrite (its writer prompt changed) or refill (only its numbers or tables changed).
    Also the new numbers table and tables, for the variant's draft."""
    b_reqs, b_nums, b_tabs = write.requests(base_plan, base_world)
    n_reqs, n_nums, n_tabs = write.requests(plan, world)
    bp = {r.paragraph: write.render_prompt(r) for r in b_reqs}
    rewrite = [r.paragraph for r in n_reqs if bp.get(r.paragraph) != write.render_prompt(r)]
    ph = {r.paragraph: {p for f in r.facts for p in f.numbers} | {p for c in r.claims for p in c.numbers}
          for r in n_reqs}
    changed_nums = {"{" + k + "}" for k, v in n_nums.items() if b_nums.get(k) != v}
    b_tab = {t["id"]: t for t in b_tabs}
    tab_paras = {t["paragraph"] for t in n_tabs if b_tab.get(t["id"]) != t}
    refill = [r.paragraph for r in n_reqs if r.paragraph not in rewrite
              and (ph[r.paragraph] & changed_nums or r.paragraph in tab_paras)]
    return {"rewrite": rewrite, "refill": refill, "requests": n_reqs, "numbers": n_nums, "tables": n_tabs}


def _touches(plan: dict[str, Any], world: dict[str, Any], fid: str) -> bool:
    """The plan places the changed fact, or a fact built on it (a comparison, a citation of its result)."""
    facts = {f["id"]: f for f in world["facts"]}
    for s in plan["sections"]:
        for g in s["paragraphs"]:
            for pl in g["placements"]:
                f = facts.get(pl["fact"], {})
                if pl["fact"] == fid or fid in f.get("results", []) or f.get("result") == fid:
                    return True
    return False


# ------------------------------------------------------------------ the variant
def variant(data: dict[str, Any], s: config.Settings, base: Path, out: Path, change: str,
            fake: llm.FakeModel | None = None, writer: Any | None = None) -> dict[str, Any]:
    """Build the variant of the build in `base` into `out`. Returns variant.json's content. Raises Refused."""
    t0 = time.monotonic()
    base, out = Path(base), Path(out)
    if not (base / "world.json").is_file() or not (base / "plans.json").is_file():
        raise Refused(f"{base} has no world.json and plans.json. Fix: build the base first "
                      f"(paperbuilder build <input>), then point --base at its folder")
    if out.resolve() == base.resolve():
        raise Refused("--out is the base folder; a variant never overwrites its base. Fix: give another --out")
    b_world, b_plans = _load(base / "world.json"), _load(base / "plans.json")
    if str(data.get("dataset")) != str(b_world.get("dataset")):
        raise Refused(f"the input is dataset {data.get('dataset')!r} but the base build is "
                      f"{b_world.get('dataset')!r}. Fix: give the input file the base was built from")
    fid, text = parse_change(change)
    world, rec, comparisons = change_world(b_world, fid, text)
    answers = resolve(b_world, world)
    changed_q = {a["question"] for a in answers if a["changed"]}
    plans, claim_log = fix_claims(world, b_plans, data)
    errs = formats.validate(world, "world")
    if errs:
        raise Refused(f"the changed world breaks world.schema.json: {errs[:3]}")

    # what each paper needs
    per: dict[str, dict[str, Any]] = {}
    for bp, pl in zip(b_plans, plans):
        cmp = compare_requests(bp, b_world, pl, world)
        cmp["affected"] = bool(cmp["rewrite"] or cmp["refill"] or bp != pl or _touches(pl, world, fid))
        per[pl["paper"]] = cmp

    out.mkdir(parents=True, exist_ok=True)
    files.write_json(out / "world.json", world)
    files.write_json(out / "plans.json", plans)
    if (base / "solution.json").is_file():
        sol = _load(base / "solution.json")
        for r in sol.get("results", []):
            if r.get("id") == fid:
                r["value"] = rec["new"]
                if rec["decimals"] is not None and "decimals" in r:
                    r["decimals"] = rec["decimals"]
        files.write_json(out / "solution.json", sol)

    caller = llm.Caller(s, out, fake=fake)
    fake_writer = s.role("writer").provider == "fake"
    wr = writer or (write.FakeWriter() if fake_writer else build.LLMWriter(caller))
    writes = {"calls": 0}

    def one(plan: dict[str, Any]) -> dict[str, Any]:
        pid = plan["paper"]
        cmp = per[pid]
        if not cmp["affected"]:
            return _load(base / "papers" / f"{pid}.json")
        src = base / "drafts" / f"{pid}.repaired.json"
        bd = _load(src if src.is_file() else base / "drafts" / f"{pid}.json")
        old = {g["id"]: g for g in bd["paragraphs"]}
        paragraphs = []
        for r in cmp["requests"]:
            if r.paragraph in cmp["rewrite"] or r.paragraph not in old:
                writes["calls"] += 1
                paragraphs.append({"id": r.paragraph, "section": r.section, "text": wr.write(r), "attempt": 1})
            else:
                paragraphs.append(dict(old[r.paragraph]))
        d = {"format": "paperbuilder.draft/1", "paper": pid, "plan_sha256": write.plan_sha256(plan),
             "writer": ({"model": wr.model, "prompt": wr.prompt} if cmp["rewrite"] else bd["writer"]),
             "numbers": cmp["numbers"], "paragraphs": paragraphs, "tables": cmp["tables"]}
        e = formats.validate(d, "draft")
        if e:
            raise ValueError(f"variant draft {pid}: {e[:3]}")
        files.write_json(out / "drafts" / f"{pid}.json", d)
        rep = None if fake_writer else build.repairer(caller, plan, world)
        return checkstep.run(d, plan, world, rep)

    papers = llm.pmap(one, plans, workers=max(1, s.role("writer").max_parallel))
    for p in papers:
        pid = p["paper"]
        if per[pid]["affected"]:
            files.write_json(out / "papers" / f"{pid}.json", p)
            if p["status"] == "ok":
                files.write_text(out / "papers" / f"{pid}.md", p["text"])
        else:
            for sub in ("papers", "drafts", "verdicts", "readclaims"):
                for f in (base / sub).glob(f"{pid}.*"):
                    (out / sub).mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, out / sub / f.name)

    # verify and read the affected papers; copy the rest
    ok = [(p, pl) for p, pl in zip(papers, plans) if p["status"] == "ok"]
    todo = [(p, pl) for p, pl in ok if per[p["paper"]]["affected"]]
    new_v = llm.pmap(lambda x: verifyspans.verify(x[0], world, x[1], caller, s.notes), todo,
                     workers=max(1, s.role("verifier").max_parallel))
    new_c = llm.pmap(lambda x: reader.read(x[0], world, caller, s.notes), todo,
                     workers=max(1, s.role("reader").max_parallel))
    vby = {v["paper"]: v for v in new_v}
    cby = {c["paper"]: c for c in new_c}
    for p, _ in ok:
        pid = p["paper"]
        if pid not in vby:
            vby[pid] = _load(base / "verdicts" / f"{pid}.json")
            cby[pid] = _load(base / "readclaims" / f"{pid}.json")
        else:
            files.write_json(out / "verdicts" / f"{pid}.json", vby[pid])
            files.write_json(out / "readclaims" / f"{pid}.json", cby[pid])
    verdicts = [vby[p["paper"]] for p, _ in ok]
    claims = [cby[p["paper"]] for p, _ in ok]
    contra = contradict.check(world, [pl for _, pl in ok], [p for p, _ in ok], claims)
    contra_changed = []
    for k in contra:
        files.write_json(out / "contradictions" / f"{k['paper']}.json", k)
        bk = base / "contradictions" / f"{k['paper']}.json"
        if not bk.is_file() or _load(bk) != _plain(k):
            contra_changed.append(k["paper"])

    # what changed in the papers' text, and whether the new value is verified
    text_changed = []
    for p in papers:
        bpath = base / "papers" / f"{p['paper']}.json"
        bpar = paragraph_texts(_load(bpath)) if bpath.is_file() else {}
        for g, t in paragraph_texts(p).items():
            if bpar.get(g) != t:
                text_changed.append({"paper": p["paper"], "paragraph": g})
    check = verify_change(papers, vby, world, rec)

    v = {
        "format": FORMAT, "dataset": world["dataset"], "base": str(base),
        "change": rec, "comparisons_recomputed": comparisons,
        "questions": answers, "claims_changed": claim_log,
        "papers": {"affected": sorted((pid for pid, c in per.items() if c["affected"]), key=_pkey),
                   "copied": sorted((pid for pid, c in per.items() if not c["affected"]), key=_pkey),
                   "contradictions_changed": sorted(contra_changed, key=_pkey)},
        "paragraphs": {"rewritten": [{"paper": pid, "paragraph": g} for pid, c in per.items() for g in c["rewrite"]],
                       "refilled": [{"paper": pid, "paragraph": g} for pid, c in per.items() for g in c["refill"]],
                       "text_changed": text_changed},
        "writer_calls": writes["calls"], "verification": check,
    }
    e = formats.validate(v, "variant")
    if e:
        raise ValueError(f"variant.json: {e[:3]}")
    files.write_json(out / "variant.json", v)

    vdata = dict(data) | {"dataset": f"{data['dataset']} (variant {fid}={rec['new']})"}
    report = build.make_report(vdata, s, world, plans, papers, verdicts, claims, contra, out, time.monotonic() - t0)
    report["variant"] = {"base": str(base), "change": f"{fid}: {rec['old']} -> {rec['new']} {rec['unit']}",
                         "answers_changed": sorted(changed_q), "verified": check["verified"]}
    files.write_json(out / "report.json", report)
    files.write_text(out / "report.html", build.report_html(report).replace("<table>", note_html(v), 1))
    return v


def paragraph_texts(paper: dict[str, Any]) -> dict[str, str]:
    """{paragraph id: its text in the checked paper} (a failed paper has no text)."""
    text = paper.get("text") or ""
    return {g["id"]: text[g["start"]:g["end"]] for g in paper.get("paragraphs", []) if "start" in g}


def _pkey(pid: str) -> tuple[int, str]:
    return (int(pid[1:]) if pid[1:].isdigit() else 0, pid)


def verify_change(papers: list[dict[str, Any]], verdicts: dict[str, dict[str, Any]], world: dict[str, Any],
                  rec: dict[str, Any]) -> dict[str, Any]:
    """The changed fact's spans that carry numbers: each must be verified and print the new value."""
    printed = write.number_text(rec["new"], decimals=rec["decimals"])
    rows = []
    for p in papers:
        if p["status"] != "ok":
            continue
        by_span = {(x["span"]["id"], x["span"]["paragraph"], x["span"]["part"]): x
                   for x in verdicts.get(p["paper"], {}).get("verdicts", [])}
        for sp in p["spans"]:
            if sp["kind"] != "fact" or sp["id"] != rec["fact"] or sp.get("part") == 1:
                continue
            got = by_span.get((sp["id"], sp["paragraph"], sp.get("part")))
            txt = p["text"][sp["start"]:sp["end"]]
            rows.append({"paper": p["paper"], "paragraph": sp["paragraph"], "part": sp.get("part"),
                         "form": sp.get("form"), "verdict": got["verdict"] if got else "missing",
                         "states_new_value": printed in txt})
    ok = bool(rows) and all(r["verdict"] == "verified" and r["states_new_value"] for r in rows)
    return {"printed": printed, "spans": rows, "verified": ok}


def note_html(v: dict[str, Any]) -> str:
    import html
    c = v["change"]
    qs = "; ".join(f"{a['question']}: {_short(a['before'])} → {_short(a['after'])}" for a in v["questions"]
                   if a["changed"]) or "no answer changes"
    s = (f"Variant of {v['base']}: {c['fact']} ({c['measure']}, paper {c['paper']}) changed from {c['old']} to "
         f"{c['new']} {c['unit']}. Answers: {qs}. {len(v['paragraphs']['rewritten'])} paragraph(s) written again, "
         f"{len(v['paragraphs']['refilled'])} refilled with new numbers, papers {', '.join(v['papers']['affected'])}"
         f" checked again, the rest copied. New value verified: {'yes' if v['verification']['verified'] else 'NO'}.")
    return f'<p class="note">{html.escape(s)}</p><table>'


def _short(a: Any) -> str:
    if not isinstance(a, dict):
        return str(a)
    parts = []
    for k, x in a.items():
        if isinstance(x, dict) and "value" in x:
            x = f"{x['value']:.1f}{x.get('unit', '')}" if isinstance(x["value"], float) else x["value"]
        parts.append(f"{k} {x}")
    return ", ".join(parts)
