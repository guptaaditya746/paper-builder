"""Paper length: section word budgets and paragraph lengths, measured on real CS papers (docs/length.md).

measure(realism_dir) reads the real papers' Markdown (realism_dir/cs/<id>.md), sorts each top-level heading into one
of our sections (SECTION_RX, first match; anything else is "method": design, approach, system ...), and counts the
words of body paragraphs (headings, captions, display math and paragraphs under 15 words left out) per section.
It returns per section: the mean share of body words, the median words of its paragraphs, and in how many papers it
occurs; and the body length (median, quartiles). The result is kept in packs/targets/length-cs.json, so a build does
not need the raw texts.

budget(pages, targets) turns a page count into words per section: pages x WORDS_PER_PAGE body words, split by the
real shares. WORDS_PER_PAGE is an assumption (one two-column page of body text, figures left out), not a measurement:
the real texts carry no page count.
"""
from __future__ import annotations

import json
import re
import statistics as st
from collections import defaultdict
from pathlib import Path
from typing import Any

TARGETS_FILE = Path(__file__).parent / "packs" / "targets" / "length-cs.json"
WORDS_PER_PAGE = 750          # assumption: body words on one two-column page (figures and tables left out)
MIN_PARA_WORDS = 15
MIN_BODY_WORDS = 1500         # shorter texts are extended abstracts or failed conversions: left out
SECTIONS = ("abstract", "introduction", "related_work", "method", "experimental_setup", "results", "discussion",
            "limitations", "conclusion")
SECTION_RX = [
    ("abstract", r"abstract"),
    ("introduction", r"introduction|overview|motivation"),
    ("related_work", r"related|background|prior work|literature|preliminar"),
    ("experimental_setup", r"experiment(?:al)? (?:setup|settings?|design|methodology)|setup|evaluation "
                           r"(?:setup|methodology)|methodology|implementation|datasets?|benchmarks?"),
    ("results", r"results?|evaluation|experiments?|findings|empirical|case stud|performance|analysis|user study"),
    ("discussion", r"discussion|implications|lessons"),
    ("limitations", r"limitations?|threats|future work"),
    ("conclusion", r"conclu|summary|closing"),
]
_NUM = re.compile(r"^[\W\d.]*(?:[IVX]+\.)?\s*")
_SUB = re.compile(r"^\W*\d+\.\d")          # "3.1 ..." a subsection: keeps its parent's section


def classify(heading: str) -> str:
    h = _NUM.sub("", heading).lower()
    for name, rx in SECTION_RX:
        if re.match(rx, h):
            return name
    return "method"


def paper_sections(md: str) -> dict[str, list[int]]:
    """Section -> word counts of its body paragraphs, for one real paper."""
    from paperbuilder.realism import CAPTION, SKIP_SECTION, _words
    from paperbuilder.text import normalize_paper
    p = normalize_paper(md)
    out: dict[str, list[int]] = defaultdict(list)
    sec, heads = None, 0
    for u in p.units:
        t = p.text[u.start:u.end]
        if u.kind == "heading":
            heads += 1
            if heads == 1:
                continue                                    # the title
            if SKIP_SECTION.match(t) and classify(t) != "abstract":
                sec = "skip"
                continue
            c = classify(t)
            if sec in (None, "skip") or not _SUB.match(t):
                sec = c
            continue
        if sec in (None, "skip") or u.kind != "paragraph" or CAPTION.match(t) or t.lstrip().startswith(("$$", "\\[",
                                                                                                         "<")):
            continue
        n = len(_words(t))
        if n >= MIN_PARA_WORDS:
            out[sec].append(n)
    return out


def measure(realism_dir: str | Path) -> dict[str, Any]:
    rows = []
    for f in sorted((Path(realism_dir) / "cs").glob("*.md")):
        secs = paper_sections(f.read_text(encoding="utf-8"))
        body = sum(sum(v) for k, v in secs.items() if k != "abstract")
        if body >= MIN_BODY_WORDS:
            rows.append((secs, body))
    bodies = [b for _, b in rows]
    out: dict[str, Any] = {
        "what": "words per section and per paragraph in real CS papers (paperbuilder.lengths.measure)",
        "papers": len(rows),
        "body_words": {"median": st.median(bodies), "quartiles": [round(x) for x in st.quantiles(bodies, n=4)]},
        "words_per_page": WORDS_PER_PAGE, "words_per_page_note": "assumption, not measured (no page counts)",
        "sections": {}}
    for s in SECTIONS:
        paras = [n for secs, _ in rows for n in secs.get(s, [])]
        share = 0.0 if s == "abstract" else st.mean(sum(secs.get(s, [])) / b for secs, b in rows)
        out["sections"][s] = {
            "share": round(share, 4), "in_papers": sum(1 for secs, _ in rows if secs.get(s)),
            "words_median": round(st.median([sum(secs[s]) for secs, _ in rows if secs.get(s)])) if paras else 0,
            "paragraph_words": round(st.median(paras)) if paras else 0}
    return out


def targets(path: str | Path = TARGETS_FILE) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def budget(pages: float, t: dict[str, Any] | None = None, words_per_page: int | None = None) -> dict[str, int]:
    """Words per section for a paper of `pages` pages: body words split by the real shares (abstract: its median
    length). Our "results" also holds the ablation; "discussion" holds the code-made comparisons."""
    t = t or targets()
    body = pages * (words_per_page or t.get("words_per_page", WORDS_PER_PAGE))
    secs = t["sections"]
    total = sum(v["share"] for k, v in secs.items() if k != "abstract")
    out = {k: round(body * v["share"] / total) for k, v in secs.items() if k != "abstract"}
    out["abstract"] = int(secs["abstract"]["words_median"])
    return out


def paragraph_words(section: str, t: dict[str, Any] | None = None) -> int:
    t = t or targets()
    sec = {"ablation": "results"}.get(section, section)
    return int(t["sections"].get(sec, {}).get("paragraph_words") or 75)


def pages_of(world: dict[str, Any], data: dict[str, Any], pid: str) -> float | None:
    """A paper's length in pages: the largest `pages` of the questions it serves, else defaults.pages (None: natural
    length, no word budget)."""
    per_q = {str(q.get("id")): q.get("pages") for q in data.get("questions", []) if isinstance(q, dict)}
    asked = [per_q[q] for q in world["papers"][pid].get("questions", []) if per_q.get(q)]
    return max(asked) if asked else (data.get("defaults") or {}).get("pages")
