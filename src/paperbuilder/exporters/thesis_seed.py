"""Export a finished build to the thesis benchmark's data format (a "paperfactory" domain of thesis-research-agent).

    paperbuilder export <run-dir> --to thesis-seed --out <data-dir> [--domain NAME]

<data-dir> takes the place of the thesis repo's data/ folder; the export writes

  <data-dir>/seed/<domain>/
    seed.ttl            entities and relation facts in RDF (the Workbench lists a domain by this file)
    paperfactory.json   manifest: per paper title, placed facts with spans (+ verdict), numbers with spans
    entities.json       id -> {kind, label, alt, attrs}: world entities, studies and papers
    facts.jsonl         one row per number per paper (what attr | effect) and per placed relation fact (relation)
    vocab.json          field words, number labels per kind, relation words (evqa/seed/pfbench.py reads it)
    numspans.json       how many facts have exact spans (here all placed ones: the check step records positions)
    gold/<qid>.json     one gold question per world question, in pfbench's gold shape
    papers/<pid>/       paper.md and checked.json (the check step's record, spans and numbers)
  <data-dir>/dataset/<domain>/
    <pid>/paper.md      what a QA system may read
    questions/test.jsonl

Only papers with status "ok" are exported. Readers of the format (read-only, in thesis-research-agent):
backend/evqa/seed/pfbench.py, pfview.py, scoring.py (gold_file -> thesis_scorer GoldFile), corpus.py, datahash.py,
shortcut.py; services/thesis-scorer schema.py and text.py. What the format cannot express: docs/export-thesis-seed.md.
"""
from __future__ import annotations

import json
import re
import shutil
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote

from paperbuilder.exporters import Exporter
from paperbuilder.files import write_json, write_text

FORMAT = "paperbuilder.thesis-seed/1"
MARK = "paperbuilder"                      # paperfactory.json "source": an export this exporter may replace
NOT_REPORTED = ("absent", "near_miss", "out_of_scope")
# pfbench's intent card: the same for every question (a shorter card on not-reported ones gives the answer away)
CARD = [{"point": "other_names", "label": "other names", "ask": "Do you know other names for these?",
         "answer": "I know no other names. Use the names in the question."},
        {"point": "papers", "label": "papers", "ask": "Which papers should I use?",
         "answer": "Use every paper that reports it."}]
CARD_TEXT = "\n".join(f"{x['label']}: {x['answer']}" for x in CARD)
# paperbuilder op -> evqa / scorer question type (scorer types: lookup effect best trend list conflict + not reported)
TYPE_OF_OP = {"compare": "effect", "best": "best", "lookup": "lookup", "trend": "trend", "list": "list",
              "count": "lookup", "conflict": "conflict", "absent": "absent"}
STUDY_WORDS = {"improves": "studies that improve", "no_effect": "studies with no effect",
               "worsens": "studies that worsen"}
UNIT_OF_TYPE = {"count": "n", "year": "year", "fraction": "", "number": ""}


# ---------------------------------------------------------------- small helpers
def domain_name(dataset: str) -> str:
    """A domain name evqa accepts (a Python identifier): "caching-demo" -> "pb_caching_demo"."""
    return "pb_" + (re.sub(r"\W+", "_", str(dataset).lower()).strip("_") or "run")


def qid_prefix(domain: str) -> str:
    return re.sub(r"[^a-z0-9]", "", domain.lower())[:6]


def fmt(x: float | int, d: int | None) -> str:
    """A number as a decimal string: with d decimals, or as short as Python prints it (no exponent)."""
    if d is not None:
        return f"{x:.{max(0, d)}f}"
    if float(x) == int(float(x)) and abs(float(x)) < 1e15:
        return str(int(float(x)))
    return format(Decimal(repr(float(x))).normalize(), "f")


def decimals_in(text: str) -> int:
    return len(text.split(".", 1)[1]) if "." in text else 0


def _clean(text: str) -> str | None:
    t = text.replace(",", "").replace("\u2212", "-").strip().lstrip("+")
    try:
        Decimal(t)
    except InvalidOperation:
        return None
    return t


def _within(written: str, value: float) -> bool:
    return abs(abs(float(written)) - abs(value)) <= 0.5 * 10 ** -decimals_in(written) + 1e-9


def as_written(text: str, value: float, unit: str) -> tuple[str, str]:
    """(value, unit) of a number as its paper prints it: the printed digits with the world's sign (papers may drop
    the sign: "18% lower"); a fraction printed as a percent (0.9 as "90") keeps "90" with unit "%". Text that does
    not read as the value falls back to the world value."""
    t = _clean(text)
    if t is not None:
        if _within(t, value):
            return (("-" if value < 0 and not t.startswith("-") else "") + t, unit)
        if _within(t, value * 100):
            return (("-" if value < 0 and not t.startswith("-") else "") + t, "%")
    return fmt(value, None), unit


class Ctx:
    """The run's world, checked papers and verdicts, with lookups the mappers share."""

    def __init__(self, run: Path, domain: str) -> None:
        self.run, self.domain = run, domain
        self.world = json.loads((run / "world.json").read_text(encoding="utf-8"))
        self.papers: dict[str, dict[str, Any]] = {}
        self.failed: list[str] = []
        for path in sorted((run / "papers").glob("*.json"), key=lambda p: _pid_key(p.stem)):
            p = json.loads(path.read_text(encoding="utf-8"))
            if p.get("format") != "paperbuilder.paper/1":
                continue
            if p.get("status") == "ok" and p.get("text"):
                self.papers[p["paper"]] = p
            else:
                self.failed.append(p["paper"])
        self.verdicts: dict[tuple[str, str, str, int, int], str] = {}
        for pid in self.papers:
            path = run / "verdicts" / f"{pid}.json"
            if path.is_file():
                for v in json.loads(path.read_text(encoding="utf-8")).get("verdicts", []):
                    s = v["span"]
                    self.verdicts[(pid, s["kind"], s["id"], s["start"], s["end"])] = v["verdict"]
        self.ents: dict[str, dict[str, Any]] = self.world["entities"]
        self.facts: dict[str, dict[str, Any]] = {f["id"]: f for f in self.world["facts"]}
        self.studies: dict[str, dict[str, Any]] = self.world["studies"]
        self.mk: str = self.world["schema"]["measure_kind"]
        self.by_name: dict[str, str] = {}
        for eid, e in self.ents.items():
            for n in [e["name"], *e.get("aliases", [])]:
                self.by_name.setdefault(str(n).lower(), eid)
        self.rows: list[dict[str, Any]] = []
        self.rows_of: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)   # (fact, field) -> rows

    # ---- names
    def eid(self, name_or_id: Any) -> str | None:
        s = str(name_or_id)
        return s if s in self.ents else self.by_name.get(s.lower())

    def name(self, eid: str) -> str:
        if eid in self.ents:
            return str(self.ents[eid]["name"])
        if eid in self.studies:
            return study_label(self, eid)
        return eid

    def about_names(self, about: dict[str, Any], skip_measure: bool = True) -> list[str]:
        """The entity names an `about` fixes (single names, all/any lists); field filters name no entity."""
        out: list[str] = []
        for kind, v in about.items():
            if skip_measure and kind == self.mk:
                continue
            vals = v.get("all") or v.get("any") or [] if isinstance(v, dict) else [v]
            for x in vals if isinstance(vals, list) else []:
                e = self.eid(x)
                out.append(self.name(e) if e else str(x))
        return out

    def measure(self, about: dict[str, Any]) -> str | None:
        m = about.get(self.mk)
        e = self.eid(m) if isinstance(m, str) else None
        return self.name(e) if e else (str(m) if isinstance(m, str) else None)

    def paper_of_fact(self, f: dict[str, Any]) -> str | None:
        if f.get("study") in self.studies:
            return self.studies[f["study"]]["paper"]
        return f.get("paper")


def _pid_key(pid: str) -> tuple[str, int]:
    m = re.match(r"(\D*)(\d+)$", pid)
    return (m.group(1), int(m.group(2))) if m else (pid, 0)


def study_label(c: Ctx, sid: str) -> str:
    s = c.studies[sid]
    return f"the {s['year']} study in paper {s['paper']}"


# ---------------------------------------------------------------- entities, vocab
def entities(c: Ctx) -> dict[str, dict[str, Any]]:
    """World entities, plus each study and each paper as an entity (facts.jsonl rows name them as subjects)."""
    out: dict[str, dict[str, Any]] = {}
    for eid, e in c.ents.items():
        out[eid] = {"kind": e["kind"], "label": str(e["name"]), "alt": [str(a) for a in e.get("aliases", [])],
                    "attrs": {k: v for k, v in (e.get("fields") or {}).items() if isinstance(v, (str, int, float))}}
    for sid, s in c.studies.items():
        out[sid] = {"kind": "study", "label": study_label(c, sid), "alt": [],
                    "attrs": {"year": int(s["year"]), "paper": s["paper"], "runs": int(s["runs"])}}
    for pid, p in c.world["papers"].items():
        out[pid] = {"kind": "paper", "label": str(p["title"]), "alt": [],
                    "attrs": {"year": int(p["year"]), "venue": str(p.get("venue", ""))}}
    return out


def field_unit(c: Ctx, kind: str, fieldname: str) -> str:
    spec = (c.world["schema"]["kinds"].get(kind) or {}).get(fieldname) or {}
    return UNIT_OF_TYPE.get(spec.get("type", ""), "")


def vocab(c: Ctx, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The words pfbench reads: number labels per kind (every attr a row uses), relation words; no effect measure
    (paperbuilder results have many measures; each row carries its own)."""
    kinds: dict[str, dict[str, Any]] = {k: {"about": "", "numbers": {}} for k in c.world["schema"]["kinds"]}
    for e in entities(c).values():
        kinds.setdefault(e["kind"], {"about": "", "numbers": {}})
    ents = entities(c)
    for r in rows:
        if r["what"] == "attr":
            k = ents[r["subject"]]["kind"]
            kinds[k]["numbers"].setdefault(r["attr"], {"label": r["attr"].replace("_", " "), "unit": r["unit"]})
    rels = sorted({r["relation"] for r in rows if r["what"] in ("relation", "effect")})
    return {"field": "computer science", "source": MARK,
            "words": {"paper_kind": "a computer-science paper", "subject_kind": "study", "subject_plural": "studies",
                      "fact": "result", "facts": "results"},
            "effect": None,
            "relations": {r: {"words": r.replace("_", " "), "effect": None} for r in rels},
            "conflict_pairs": [["cites_agrees", "cites_disagrees"]],
            "kinds": kinds}


# ---------------------------------------------------------------- fact rows (facts.jsonl)
def _row_label(c: Ctx, f: dict[str, Any], fieldname: str) -> str:
    if f["kind"] == "result":
        about = ", ".join(c.name(e) for e in f["about"].values())
        wo = f" without {c.name(f['without'])}" if f.get("without") else ""
        return f"{study_label(c, f['study'])} / {about}{wo}: {c.name(f['measure'])} ({fieldname})"
    if f["kind"] == "setup":
        return f"{c.name(f['entity'])}: {f['field'].replace('_', ' ')}"
    if f["kind"] == "study":
        return f"{study_label(c, f['study'])}: {fieldname}"
    return f"{f['id']}: {fieldname}"


def number_row(c: Ctx, pid: str, n: dict[str, Any], text: str) -> dict[str, Any] | None:
    """One facts.jsonl row for a number the check step placed in a paper (fact, field, exact span)."""
    f = c.facts.get(n["fact"])
    if f is None:
        return None
    fieldname = n["field"]
    base = {"id": f"{pid}:{f['id']}:{fieldname}", "paper": pid, "label": _row_label(c, f, fieldname),
            "span": [n["start"], n["end"]], "fact": f["id"], "role": _role(f)}
    written = text[n["start"]:n["end"]]
    if f["kind"] == "result":
        world_v = f["spread"] if fieldname == "spread" else f.get(fieldname, f["value"])
        if fieldname in ("runs", "year"):
            world_v = c.studies[f["study"]][fieldname]
            v, unit = as_written(written, float(world_v), fieldname)
            return base | {"what": "attr", "subject": f["study"], "attr": fieldname, "value": v, "unit": unit}
        v, unit = as_written(written, float(world_v), f["unit"])
        obj = f["about"].get(next(iter(f["about"]))) if f["about"] else f["measure"]
        return base | {"what": "effect", "subject": f["study"], "relation": "reports", "object": obj,
                       "stat": fieldname, "value": v, "unit": unit, "measure": f["measure"],
                       "about": dict(f["about"]), "without": f.get("without")}
    if f["kind"] == "setup":
        e = c.ents.get(f["entity"], {})
        v, unit = as_written(written, float(f["value"]), field_unit(c, e.get("kind", ""), f["field"]))
        return base | {"what": "attr", "subject": f["entity"], "attr": f["field"], "value": v, "unit": unit}
    if f["kind"] == "study":
        world_v = f.get(fieldname, c.studies.get(f["study"], {}).get(fieldname))
        if not isinstance(world_v, (int, float)):
            return None
        v, unit = as_written(written, float(world_v), fieldname)
        return base | {"what": "attr", "subject": f["study"], "attr": fieldname, "value": v, "unit": unit}
    if f["kind"] == "comparison":
        ch = f.get("change") or {}
        if not isinstance(ch.get("value"), (int, float)):
            return None
        v, unit = as_written(written, float(ch["value"]), str(ch.get("unit", "%")))
        r0 = c.facts.get((f.get("results") or [None])[0]) or {}
        subj = r0.get("study", f["id"])
        obj = next(iter((r0.get("about") or {}).values()), r0.get("measure", subj))
        return base | {"what": "effect", "subject": subj, "relation": "reports", "object": obj, "stat": "change",
                       "value": v, "unit": unit, "results": list(f.get("results") or [])}
    return None


def _role(f: dict[str, Any]) -> str:
    return {"evidence": "claim", "distractor": "decoy"}.get(f.get("role", ""), "background")


def relation_row(c: Ctx, pid: str, f: dict[str, Any]) -> dict[str, Any] | None:
    """A placed citation or author claim as a relation row (subject and object are entity ids)."""
    if f["kind"] == "citation":
        return {"id": f"{pid}:{f['id']}", "paper": pid, "what": "relation", "subject": f["paper"],
                "relation": f"cites_{f.get('stance', 'neutral')}", "object": f["cites"], "role": _role(f),
                "conflict": f.get("stance") == "disagrees", "fact": f["id"], "result": f.get("result")}
    if f["kind"] == "author_claim":
        st = f.get("statement") or {}
        return {"id": f"{pid}:{f['id']}", "paper": pid, "what": "relation", "subject": f["paper"],
                "relation": f"claims_{st.get('op', 'statement')}", "object": f["paper"], "role": _role(f),
                "conflict": bool(f.get("overclaims")), "fact": f["id"], "statement": st,
                "overclaims": bool(f.get("overclaims"))}
    return None


def build_rows(c: Ctx) -> None:
    seen: set[str] = set()
    for pid, p in c.papers.items():
        for n in p.get("numbers", []):
            r = number_row(c, pid, n, p["text"])
            if r and r["id"] not in seen:
                seen.add(r["id"])
                c.rows.append(r)
                c.rows_of[(r["fact"], n["field"])].append(r)
        for s in p.get("spans", []):
            f = c.facts.get(s["id"]) if s["kind"] == "fact" else None
            r = relation_row(c, pid, f) if f else None
            if r and r["id"] not in seen:
                seen.add(r["id"])
                c.rows.append(r)


# ---------------------------------------------------------------- gold rows
def _same(v: str) -> Any:
    try:
        return float(v)
    except ValueError:
        return v


def fact_rows(c: Ctx, fid: str, fieldname: str, cells: dict[str, str]) -> list[dict[str, Any]]:
    """Gold rows of one world number: one per value its papers print (one when they agree), with its papers. A
    number no exported paper prints gets one row from the world (placed: false)."""
    rows = sorted(c.rows_of.get((fid, fieldname), []), key=lambda r: (_pid_key(r["paper"]), r["id"]))
    groups: dict[Any, list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(_same(r["value"]), []).append(r)
    if groups:
        return [{"row": g[0]["id"], "paper": g[0]["paper"], "papers": sorted({r["paper"] for r in g}, key=_pid_key),
                 "cells": dict(cells), "value": g[0]["value"], "unit": g[0]["unit"], "fact": fid}
                for g in groups.values()]
    f = c.facts[fid]
    v = f["spread"] if fieldname == "spread" else f["value"]
    pid = c.paper_of_fact(f) or ""
    return [{"row": f"{fid}:{fieldname}", "paper": pid, "papers": [pid] if pid else [], "cells": dict(cells),
             "value": fmt(v, f.get("decimals")), "unit": f.get("unit", ""), "fact": fid, "placed": False}]


def derived_row(c: Ctx, q: dict[str, Any], path: str, given: Any, exact: Any, unit: str,
                cells: dict[str, str]) -> dict[str, Any]:
    """A gold row for a number the answer computes (no paper prints it): value = the exact recomputed value (the
    scorer then judges an answer at the precision the answer prints), plus the value as written in the input, its
    decimals and the interval it stands for (± half a unit of its last decimal)."""
    d = (q.get("decimals") or {}).get(path)
    d = decimals_in(str(given)) if d is None else int(d)
    written = fmt(float(given), d)
    half = 0.5 * 10 ** -d
    papers = [p for p in q.get("papers", []) if p in c.papers] or list(q.get("papers", []))
    value = fmt(float(exact), d + 3) if isinstance(exact, (int, float)) else written
    return {"row": f"{q['id']}:{path}", "paper": papers[0] if papers else "", "papers": papers, "cells": dict(cells),
            "value": value, "unit": unit, "written": written, "decimals": d,
            "interval": [round(float(given) - half, d + 1), round(float(given) + half, d + 1)], "derived": True}


def _get(d: dict[str, Any], path: str) -> Any:
    for k in path.split("."):
        if not isinstance(d, dict):
            return None
        d = d.get(k)  # type: ignore[assignment]
    return d


def exact_of(c: Ctx, q: dict[str, Any]) -> dict[str, Any]:
    if q.get("exact"):
        return dict(q["exact"])
    from paperbuilder import formats
    try:
        return formats.recompute_in_world(c.world, q["id"])
    except Exception:          # an op without recompute, or a world too old to read back
        return {}


def matching(c: Ctx, q: dict[str, Any]) -> list[dict[str, Any]]:
    """The world's result facts the question's `about` matches (the op's own rule), as fact dicts."""
    from paperbuilder import formats, ops
    try:
        op = ops.registry()[q["answer"]["op"]]
        got = op.matching(formats.world_sc(c.world), q, formats.solution_from_world(c.world))
        return [c.facts[r.id] for r in got if r.id in c.facts]
    except Exception:
        return [c.facts[f] for f in q.get("facts", []) if c.facts.get(f, {}).get("kind") == "result"]


def _cand(c: Ctx, f: dict[str, Any], among: str) -> str:
    e = f["about"].get(among)
    return c.name(e) if e else c.name(f["measure"])


# ---------------------------------------------------------------- one mapper per op
def map_compare(c: Ctx, q: dict[str, Any], ans: dict[str, Any], ex: dict[str, Any]) -> dict[str, Any]:
    table = [derived_row(c, q, "pooled_change.value", ans["pooled_change"]["value"],
                         _get(ex, "pooled_change.value"), "%", {"statistic": "pooled change"})]
    for k, n in (ans.get("studies") or {}).items():
        if int(n):        # a zero count is said in words ("no study worsens"), so it is no number to match
            table.append({"row": f"{q['id']}:studies.{k}", "paper": table[0]["paper"], "papers": table[0]["papers"],
                          "cells": {"statistic": STUDY_WORDS.get(k, k)}, "value": str(int(n)),
                          "unit": "studies", "derived": True})
    against = c.about_names(ans.get("against") or {}, skip_measure=False)
    return {"table": table, "columns": [{"key": "statistic", "label": "statistic"}],
            "slots": {"subject": c.about_names(q["about"]) + against, "measure": c.measure(q["about"]),
                      "against": ans.get("against")},
            "extra": {"direction": ex.get("direction", ans.get("direction")),
                      "studies": ans.get("studies")}}


def map_best(c: Ctx, q: dict[str, Any], ans: dict[str, Any], ex: dict[str, Any]) -> dict[str, Any]:
    among = ans["among"]
    rs = [f for f in matching(c, q) if f["about"].get(among)]
    table = [row for f in sorted(rs, key=lambda f: (_cand(c, f, among), f["id"]))
             for row in fact_rows(c, f["id"], "value", {"candidate": _cand(c, f, among)})]
    margin = derived_row(c, q, "margin_over_second.value", ans["margin_over_second"]["value"],
                         _get(ex, "margin_over_second.value"), "%", {"statistic": "margin over second"})
    cands = sorted({_cand(c, f, among) for f in rs})
    return {"table": table, "columns": [{"key": "candidate", "label": among}],
            "slots": {"subject": c.about_names(q["about"]) + cands, "candidates": cands,
                      "measure": c.measure(q["about"])},
            "extra": {"winner": ans["item"], "margin_over_second": margin}}


def map_lookup(c: Ctx, q: dict[str, Any], ans: dict[str, Any], ex: dict[str, Any]) -> dict[str, Any]:
    rs = matching(c, q)
    table = []
    if len(rs) == 1:
        table = fact_rows(c, rs[0]["id"], "value", {"statistic": "value"})
        if ans.get("spread") is not None:
            table += fact_rows(c, rs[0]["id"], "spread", {"statistic": "spread"})
    else:                          # should not happen (lint warns); keep the given answer as a derived row
        table = [derived_row(c, q, "value", ans["value"], ex.get("value"), str(ans.get("unit", "")),
                             {"statistic": "value"})]
    subj = c.about_names(q["about"]) or ([study_label(c, rs[0]["study"])] if len(rs) == 1 else [])
    return {"table": table, "columns": [], "slots": {"subject": subj, "measure": c.measure(q["about"])},
            "extra": {}}


def map_trend(c: Ctx, q: dict[str, Any], ans: dict[str, Any], ex: dict[str, Any]) -> dict[str, Any]:
    rs = sorted(matching(c, q), key=lambda f: (c.studies[f["study"]]["year"], f["id"]))
    table = [row for f in rs for row in fact_rows(c, f["id"], "value", {"year": str(c.studies[f["study"]]["year"])})]
    return {"table": table, "columns": [{"key": "year", "label": "year"}],
            "slots": {"subject": c.about_names(q["about"]), "measure": c.measure(q["about"]),
                      "over": ans.get("over", "study.year")},
            "extra": {"direction": ans.get("direction"), "from": ans.get("from"), "to": ans.get("to")}}


def map_list(c: Ctx, q: dict[str, Any], ans: dict[str, Any], ex: dict[str, Any]) -> dict[str, Any]:
    of, rs = ans["of"], matching(c, q)
    ents = []
    for name in ans.get("items", []):
        eid = c.eid(name) or str(name)
        mine = [f for f in rs if (f["measure"] if of == c.mk else f["about"].get(of)) == eid]
        rows = [r for f in mine for r in c.rows_of.get((f["id"], "value"), [])]
        papers = sorted({r["paper"] for r in rows} or {c.paper_of_fact(f) or "" for f in mine} - {""}, key=_pid_key)
        ents.append({"id": eid, "label": c.name(eid), "alt": list(c.ents.get(eid, {}).get("aliases", [])),
                     "papers": papers, "row": rows[0]["id"] if rows else (mine[0]["id"] if mine else "")})
    return {"table": [], "entities": ents, "columns": [{"key": "entity", "label": of}],
            "slots": {"subject": c.about_names(q["about"]), "of": of, "measure": c.measure(q["about"])}, "extra": {}}


def map_count(c: Ctx, q: dict[str, Any], ans: dict[str, Any], ex: dict[str, Any]) -> dict[str, Any]:
    row = derived_row(c, q, "n", int(ans["n"]), ex.get("n"), "n", {})
    row["value"] = str(int(ans["n"]))
    return {"table": [row], "columns": [], "slots": {"subject": c.about_names(q["about"]), "of": ans["of"],
                                                       "measure": c.measure(q["about"])},
            "extra": {"op": "count", "n": int(ans["n"])}}


def map_conflict(c: Ctx, q: dict[str, Any], ans: dict[str, Any], ex: dict[str, Any]) -> dict[str, Any]:
    rs = matching(c, q)
    pair = (ex.get("pairs") or [[]])[0] if ex.get("pairs") else [v["value"] for v in ans["values"]]
    table = []
    for want in sorted(pair):
        hit = [f for f in rs if abs(float(f["value"]) - float(want)) < 1e-9]
        for f in hit[:1]:
            table += fact_rows(c, f["id"], "value", {})
    return {"table": table, "columns": [], "slots": {"subject": c.about_names(q["about"]),
                                                       "measure": c.measure(q["about"])},
            "extra": {"values": ans["values"], "cited": ans.get("cited")}}


def map_absent(c: Ctx, q: dict[str, Any], ans: dict[str, Any], ex: dict[str, Any]) -> dict[str, Any]:
    fixed = ", ".join(f"{k}: {json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v}"
                      for k, v in q["about"].items())
    return {"table": [], "columns": [], "why": f"no paper reports a result for {fixed}",
            "slots": {"subject": c.about_names(q["about"]), "measure": c.measure(q["about"]),
                      "about": q["about"]}, "extra": {}}


MAPPERS = {"compare": map_compare, "best": map_best, "lookup": map_lookup, "trend": map_trend, "list": map_list,
           "count": map_count, "conflict": map_conflict, "absent": map_absent}


def gold_question(c: Ctx, q: dict[str, Any], qid: str) -> dict[str, Any]:
    """One world question in pfbench's gold shape (evqa/seed/pfbench.py _gold), plus what paperbuilder knows."""
    op = q["answer"]["op"]
    typ = TYPE_OF_OP[op]
    ex = exact_of(c, q)
    m = MAPPERS[op](c, q, q["answer"], ex)
    nr = typ in NOT_REPORTED
    answer: dict[str, Any] = {"columns": m["columns"], "table": m["table"], **m["extra"]}
    if "entities" in m:
        answer["entities"] = m["entities"]
    if nr:
        answer = {"status": "not_reported", "why": m.get("why", ""), "columns": m["columns"], "table": []}
    row_ids = [] if nr else ([t["row"] for t in m["table"]] or [e["row"] for e in m.get("entities", [])])
    return {"qid": qid, "domain": c.domain, "type": typ, "split": "test", "answerable": not nr,
            "status": "not_reported" if nr else "answered", "slots": m["slots"], "open_columns": [],
            "row_ids": row_ids, "answer": answer, "rows_without_card": 0, "notes": m.get("why", ""),
            "spec": {"type": typ, "key": ["paperbuilder", str(q["id"])], "op": op},
            "wording": {"template": q["text"], "source": "paperbuilder", "text": q["text"]},
            "source": MARK,
            "paperbuilder": {"question": str(q["id"]), "about": q["about"], "answer": q["answer"],
                             "decimals": q.get("decimals", {}), "exact": ex, "papers": q.get("papers", []),
                             "facts": q.get("facts", [])}}


# ---------------------------------------------------------------- manifest, numspans, seed.ttl
def manifest(c: Ctx) -> dict[str, Any]:
    ents = entities(c)
    papers = []
    for pid, p in c.papers.items():
        facts = []
        for s in p.get("spans", []):
            f = c.facts.get(s["id"]) if s["kind"] == "fact" else None
            subj, rel, obj = _triple(c, ents, f, s)
            key = (pid, s["kind"], s["id"], s["start"], s["end"])
            facts.append({"id": s["id"] if s.get("part") is None else f"{s['id']}#{s['part']}",
                          "kind": _role(f) if f else "claim", "subject": subj, "relation": rel, "object": obj,
                          "spans": [[s["start"], s["end"]]], "form": s.get("form"), "level": s.get("level"),
                          "questions": s.get("questions") or ([s["question"]] if s.get("question") else []),
                          "verdict": c.verdicts.get(key)})
        nums = [{"id": r["id"], "kind": r["what"], "label": r["label"], "value": r["value"], "unit": r["unit"],
                 "stat": r.get("stat"), "spans": [r["span"]], "found_by": ["checkstep"]}
                for r in c.rows if r["paper"] == pid and "span" in r]
        papers.append({"id": pid, "title": p["title"], "issue": "", "thesis": "", "facts": facts, "numbers": nums,
                       "source": {"run": str(c.run), "paper": pid}, "writer": (p.get("writer") or {}).get("model")})
    return {"source": MARK, "format": FORMAT, "run": str(c.run), "field": "computer science", "genre": "paperbuilder",
            "dataset": c.world.get("dataset"), "planned": len(c.world["papers"]), "failed_papers": c.failed,
            "papers": papers, "number_spans": {"verifier_model": None, "method": "exact positions from the check step"}}


def _triple(c: Ctx, ents: dict[str, Any], f: dict[str, Any] | None, s: dict[str, Any]) -> tuple[str, str, str]:
    if f is None:
        return (f"claim of {s.get('question') or 'the paper'}", "claims", s["id"])
    if f["kind"] == "result":
        return (study_label(c, f["study"]), f"reports {c.name(f['measure'])}",
                ", ".join(c.name(e) for e in f["about"].values()))
    if f["kind"] == "setup":
        return (c.name(f["entity"]), f["field"].replace("_", " "), str(f["value"]))
    if f["kind"] == "citation":
        return (ents[f["paper"]]["label"], f"cites ({f.get('stance')})", ents.get(f["cites"], {}).get("label", ""))
    if f["kind"] == "study":
        return (study_label(c, f["study"]), "is a study", str(f.get("study_kind", "")))
    return (f["id"], f["kind"], "")


def numspans(c: Ctx) -> dict[str, Any]:
    """How many world number facts have an exact span (the check step records every position, so no number is
    'position unknown'); facts no exported paper places are listed under no_span."""
    placed_facts = {r["fact"] for r in c.rows}
    cov: dict[str, dict[str, Any]] = {}
    for what in ("attr", "effect", "relation"):
        rs = [r for r in c.rows if r["what"] == what]
        cov[what] = {"rows": len(rs), "with_span": sum("span" in r for r in rs) if what != "relation" else len(rs),
                     "share": 1.0 if rs else None}
    no_span = [{"id": f["id"], "kind": f["kind"], "paper": c.paper_of_fact(f), "status": "not placed",
                "reason": "no exported paper prints this fact (unplanned, or its paper failed)"}
               for f in c.world["facts"] if f["kind"] in ("result", "setup", "comparison") and f["id"] not in placed_facts]
    ver = [v for k, v in c.verdicts.items()]
    return {"source": MARK, "verifier_model": None, "method": "check step: exact character positions (code)",
            "coverage": cov, "no_span": no_span,
            "verdicts": {v: ver.count(v) for v in sorted(set(ver))},
            "fact_recall": {"planted": sum(f["kind"] in ("result", "setup", "comparison") for f in c.world["facts"]),
                            "placed": len({f for f in placed_facts if c.facts[f]["kind"] in ("result", "setup",
                                                                                               "comparison")})}}


def _iri(x: str) -> str:
    return f"<https://example.org/paperbuilder/{quote(str(x), safe='')}>"


def _lit(x: str) -> str:
    return '"' + str(x).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def seed_ttl(c: Ctx, ents: dict[str, Any]) -> str:
    lines = ["@prefix ex: <https://example.org/paperbuilder/> .",
             "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .", ""]
    lines += [f"{_iri(k)} a ex:Entity ; ex:kind {_lit(e['kind'])} ; rdfs:label {_lit(e['label'])} ."
              for k, e in ents.items()]
    for r in c.rows:
        obj = f" ; ex:object {_iri(r['object'])}" if r.get("object") else ""
        val = f" ; ex:value {_lit(r['value'])}" if r.get("value") is not None else ""
        lines.append(f"{_iri(r['id'])} a ex:Fact ; ex:inPaper {_iri(r['paper'])} ; ex:subject {_iri(r['subject'])} ; "
                     f"ex:what {_lit(r['what'])}{obj}{val} .")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- export
def export(run: Path, data: Path, domain: str | None = None) -> dict[str, Any]:
    run, data = Path(run), Path(data)
    world = json.loads((run / "world.json").read_text(encoding="utf-8"))
    domain = domain or domain_name(world.get("dataset", run.name))
    if not domain.isidentifier():
        raise ValueError(f"bad domain name {domain!r} (letters, digits and _ only)")
    c = Ctx(run, domain)
    if not c.papers:
        raise ValueError(f"{run}: no checked paper with status ok in papers/")
    seed_dir, ds_dir = data / "seed" / domain, data / "dataset" / domain
    man = seed_dir / "paperfactory.json"
    if seed_dir.exists() and not (man.is_file() and json.loads(man.read_text(encoding="utf-8")).get("source") == MARK):
        raise ValueError(f"{seed_dir} exists and is not a paperbuilder export; pick another domain name")
    for d in (seed_dir, ds_dir):
        if d.exists():
            shutil.rmtree(d)
    build_rows(c)
    ents = entities(c)
    skipped, golds = [], []
    prefix = qid_prefix(domain)
    for q in world["questions"]:
        op = q["answer"]["op"]
        if op not in MAPPERS:
            skipped.append({"question": q["id"], "op": op, "why": "no question type of the seed format fits this op"})
            continue
        golds.append(gold_question(c, q, f"Q-{prefix}-{len(golds) + 1:02d}"))
    for pid, p in c.papers.items():
        write_text(ds_dir / pid / "paper.md", p["text"])
        write_text(seed_dir / "papers" / pid / "paper.md", p["text"])
        write_json(seed_dir / "papers" / pid / "checked.json", {k: v for k, v in p.items() if k != "text"})
    for g in golds:
        write_json(seed_dir / "gold" / f"{g['qid']}.json", g)
    qs = [{"qid": g["qid"], "domain": domain, "split": "test", "type": g["type"], "question": g["wording"]["text"],
           "intent_card": CARD, "intent_text": CARD_TEXT, "answerable": g["answerable"]} for g in golds]
    write_text(ds_dir / "questions" / "test.jsonl", "".join(json.dumps(q, ensure_ascii=False) + "\n" for q in qs))
    write_text(seed_dir / "facts.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in c.rows))
    write_json(seed_dir / "entities.json", ents)
    write_json(seed_dir / "vocab.json", vocab(c, c.rows))
    write_json(seed_dir / "numspans.json", numspans(c))
    m = manifest(c)
    m["skipped_questions"] = skipped
    write_json(man, m)
    write_text(seed_dir / "seed.ttl", seed_ttl(c, ents))
    return {"domain": domain, "seed": str(seed_dir), "dataset": str(ds_dir), "papers": len(c.papers),
            "failed_papers": c.failed, "facts": len(c.rows), "entities": len(ents), "questions": len(golds),
            "skipped": skipped}


class ThesisSeed(Exporter):
    name = "thesis-seed"
    help = "the thesis benchmark's data folder (seed/<domain> + dataset/<domain>), read by evqa and thesis-scorer"

    def export(self, run_dir: Path, out: Path, **options: Any) -> dict[str, Any]:
        return export(Path(run_dir), Path(out), options.get("domain"))
