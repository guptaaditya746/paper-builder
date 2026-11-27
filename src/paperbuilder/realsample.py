"""Real computer-science sample for the realism check: open-licence arXiv papers in five subfields, turned into
Markdown and measured like the synthetic papers (paperbuilder.realism). See docs/realism.md.

Steps (network only in `candidates` and `download`; no model calls anywhere):

    python -m paperbuilder.realsample candidates --out runs/realism       # OAI-PMH metadata -> candidates.json
    python -m paperbuilder.realsample download   --out runs/realism       # arXiv HTML -> runs/realism/cs/<id>.md
    python -m paperbuilder.realsample measure    --out runs/realism --data data/realism
                                                                          # -> manifest-cs.json, stats-cs.json
    paperbuilder realism --sample data/realism/manifest-cs.json --papers runs/<build>/papers

Licences: only papers whose arXiv licence is CC BY, CC BY-SA (any version) or CC0 are selected. Every other
licence (arXiv non-exclusive, CC BY-NC*, CC BY-ND*, missing) is left out before anything is downloaded.

Text source: the arXiv HTML rendering of the LaTeX source (LaTeXML, arxiv.org/html/<id>), not the PDF, so there are
no page headers, footers, line breaks or hyphenation to undo. `html_to_markdown` keeps the title, section headings,
the abstract, body paragraphs and list items, and drops the bibliography, appendices, footnotes, figures, tables,
captions, algorithms, code listings, author blocks and the page chrome. Inline math becomes [MATH] (a number when the
formula is only a number), a display equation inside a paragraph becomes [MATH], and run-in paragraph titles
(\\paragraph{...}) are dropped. Papers without an HTML rendering are skipped and the next candidate is used.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Mapping, Sequence
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from paperbuilder import packs, realism
from paperbuilder.text import split_rules

SUBFIELDS: dict[str, tuple[str, ...]] = {
    "systems": ("cs.OS", "cs.DC", "cs.PF"),
    "algorithms": ("cs.DS",),
    "security": ("cs.CR",),
    "software_engineering": ("cs.SE",),
    "hci": ("cs.HC",),
}
PER_SUBFIELD, RESERVE = 50, 25
EXPERIMENTAL = {"systems", "security", "software_engineering", "hci"}   # prefer papers with experiments
OAI = "https://oaipmh.arxiv.org/oai"
HTML_URL = "https://arxiv.org/html/{id}"
USER_AGENT = "paperbuilder-realism/0.1 (text statistics of open-licence papers; python-urllib)"
DELAY = 3.5                         # seconds between requests (arXiv asks for >= 3)
HARVEST_FROM, HARVEST_UNTIL, FIRST_MONTH = "2026-06-01", "2026-10-31", "2601"   # FIRST_MONTH: arXiv id yymm
CS_PROPS = realism.PROPS + ("para_words",)

# ------------------------------------------------------------------ licences
_CC = re.compile(r"creativecommons\.org/(licenses|publicdomain)/([a-z-]+)/(\d(?:\.\d)?)", re.I)
OK_LICENCES = {"CC BY", "CC BY-SA", "CC0"}


def licence_class(url: str | None) -> str:
    """Short licence name of an arXiv licence URL: "CC BY", "CC BY-SA", "CC0", "CC BY-NC", "CC BY-NC-SA",
    "CC BY-NC-ND", "CC BY-ND", "arXiv non-exclusive", "missing" or "other: <url>"."""
    if not url or not url.strip():
        return "missing"
    u = url.strip()
    if "arxiv.org/licenses/nonexclusive-distrib" in u:
        return "arXiv non-exclusive"
    if m := _CC.search(u):
        kind, code = m.group(1).lower(), m.group(2).lower()
        if kind == "publicdomain":
            return "CC0" if code == "zero" else f"other: {u}"
        return "CC " + code.upper()
    return f"other: {u}"


def licence_ok(url: str | None) -> bool:
    return licence_class(url) in OK_LICENCES


# ------------------------------------------------------------------ OAI-PMH metadata
_NS = {"o": "http://www.openarchives.org/OAI/2.0/", "a": "http://arxiv.org/OAI/arXiv/"}


def parse_oai(xml_text: str) -> tuple[list[dict[str, Any]], str | None]:
    """(records, resumption token or None) of one OAI-PMH ListRecords/GetRecord page in the arXiv format."""
    root = ET.fromstring(xml_text)
    out = []
    for rec in root.iter(f"{{{_NS['o']}}}record"):
        md = rec.find("o:metadata/a:arXiv", _NS)
        if md is None:
            continue

        def g(tag: str) -> str:
            e = md.find(f"a:{tag}", _NS)
            return re.sub(r"\s+", " ", e.text).strip() if e is not None and e.text else ""
        cats = g("categories").split()
        out.append({"id": g("id"), "title": g("title"), "categories": cats, "primary": cats[0] if cats else "",
                    "created": g("created"), "updated": g("updated"), "comments": g("comments"),
                    "licence_url": g("license"), "licence": licence_class(g("license")), "abstract": g("abstract")})
    tok = root.find(".//o:resumptionToken", _NS)
    return out, (tok.text.strip() if tok is not None and tok.text and tok.text.strip() else None)


class Fetcher:
    """GET with a generic User-Agent, at least DELAY seconds between requests, and retries on 503/429."""

    def __init__(self, delay: float = DELAY) -> None:
        self.delay, self.last = delay, 0.0

    def __call__(self, url: str) -> tuple[int, str]:
        for attempt in range(4):
            wait = self.last + self.delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return r.status, r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                if e.code in (429, 503) and attempt < 3:
                    time.sleep(int(e.headers.get("Retry-After") or 20))
                    continue
                return e.code, ""
            except (urllib.error.URLError, TimeoutError):
                if attempt < 3:
                    time.sleep(20)
                    continue
                return 0, ""
        return 0, ""


def oai_set(category: str) -> str:
    """OAI set of an arXiv category: cs.OS -> cs:cs:OS."""
    arch, sub = category.split(".")
    return f"{arch}:{arch}:{sub}"


def harvest(category: str, fetch: Callable[[str], tuple[int, str]], frm: str = HARVEST_FROM,
            until: str = HARVEST_UNTIL) -> list[dict[str, Any]]:
    """All OAI records in set cs:cs:<XX> with a datestamp in [frm, until]."""
    q = {"verb": "ListRecords", "metadataPrefix": "arXiv", "set": oai_set(category), "from": frm, "until": until}
    url = OAI + "?" + urllib.parse.urlencode(q)
    out: list[dict[str, Any]] = []
    while url:
        status, body = fetch(url)
        if status != 200:
            raise RuntimeError(f"OAI request failed ({status}): {url}")
        if (err := re.search(r'<error code="(\w+)"', body)) and err.group(1) != "noRecordsMatch":
            raise RuntimeError(f"OAI error {err.group(1)}: {url}")
        recs, tok = parse_oai(body)
        out += recs
        print(f"  {category}: {len(out)} records", file=sys.stderr)
        url = OAI + "?" + urllib.parse.urlencode({"verb": "ListRecords", "resumptionToken": tok}) if tok else ""
    return out


NOT_RESEARCH = re.compile(r"\b(?:survey|review|systematic\s+mapping|SoK|tutorial|position\s+paper|vision\s+paper|"
                          r"roadmap|perspective|lecture\s+notes|thesis|dissertation|book|erratum|corrigendum|"
                          r"workshop\s+report|proceedings)\b", re.I)
EXPERIMENT_CUE = re.compile(r"\b(?:evaluat\w*|experiment\w*|benchmark\w*|measur\w*|user\s+stud\w*|participants?|"
                            r"empirical\w*|prototype|implement\w*|interview\w*|throughput|latency|speedup|"
                            r"outperform\w*|case\s+stud\w*|dataset)\b", re.I)


def research_paper(r: Mapping[str, Any]) -> bool:
    text = r["title"] + " " + r.get("comments", "")
    return not NOT_RESEARCH.search(text) and "withdrawn" not in r.get("comments", "").lower()


def select(records: Sequence[Mapping[str, Any]], subfield: str, n: int = PER_SUBFIELD, reserve: int = RESERVE,
           first_month: str = FIRST_MONTH) -> list[dict[str, Any]]:
    """n + reserve candidates of one subfield: primary category in the subfield, licence CC BY / BY-SA / CC0,
    first submitted in or after first_month (the yymm of a new-style arXiv id; OAI "created" is the date of the
    newest version, so it cannot tell), a research paper (no survey, SoK, thesis, ...). Ordered by: has an
    experiment cue in the abstract (subfields in EXPERIMENTAL only), then newest first, then id. Each row gets
    rank (1-based) and role ("sample" for the first n, else "reserve")."""
    cats = SUBFIELDS[subfield]
    seen: set[str] = set()
    pool = []
    for r in records:
        if r["id"] in seen or r["primary"] not in cats or not licence_ok(r["licence_url"]):
            continue
        if not re.fullmatch(r"\d{4}\.\d{4,5}", r["id"]) or r["id"][:4] < first_month or not research_paper(r):
            continue
        seen.add(r["id"])
        cue = bool(EXPERIMENT_CUE.search(r["abstract"])) if subfield in EXPERIMENTAL else True
        pool.append(dict(r) | {"experiment_cue": cue})
    pool.sort(key=lambda r: (not r["experiment_cue"], _neg(r["created"]), r["id"]))
    out = []
    for i, r in enumerate(pool[:n + reserve]):
        out.append({k: v for k, v in r.items() if k != "abstract"} | {"subfield": subfield, "rank": i + 1,
                                                                     "role": "sample" if i < n else "reserve"})
    return out


def _neg(date: str) -> str:
    return "".join(chr(255 - ord(c)) for c in date)


def licence_summary(records: Sequence[Mapping[str, Any]], chosen: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Licence counts per subfield over all harvested primary-category papers, and over the chosen ones."""
    out: dict[str, Any] = {}
    for sf, cats in SUBFIELDS.items():
        pool: dict[str, int] = {}
        ids: set[str] = set()
        for r in records:
            if r["primary"] in cats and r["id"] not in ids:
                ids.add(r["id"])
                pool[r["licence"]] = pool.get(r["licence"], 0) + 1
        ch: dict[str, int] = {}
        for r in chosen:
            if r["subfield"] == sf:
                ch[r["licence"]] = ch.get(r["licence"], 0) + 1
        out[sf] = {"harvested": dict(sorted(pool.items(), key=lambda x: -x[1])), "chosen": ch,
                   "unclear_chosen": sum(v for k, v in ch.items() if k not in OK_LICENCES)}
    return out


def run_candidates(out: Path, fetch: Callable[[str], tuple[int, str]] | None = None) -> dict[str, Any]:
    fetch = fetch or Fetcher()
    cats = sorted({c for cs in SUBFIELDS.values() for c in cs})
    records: list[dict[str, Any]] = []
    cache = out / "oai-records.json"
    if cache.exists():
        records = json.loads(cache.read_text(encoding="utf-8"))
    else:
        for c in cats:
            records += harvest(c, fetch)
        out.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(records) + "\n", encoding="utf-8")
    chosen = [r for sf in SUBFIELDS for r in select(records, sf)]
    summary = licence_summary(records, chosen)
    doc = {"what": "Real CS papers for the realism check: candidates per subfield (role sample, then reserve).",
           "made": time.strftime("%Y-%m-%d"), "source": f"arXiv OAI-PMH {OAI}, sets "
           + ", ".join(oai_set(c) for c in cats) + f", datestamp {HARVEST_FROM}..{HARVEST_UNTIL}, "
           f"arXiv id month >= {FIRST_MONTH} (first submitted in 2026)", "licences_allowed": sorted(OK_LICENCES),
           "subfields": {k: list(v) for k, v in SUBFIELDS.items()}, "licence_summary": summary,
           "candidates": chosen}
    out.mkdir(parents=True, exist_ok=True)
    (out / "candidates.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "licence-summary.md").write_text(summary_md(summary), encoding="utf-8")
    return doc


def summary_md(summary: Mapping[str, Any]) -> str:
    lines = ["# Licences of the harvested arXiv papers (primary category)", "",
             "| subfield | harvested, by licence | chosen (sample + reserve) | unclear among chosen |", "|---|---|---|---|"]
    for sf, s in summary.items():
        h = ", ".join(f"{k} {v}" for k, v in s["harvested"].items())
        c = ", ".join(f"{k} {v}" for k, v in s["chosen"].items())
        lines.append(f"| {sf} | {h} | {c} | {s['unclear_chosen']} |")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ arXiv HTML (LaTeXML) -> Markdown
VOID = {"br", "img", "hr", "meta", "link", "input", "col", "area", "base", "wbr", "source", "mprescripts", "none"}
SKIP_TAGS = {"script", "style", "nav", "header", "footer", "button", "svg", "img", "figure", "noscript", "form",
             "annotation", "annotation-xml", "sup"}
SKIP_CLASSES = {"ltx_bibliography", "ltx_appendix", "ltx_note", "ltx_figure", "ltx_table", "ltx_float",
                "ltx_authors", "ltx_page_header", "ltx_page_footer", "ltx_listing", "ltx_TOC", "ltx_dates",
                "ltx_acknowledgements", "ltx_acknowledgement", "ltx_classification", "ltx_keywords",
                "ltx_pagination", "ltx_tabular", "ltx_flex_figure", "ltx_role_footnote", "ltx_bibblock",
                "ltx_title_paragraph", "ltx_title_subparagraph", "ltx_title_theorem", "ltx_title_proof",
                "ltx_error", "ltx_rdf", "ltx_logical-block_title", "package-alerts", "ltx_document_info",
                "ltx_page_logo", "ltx_role_affiliation", "ltx_contact"}
HEADING_LEVEL = {"ltx_title_document": 1, "ltx_title_abstract": 2, "ltx_title_section": 2,
                 "ltx_title_appendix": 2, "ltx_title_bibliography": 2, "ltx_title_acknowledgements": 2,
                 "ltx_title_subsection": 3, "ltx_title_subsubsection": 4}
NUMERIC_MATH = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?\s*(?:\\?%)?")


class _Node:
    __slots__ = ("tag", "attrs", "kids")

    def __init__(self, tag: str, attrs: dict[str, str]) -> None:
        self.tag, self.attrs, self.kids = tag, attrs, []

    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").split())


class _Tree(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {})
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        n = _Node(tag, {k: v or "" for k, v in attrs})
        self.stack[-1].kids.append(n)
        if tag not in VOID:
            self.stack.append(n)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.stack[-1].kids.append(_Node(tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].kids.append(data)


def _skip(n: _Node) -> bool:
    return n.tag in SKIP_TAGS or bool(n.classes & SKIP_CLASSES) or n.attrs.get("aria-hidden") == "true"


def _math(n: _Node) -> str:
    alt = html.unescape(n.attrs.get("alttext", "")).strip()
    if alt and NUMERIC_MATH.fullmatch(alt):
        return " " + alt.replace("\\%", "%").replace(" ", "") + " "
    return " [MATH] "


def _is_display_math(n: _Node) -> bool:
    return n.tag == "table" and bool(n.classes & {"ltx_equation", "ltx_equationgroup", "ltx_eqn_table"}) or (
        n.tag == "math" and n.attrs.get("display") == "block")


def _inline(n: _Node | str) -> str:
    if isinstance(n, str):
        return n
    if _skip(n):
        return ""
    if n.tag == "math":
        return _math(n)
    if _is_display_math(n):
        return " [MATH] "
    if n.tag == "table":
        return ""
    if n.tag == "br":
        return " "
    sep = " " if n.tag in ("p", "div", "li", "ul", "ol", "section", "td", "tr", "h1", "h2", "h3", "h4",
                           "h5", "h6", "dd", "dt") else ""
    return sep + "".join(_inline(k) for k in n.kids) + sep


def _clean(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s+([,.;:!?)\]])", r"\1", s)
    s = re.sub(r"([(\[])\s+", r"\1", s)
    return s.lstrip("|#>*+ ")


def _heading(n: _Node) -> int:
    if n.tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
        for c, lvl in HEADING_LEVEL.items():
            if c in n.classes:
                return lvl
    return 0


def html_to_markdown(page: str) -> str:
    """Markdown of an arXiv HTML (LaTeXML) paper: "# title", "## section" headings, paragraphs and "- " list items;
    everything listed in the module docstring is dropped."""
    t = _Tree()
    t.feed(page)
    t.close()
    blocks: list[str] = []

    def add(s: str, prefix: str = "") -> None:
        s = _clean(s)
        if s:
            blocks.append(prefix + s)

    def items(n: _Node) -> None:
        for k in n.kids:
            if isinstance(k, _Node) and k.tag == "li" and not _skip(k):
                add(_inline(k), "- ")

    def para(n: _Node) -> None:
        buf: list[str] = []
        for k in n.kids:
            if isinstance(k, _Node) and k.tag in ("ul", "ol") and not _skip(k):
                add("".join(buf))
                buf = []
                items(k)
            else:
                buf.append(_inline(k))
        add("".join(buf))

    def walk(n: _Node, in_body: bool) -> None:
        for k in n.kids:
            if isinstance(k, str) or _skip(k):
                continue
            if lvl := _heading(k):
                add(_inline(k), "#" * lvl + " ")
            elif k.tag in ("ul", "ol"):
                items(k)
            elif "ltx_para" in k.classes or k.tag == "p":
                para(k)
            else:
                walk(k, in_body)
    walk(t.root, False)
    return "\n\n".join(blocks) + "\n"


def run_download(out: Path, fetch: Callable[[str], tuple[int, str]] | None = None,
                 per_subfield: int = PER_SUBFIELD, min_words: int = 1500) -> dict[str, Any]:
    """Download HTML for the candidates in order until each subfield has per_subfield usable papers (Markdown
    with >= min_words words in body paragraphs). Raw HTML goes to out/cs/html/<id>.html, Markdown to
    out/cs/<id>.md, the log to out/download.json. Already downloaded files are reused."""
    fetch = fetch or Fetcher()
    doc = json.loads((out / "candidates.json").read_text(encoding="utf-8"))
    bad = [c["id"] for c in doc["candidates"] if not licence_ok(c["licence_url"])]
    if bad:
        raise SystemExit(f"refusing to download: unclear licences for {bad}")
    (out / "cs" / "html").mkdir(parents=True, exist_ok=True)
    log: dict[str, Any] = {"kept": [], "skipped": []}
    for sf in SUBFIELDS:
        kept = 0
        for c in [c for c in doc["candidates"] if c["subfield"] == sf]:
            if kept >= per_subfield:
                break
            hp, mp = out / "cs" / "html" / f"{c['id']}.html", out / "cs" / f"{c['id']}.md"
            if not hp.exists():
                status, body = fetch(HTML_URL.format(id=c["id"]))
                if status != 200 or "ltx_document" not in body:
                    log["skipped"].append({"id": c["id"], "subfield": sf, "why": f"no arXiv HTML (status {status})"})
                    continue
                hp.write_text(body, encoding="utf-8")
            page = hp.read_text(encoding="utf-8")
            md = html_to_markdown(page)
            words = sum(len(realism._words(t)) for _, t in realism.body_paragraphs(md, 10_000))
            if words < min_words:
                log["skipped"].append({"id": c["id"], "subfield": sf, "why": f"short body ({words} words)"})
                continue
            mp.write_text(md, encoding="utf-8")
            v = re.search(r"arxiv\.org/abs/" + re.escape(c["id"]) + r"(v\d+)", page)
            log["kept"].append({"id": c["id"], "subfield": sf, "version": v.group(1) if v else "",
                                "body_words": words})
            kept += 1
            print(f"  {sf}: {kept}/{per_subfield} ({c['id']})", file=sys.stderr)
    log["retrieved"] = time.strftime("%Y-%m-%d")
    (out / "download.json").write_text(json.dumps(log, indent=1) + "\n", encoding="utf-8")
    return log


# ------------------------------------------------------------------ measuring (same preparation on both sides)
CS_ABBREVIATIONS = ["Alg.", "Algs.", "Def.", "Defs.", "Thm.", "Thms.", "Lem.", "Cor.", "Prop.", "Sect.", "Secs.",
                    "Eqs.", "Ch.", "Obs.", "w.r.t.", "a.k.a.", "Corp.", "Ltd.", "Dr.", "Prof.", "Mr.", "Ms.", "St.",
                    "Jr.", "ca.", "esp.", "incl.", "max.", "min.", "avg.", "std.", "Vol.", "pp.", "e.g.,", "i.e.,"]


def cs_rules():
    """Sentence-split rules for CS text: the llm field pack's abbreviations plus CS_ABBREVIATIONS."""
    t = dict(packs.field("llm").raw["text"])
    t["abbreviations"] = sorted(set(t["abbreviations"]) | set(CS_ABBREVIATIONS))
    return split_rules(SimpleNamespace(raw={"field": "cs", "text": t}), {"entities": {}})


def measure_md(md: str, paper: str, rules=None) -> list[dict[str, Any]]:
    """Paragraph rows of one paper (real or synthetic) with CS preparation: generic name masking and
    cross-reference / URL masking (realism.mask_sentence xref=True); para_words = words in the paragraph."""
    rows = realism.measure_paper(md, rules or cs_rules(), realism.generic_names, paper, xref=True)
    return [r | {"para_words": r["words"]} for r in rows]


def _quant(xs: list[float]) -> dict[str, float]:
    """Median, quartiles, mean and the share of paragraphs above 0 (a median of 0 hides how often a measure
    occurs: most real paragraphs cite nothing, but a quarter to a half do)."""
    return {"median": round(realism._q(xs, 0.5), 3), "q1": round(realism._q(xs, 0.25), 3),
            "q3": round(realism._q(xs, 0.75), 3), "mean": round(sum(xs) / len(xs), 3),
            "nonzero": round(sum(1 for x in xs if x > 0) / len(xs), 3)}


def cliffs_delta(x: Sequence[float], y: Sequence[float]) -> float:
    """P(X > Y) - P(X < Y) for X from x, Y from y (synthetic vs real when x is synthetic)."""
    ys = sorted(y)
    gt = lt = 0
    for v in x:
        lt += len(ys) - bisect_right(ys, v)
        gt += bisect_left(ys, v)
    return (gt - lt) / (len(x) * len(ys))


def compare_rows(real: list[dict[str, Any]], synth: list[dict[str, Any]],
                 props: Sequence[str] = CS_PROPS) -> list[dict[str, Any]]:
    """One row per measure: KS D and Cliff's delta (synthetic vs real) first, real and synthetic median / IQR,
    KS p and Holm-corrected p over the measures."""
    res = []
    for k in props:
        x, y = [r[k] for r in real], [r[k] for r in synth]
        t = realism.ks_2samp(x, y)
        res.append({"measure": k, "ks_D": round(t["D"], 4), "cliffs_delta": round(cliffs_delta(y, x), 4),
                    "real": _quant(x), "synth": _quant(y), "p": t["p"], "test": f"KS ({t['method']})",
                    "n_real": len(x), "n_synth": len(y)})
    for r, p in zip(res, realism.holm([r["p"] for r in res]), strict=True):
        r["p_holm"] = p
    return res


def pack_rows(rows: list[dict[str, Any]], props: Sequence[str] = CS_PROPS) -> dict[str, Any]:
    """Column form of paragraph rows (numbers only, no text) for stats-cs.json."""
    papers = sorted({r["paper"] for r in rows})
    ix = {p: i for i, p in enumerate(papers)}
    return {"papers": papers, "paper": [ix[r["paper"]] for r in rows],
            **{k: [round(r[k], 3) for r in rows] for k in props}}


def unpack_rows(packed: Mapping[str, Any], props: Sequence[str] = CS_PROPS) -> list[dict[str, Any]]:
    return [{"paper": packed["papers"][p], **{k: packed[k][i] for k in props}} for i, p in enumerate(packed["paper"])]


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def run_measure(out: Path, data: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Measure the downloaded papers; write data/manifest-cs.json and data/stats-cs.json."""
    cand = json.loads((out / "candidates.json").read_text(encoding="utf-8"))
    log = json.loads((out / "download.json").read_text(encoding="utf-8"))
    by_id = {c["id"]: c for c in cand["candidates"]}
    rules = cs_rules()
    papers, rows_by = [], {sf: [] for sf in SUBFIELDS}
    for k in log["kept"]:
        c = by_id[k["id"]]
        md = (out / "cs" / f"{k['id']}.md").read_text(encoding="utf-8")
        rows = measure_md(md, k["id"], rules)
        rows_by[c["subfield"]] += rows
        papers.append({"id": k["id"], "version": k.get("version", ""), "subfield": c["subfield"],
                       "primary_category": c["primary"], "licence": c["licence"], "licence_url": c["licence_url"],
                       "title": c["title"], "created": c["created"], "url": f"https://arxiv.org/abs/{k['id']}",
                       "text_sha256": sha256_text(md), "paragraphs_measured": len(rows)})
    manifest = {"what": "Real CS papers of the realism check (arXiv, open licences). Texts are not in git: "
                        "rebuild with python -m paperbuilder.realsample download; text_sha256 is of the Markdown.",
                "made": log.get("retrieved", ""), "source": cand["source"],
                "licences_allowed": cand["licences_allowed"], "subfields": cand["subfields"],
                "preparation": "arXiv HTML -> Markdown (realsample.html_to_markdown); " + realism.METHOD
                               + " CS: generic name masking, cross-references and URLs -> [REF], math -> [MATH].",
                "stats": "stats-cs.json", "papers": papers}
    stats = {"what": "Paragraph measures of the real CS sample (numbers only), per subfield.",
             "measures": list(CS_PROPS),
             "subfields": {sf: {"papers": len({r["paper"] for r in rows}), "paragraphs": len(rows),
                                "summary": {k: _quant([r[k] for r in rows]) for k in CS_PROPS},
                                "rows": pack_rows(rows)} for sf, rows in rows_by.items() if rows}}
    data.mkdir(parents=True, exist_ok=True)
    (data / "manifest-cs.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (data / "stats-cs.json").write_text(json.dumps(stats, separators=(",", ":")) + "\n", encoding="utf-8")
    return manifest, stats


# ------------------------------------------------------------------ comparing a build
def synth_rows(papers_dir: Path) -> list[dict[str, Any]]:
    rules = cs_rules()
    rows: list[dict[str, Any]] = []
    for p in sorted(papers_dir.glob("*.md")):
        rows += measure_md(p.read_text(encoding="utf-8"), p.stem, rules)
    return rows


def compare_build(sample: Path, papers_dir: Path) -> dict[str, Any]:
    man = json.loads(sample.read_text(encoding="utf-8"))
    stats = json.loads((sample.parent / man.get("stats", "stats-cs.json")).read_text(encoding="utf-8"))
    synth = synth_rows(papers_dir)
    if not synth:
        raise SystemExit(f"no measurable paragraphs in {papers_dir}/*.md")
    out = {"sample": str(sample), "papers": str(papers_dir), "synth_papers": len({r["paper"] for r in synth}),
           "synth_paragraphs": len(synth), "preparation": man.get("preparation", ""),
           "note": "Paragraph-level tests treat paragraphs as independent; paragraphs of one paper are not, so KS "
                   "p-values are optimistic. Read the effect sizes first. Cliff's delta > 0: synthetic higher.",
           "subfields": {}}
    for sf, s in stats["subfields"].items():
        real = unpack_rows(s["rows"], stats["measures"])
        out["subfields"][sf] = {"real_papers": s["papers"], "real_paragraphs": s["paragraphs"],
                                "rows": compare_rows(real, synth, stats["measures"])}
    return out


def _fmt(q: Mapping[str, float]) -> str:
    return f"{q['median']:.2f} [{q['q1']:.2f}-{q['q3']:.2f}]"


def _p(p: float) -> str:
    return f"{p:.3g}" if p >= 1e-4 else "<1e-4"


def report_md(res: Mapping[str, Any]) -> str:
    lines = ["# Realism: synthetic papers vs real CS papers", "",
             f"Synthetic: {res['papers']} ({res['synth_papers']} papers, {res['synth_paragraphs']} paragraphs). "
             f"Real sample: {res['sample']}.", "", res["note"], "",
             "Median [IQR], mean, and the share of paragraphs above 0. D: Kolmogorov-Smirnov distance (0 same, 1 no "
             "overlap). delta: Cliff's delta, synthetic vs real. Citations count citation groups: \"[1, 2, 3]\" "
             "and \"(A, 2020; B, 2021)\" are one each.", ""]
    for sf, s in res["subfields"].items():
        lines += [f"## {sf} (real: {s['real_papers']} papers, {s['real_paragraphs']} paragraphs)", "",
                  "| measure | KS D | Cliff's delta | real median [IQR] | real mean | real >0 | synthetic median [IQR] "
                  "| synthetic mean | synthetic >0 | KS p | p (Holm) |",
                  "|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in s["rows"]:
            lines.append(f"| {r['measure']} | {r['ks_D']:.2f} | {r['cliffs_delta']:+.2f} | {_fmt(r['real'])} | "
                         f"{r['real']['mean']:.2f} | {100 * r['real']['nonzero']:.0f}% | {_fmt(r['synth'])} | "
                         f"{r['synth']['mean']:.2f} | {100 * r['synth']['nonzero']:.0f}% | {_p(r['p'])} | "
                         f"{_p(r['p_holm'])} |")
        lines.append("")
    return "\n".join(lines)


def run_compare(sample: Path, papers_dir: Path, out: Path | None = None) -> tuple[Path, Path]:
    res = compare_build(sample, papers_dir)
    out = out or papers_dir.parent / "realism"
    out.mkdir(parents=True, exist_ok=True)
    j, m = out / "realism-cs.json", out / "realism-cs.md"
    j.write_text(json.dumps(res, indent=1) + "\n", encoding="utf-8")
    m.write_text(report_md(res), encoding="utf-8")
    return j, m


def candidates_from_manifest(manifest: Path, out: Path) -> dict[str, Any]:
    """Write out/candidates.json holding exactly the manifest's papers, so `download` fetches the same sample
    again (the raw texts are not in git)."""
    m = json.loads(manifest.read_text(encoding="utf-8"))
    doc = {"source": m["source"], "licences_allowed": m["licences_allowed"], "subfields": m["subfields"],
           "from_manifest": str(manifest),
           "candidates": [{"id": p["id"], "subfield": p["subfield"], "primary": p["primary_category"],
                           "licence": p["licence"], "licence_url": p["licence_url"], "title": p["title"],
                           "created": p["created"], "text_sha256": p["text_sha256"]} for p in m["papers"]]}
    out.mkdir(parents=True, exist_ok=True)
    (out / "candidates.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return doc


def default_out() -> Path:
    """config.yaml's realism_dir when set, else runs/realism."""
    try:
        from paperbuilder import config
        s = config.read()
        if s.realism_dir is not None:
            return s.realism_dir
    except Exception:       # no config.yaml: the default folder
        pass
    return Path("runs/realism")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m paperbuilder.realsample")
    ap.add_argument("step", choices=["candidates", "from-manifest", "download", "measure"])
    ap.add_argument("--out", type=Path, default=None,
                    help="raw texts and logs, not in git (default: config.yaml realism_dir, else runs/realism)")
    ap.add_argument("--data", type=Path, default=Path("data/realism"), help="manifest and stats (in git)")
    a = ap.parse_args(argv)
    a.out = a.out or default_out()
    if a.step == "from-manifest":
        doc = candidates_from_manifest(a.data / "manifest-cs.json", a.out)
        print(f"{len(doc['candidates'])} papers from the manifest -> {a.out / 'candidates.json'}")
    elif a.step == "candidates":
        doc = run_candidates(a.out)
        print(summary_md(doc["licence_summary"]))
    elif a.step == "download":
        log = run_download(a.out)
        print(f"kept {len(log['kept'])}, skipped {len(log['skipped'])}")
    else:
        man, stats = run_measure(a.out, a.data)
        for sf, s in stats["subfields"].items():
            print(f"{sf}: {s['papers']} papers, {s['paragraphs']} paragraphs")


if __name__ == "__main__":
    main()
