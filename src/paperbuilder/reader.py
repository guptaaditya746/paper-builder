"""Blind reader (verify step 7b): what a reader that knows no facts finds in each paragraph, and writer precision.

    read(paper, world, caller, notes)       -> readclaims file (formats/readclaims.schema.json, docs/readclaims.md)
    precision(readclaims_files, papers)     -> writer precision and reader coverage, with exact 95% intervals
    read_files(paper_paths, world_path, caller, out_dir)   -> one readclaims-<paper>.json per paper (for the CLI)

The reader model (role "reader") gets one paragraph and its section name (prompts/read_paragraph_v1.md), never the
facts, the plan or other paragraphs, and lists every claim about named things (`$defs/reader_answer`). Code then
places each claim by its quote, names its world entities, finds the planted spans it overlaps and marks additions.
Tables are not read: code makes them from the plan (docs/draft.md), so the writer cannot add anything there, and
their row spans are left out of precision and coverage. The matching and counting rules are in docs/reader.md.

Provenance: Section, sections, sample_papers and writer_of are adapted from paperfactory.readback and
paperfactory.numspans (thesis-research-agent, services/paper-factory), without the thesis-repo imports
(thesis_scorer.facttools, numspans, packs). The fact-tool reading, judge calls and fact matching of readback are not
used here: this reader matches by quote position against the checked paper's exact spans.
"""
from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from paperbuilder import files, formats
from paperbuilder.llm import pmap
from paperbuilder.stats import clopper_pearson

FORMAT = "paperbuilder.readclaims/1"
PROMPT = "read_paragraph_v1"
PROMPT_FILE = Path(__file__).resolve().parent / "prompts" / f"{PROMPT}.md"
READER_ROLE = "reader"
JUDGE_ROLE = "verifier"
SYSTEM = "You read one paragraph of a paper and answer with one JSON object, following the instructions."
CLAIM_FIELDS = ("kind", "subject", "measure", "setting", "value", "unit", "direction", "against", "quote")
UNREAD_NOTE = "unread paragraph"            # notes line for a paragraph whose reader answer was rejected
SAMPLE, SEED = 50, 2026


def answer_schema() -> dict[str, Any]:
    """The reader call's output schema: readclaims `$defs/reader_answer`, with the $defs it refers to."""
    s = formats.schema("readclaims")
    return {**s["$defs"]["reader_answer"], "$defs": s["$defs"]}


# ------------------------------------------------------------------ prompt
def render(paragraph_text: str, section: str) -> str:
    """The reader's prompt for one paragraph: prompts/read_paragraph_v1.md with the input JSON filled in."""
    inp = json.dumps({"section": section, "paragraph": paragraph_text}, ensure_ascii=False)
    return PROMPT_FILE.read_text(encoding="utf-8").replace("{{input}}", inp)


def ask(caller: Any, step: str, paragraph_text: str, section: str) -> list[dict[str, Any]] | None:
    """One reader call: the reader's claims, or None when every answer was rejected."""
    got = caller(READER_ROLE, step, SYSTEM, render(paragraph_text, section), answer_schema())
    return None if got is None else list(got["claims"])


# ------------------------------------------------------------------ matching
@dataclass(frozen=True)
class NameTable:
    regex: re.Pattern[str] | None
    ids: dict[str, list[str]]           # lower-cased name -> entity ids (more than one when names clash)


def name_table(world: dict[str, Any]) -> NameTable:
    """Every name and alias of every world entity, longest first, matched whole-word and case-insensitive. A name
    must not touch a letter, digit or "_", nor be followed by "-" or "." and a digit ("section 9" is not in "section
    9.1")."""
    ids: dict[str, set[str]] = {}
    for eid, e in world.get("entities", {}).items():
        for n in [e.get("name"), *e.get("aliases", [])]:
            if n and n.strip():
                ids.setdefault(n.strip().lower(), set()).add(eid)
    if not ids:
        return NameTable(None, {})
    alts = "|".join(re.escape(n) for n in sorted(ids, key=lambda n: (-len(n), n)))
    return NameTable(re.compile(rf"(?<!\w)(?:{alts})(?!\w)(?![-.]\d)", re.I),
                     {k: sorted(v) for k, v in ids.items()})


def entities_in(quote: str, table: NameTable) -> list[str]:
    """World entity ids named in the quote: leftmost-longest matches, sorted ids."""
    if table.regex is None:
        return []
    return sorted({eid for m in table.regex.finditer(quote) for eid in table.ids[m.group().lower()]})


def span_label(s: dict[str, Any]) -> str:
    return f"{s['id']}#{s['part']}" if s.get("part") else s["id"]


def prose_spans(paper: dict[str, Any]) -> list[dict[str, Any]]:
    """The planted spans the reader can see: fact and claim spans written in sentences (table rows are left out)."""
    return [s for s in paper["spans"] if s.get("form") != "table"]


def place(quote: str, text: str, start: int, end: int) -> tuple[int, int] | None:
    """Where the quote is in text[start:end], verbatim (first occurrence), as offsets in text; None if absent."""
    i = text.find(quote, start, end)
    return None if i < 0 else (i, i + len(quote))


def inside(a: int, b: int, spans: list[dict[str, Any]], text: str) -> bool:
    """Is every letter and digit of text[a:b] inside some span? (Spaces and punctuation at a span's edge, such as a
    closing full stop, do not make a quote stick out.)"""
    cover = [(s["start"], s["end"]) for s in spans]
    return all(any(x <= i < y for x, y in cover) for i in range(a, b) if text[i].isalnum())


def overlapped(a: int, b: int, spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [s for s in spans if s["start"] < b and a < s["end"]]


def mark(claim: dict[str, Any], paper: dict[str, Any], par: dict[str, Any], n: int, table: NameTable
         ) -> dict[str, Any]:
    """A reader claim plus what code finds: id, place, entities, planted spans and the addition flag."""
    out = {"id": f"{paper['paper']}-{par['id']}-c{n}", "paragraph": par["id"], "section": par["section"]}
    out |= {k: claim[k] for k in CLAIM_FIELDS}
    at = place(claim["quote"], paper["text"], par["start"], par["end"])
    if at is None:
        return out | {"start": None, "end": None, "entities": [], "spans": [], "addition": False}
    a, b = at
    spans = prose_spans(paper)
    hit = overlapped(a, b, spans)
    ents = entities_in(claim["quote"], table)
    return out | {"start": a, "end": b, "entities": ents, "spans": list(dict.fromkeys(span_label(s) for s in hit)),
                  "addition": bool(ents) and not inside(a, b, hit, paper["text"])}


# ------------------------------------------------------------------ reading a paper
def reader_identity(caller: Any) -> dict[str, str]:
    r = caller.s.role(READER_ROLE)
    return {"provider": r.provider, "model": r.model, "prompt": PROMPT}


def read(paper: dict[str, Any], world: dict[str, Any], caller: Any, notes: list[str] | None = None
         ) -> dict[str, Any]:
    """The readclaims file of one checked paper: one reader call per paragraph (tables are not read). `notes` (the
    settings notes, e.g. "verifier is the same model as writer"; default: the caller's) are copied into the file,
    followed by one "unread paragraph: <id> (...)" line per paragraph whose answer was rejected."""
    notes = list(caller.s.notes if notes is None else notes)
    out = {"format": FORMAT, "paper": paper["paper"], "reader": reader_identity(caller), "notes": notes,
           "claims": []}
    if paper.get("status") != "ok":
        out["notes"].append("paper not read: it failed the check step")
        return out
    table = name_table(world)
    pars = paper["paragraphs"]

    def one(par: dict[str, Any]) -> list[dict[str, Any]] | None:
        return ask(caller, f"read:{paper['paper']}:{par['id']}", paper["text"][par["start"]:par["end"]],
                   par["section"])
    answers = pmap(one, pars, caller.s.role(READER_ROLE).max_parallel)
    for par, claims in zip(pars, answers):
        if claims is None:
            out["notes"].append(f"{UNREAD_NOTE}: {par['id']} (the reader's answer was rejected)")
            continue
        out["claims"] += [mark(c, paper, par, n, table) for n, c in enumerate(claims, 1)]
    return out


def read_files(paper_paths: list[Path | str], world_path: Path | str, caller: Any, out_dir: Path | str,
               notes: list[str] | None = None) -> list[Path]:
    """Read every checked paper and write out_dir/readclaims-<paper>.json; returns the written paths."""
    world = json.loads(Path(world_path).read_text(encoding="utf-8"))
    written = []
    for p in paper_paths:
        paper = json.loads(Path(p).read_text(encoding="utf-8"))
        rc = read(paper, world, caller, notes)
        if errs := formats.validate(rc, "readclaims"):
            raise ValueError(f"readclaims of {paper['paper']} is not valid: {errs[:3]}")
        path = Path(out_dir) / f"readclaims-{paper['paper']}.json"
        files.write_json(path, rc)
        written.append(path)
    return written


# ------------------------------------------------------------------ precision and coverage
def rate(k: int, n: int) -> dict[str, Any]:
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None, "ci95_exact": clopper_pearson(k, n)}


def _load(x: dict[str, Any] | Path | str) -> dict[str, Any]:
    return x if isinstance(x, dict) else json.loads(Path(x).read_text(encoding="utf-8"))


def precision(readclaims_files: list[Any], papers: list[Any]) -> dict[str, Any]:
    """Writer precision = planted / (planted + additions) and reader coverage = planted spans overlapped by at least
    one placed reader claim / planted spans, over all given papers, each with an exact (Clopper-Pearson) 95%
    interval. planted = the paper's planted prose spans: fact spans (each part of a distributed fact is one span) and
    author-claim spans (one per paragraph). additions = addition claims, a quote position counted once. Inputs are
    dicts or paths; papers are matched to readclaims by paper id."""
    by_id = {p["paper"]: p for p in map(_load, papers)}
    planted = covered = n_add = n_claims = 0
    kinds = {"fact": 0, "claim": 0}
    additions, uncovered, unplaced, unread, notes, per = [], [], [], [], [], {}
    for rc in map(_load, readclaims_files):
        pid = rc["paper"]
        if pid not in by_id:
            raise ValueError(f"readclaims for {pid} but no checked paper {pid} was given")
        paper = by_id[pid]
        spans = prose_spans(paper)
        placed = [c for c in rc["claims"] if c["start"] is not None]
        n_claims += len(rc["claims"])
        seen: set[tuple[int, int]] = set()
        adds = []
        for c in placed:
            if c["addition"] and (c["start"], c["end"]) not in seen:
                seen.add((c["start"], c["end"]))
                adds.append({"paper": pid, "id": c["id"], "paragraph": c["paragraph"], "quote": c["quote"],
                             "entities": c["entities"], "spans": c["spans"]})
        cov = 0
        for s in spans:
            kinds[s["kind"]] += 1
            if any(c["start"] < s["end"] and s["start"] < c["end"] for c in placed):
                cov += 1
            else:
                uncovered.append({"paper": pid, "span": span_label(s), "paragraph": s["paragraph"]})
        unplaced += [{"paper": pid, "id": c["id"], "quote": c["quote"]} for c in rc["claims"] if c["start"] is None]
        unread += [{"paper": pid, "note": x} for x in rc["notes"] if x.startswith(UNREAD_NOTE)]
        notes += [x for x in rc["notes"] if not x.startswith(UNREAD_NOTE) and x not in notes]
        planted, covered, n_add = planted + len(spans), covered + cov, n_add + len(adds)
        additions += adds
        per[pid] = {"planted": len(spans), "additions": len(adds), "covered": cov,
                    "writer_precision": rate(len(spans), len(spans) + len(adds)), "reader_coverage": rate(cov, len(spans))}
    return {"papers": len(per), "planted": planted, "planted_by_kind": kinds, "additions": n_add,
            "writer_precision": rate(planted, planted + n_add), "reader_coverage": rate(covered, planted),
            "claims": n_claims,
            "unplaced_quotes": len(unplaced), "unplaced": unplaced, "unread_paragraphs": unread,
            "additions_list": additions, "uncovered": uncovered, "notes": notes, "by_paper": per}


# ------------------------------------------------------------------ sections, samples (realism's fact kinds)
@dataclass(frozen=True)
class Section:
    start: int                 # offsets in the Markdown
    end: int
    heading: str

    def text(self, md: str) -> str:
        return md[self.start:self.end]


MAX_CHARS = 12000                       # a longer section is split at a paragraph
SKIP_HEADINGS = re.compile(r"^\s*(?:\d+(?:\.\d+)*\.?\s*)?(?:references|bibliography|works cited)\s*$", re.I)
HEAD = re.compile(r"(?m)^(#{1,2})\s+(.*?)\s*#*\s*$")


def sections(md: str, max_chars: int = MAX_CHARS) -> list[Section]:
    """h1/h2 blocks (h3+ stay inside); the title block joins the next block (title + abstract); References are
    skipped; a block longer than max_chars is split at paragraph breaks."""
    heads = [(m.start(), m.group(2)) for m in HEAD.finditer(md)]
    if not heads or heads[0][0] > 0 and md[:heads[0][0]].strip():
        heads = [(0, "")] + heads
    blocks = [[a, heads[i + 1][0] if i + 1 < len(heads) else len(md), h] for i, (a, h) in enumerate(heads)]
    if len(blocks) > 1 and md[blocks[0][0]:].startswith("# "):
        blocks[1] = [blocks[0][0], blocks[1][1], f"{blocks[0][2]} / {blocks[1][2]}"]
        blocks = blocks[1:]
    out: list[Section] = []
    for a, b, h in blocks:
        if SKIP_HEADINGS.match(h) or not md[a:b].strip():
            continue
        while b - a > max_chars:
            cut = md.rfind("\n\n", a + 1, a + max_chars)
            cut = cut if cut > a else a + max_chars
            out.append(Section(a, cut, h))
            a = cut
        out.append(Section(a, b, h))
    return out


def writer_of(p: dict[str, Any]) -> str:
    """The writer model of a paper or manifest entry: writer.model (checked papers), a writer string, else
    "unknown"."""
    w = p.get("writer")
    if isinstance(w, dict) and w.get("model"):
        return str(w["model"])
    return str(w) if isinstance(w, str) and w else "unknown"


def sample_papers(papers: list[dict[str, Any]], n: int = SAMPLE, seed: int = SEED) -> list[dict[str, Any]]:
    """n papers, stratified by writer model (largest remainder), fixed seed; all papers if there are n or fewer."""
    if len(papers) <= n:
        return list(papers)
    by: dict[str, list[dict[str, Any]]] = {}
    for p in papers:
        by.setdefault(writer_of(p), []).append(p)
    quota = {w: n * len(ps) / len(papers) for w, ps in by.items()}
    take = {w: int(q) for w, q in quota.items()}
    for w in sorted(quota, key=lambda w: (-(quota[w] - take[w]), w))[:n - sum(take.values())]:
        take[w] += 1
    rng = random.Random(seed)
    keep = {p["id"] for w in sorted(by) for p in rng.sample(by[w], take[w])}
    return [p for p in papers if p["id"] in keep]


PARA_SPLIT = re.compile(r"\n\s*\n")


def section_paragraphs(text: str) -> list[str]:
    """The prose paragraphs of a section's Markdown: blank-line blocks without headings and table lines."""
    out = []
    for block in PARA_SPLIT.split(text):
        lines = [x for x in block.splitlines() if x.strip() and not x.lstrip().startswith(("#", "|"))]
        if lines:
            out.append(" ".join(x.strip() for x in lines))
    return out


class Reader:
    """Section-level reading for realism's fact kinds, on real and synthetic Markdown alike: each prose paragraph of
    the section gets one reader call (same prompt as `read`); a claim's kind is its "tool". A quote not found
    verbatim in its paragraph is dropped and counted."""

    def __init__(self, caller: Any, field: Any = None):
        self.caller, self.field = caller, field

    def read(self, pid: str, sec: Section, md: str) -> dict[str, Any]:
        """{"read": every paragraph answered, "calls": [claim + "tool"], "dropped": n, "repaired": 0}."""
        ok, calls, dropped = True, [], 0
        for i, par in enumerate(section_paragraphs(sec.text(md))):
            got = ask(self.caller, f"kinds:{pid}:{sec.start}:{i}", par, sec.heading)
            if got is None:
                ok = False
                continue
            for c in got:
                if c["quote"] in par:
                    calls.append(c | {"tool": c["kind"]})
                else:
                    dropped += 1
        return {"read": ok, "calls": calls, "dropped": dropped, "repaired": 0}


ADDITION_COLUMNS = ["id", "paper", "section", "paragraph", "quote", "sentence", "names", "options", "label", "note"]
ADDITION_LABELS = ("connecting", "true-unplanned", "false")


def export_additions(readclaims_files: list[Any], papers: list[Any], world: dict[str, Any], path: str | Path
                     ) -> dict[str, Any]:
    """A CSV of every addition for hand labels. label, one of ADDITION_LABELS: 'connecting' (harmless connecting
    text), 'true-unplanned' (a true statement about a world entity that the plan did not plant), 'false' (a
    statement about a world entity that the world contradicts). One row per distinct quote position."""
    import csv
    rcs = [_load_json(x) for x in readclaims_files]
    by_paper = {p["paper"]: p for p in (_load_json(x) for x in papers)}
    names = {eid: e["name"] for eid, e in world["entities"].items()}
    rows, seen = [], set()
    for rc in rcs:
        text = by_paper[rc["paper"]]["text"]
        for c in rc["claims"]:
            if not c.get("addition") or (rc["paper"], c["start"], c["end"]) in seen:
                continue
            seen.add((rc["paper"], c["start"], c["end"]))
            a = max(text.rfind(". ", 0, c["start"]), text.rfind("\n", 0, c["start"])) + 1
            b = min([x for x in (text.find(". ", c["end"]), text.find("\n", c["end"])) if x >= 0] or [len(text)])
            rows.append({"id": c["id"], "paper": rc["paper"], "section": c["section"], "paragraph": c["paragraph"],
                         "quote": c["quote"], "sentence": text[a:b + 1].strip(),
                         "names": "; ".join(names.get(e, e) for e in c["entities"]),
                         "options": " / ".join(ADDITION_LABELS), "label": "", "note": ""})
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=ADDITION_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return {"rows": len(rows), "path": str(p)}


def _load_json(x: Any) -> Any:
    return json.loads(Path(x).read_text(encoding="utf-8")) if isinstance(x, (str, Path)) else x
