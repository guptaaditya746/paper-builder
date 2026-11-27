"""Real CS sample for the realism check: licences, OAI parsing, selection, HTML -> Markdown, CS masking, comparison.
No network."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from paperbuilder import realism, realsample as rs


# ------------------------------------------------------------------ licences
@pytest.mark.parametrize("url,name,ok", [
    ("http://creativecommons.org/licenses/by/4.0/", "CC BY", True),
    ("http://creativecommons.org/licenses/by-sa/4.0/", "CC BY-SA", True),
    ("http://creativecommons.org/publicdomain/zero/1.0/", "CC0", True),
    ("http://creativecommons.org/licenses/by/3.0/", "CC BY", True),
    ("http://creativecommons.org/licenses/by-nc-sa/4.0/", "CC BY-NC-SA", False),
    ("http://creativecommons.org/licenses/by-nc-nd/4.0/", "CC BY-NC-ND", False),
    ("http://arxiv.org/licenses/nonexclusive-distrib/1.0/", "arXiv non-exclusive", False),
    ("", "missing", False),
    (None, "missing", False),
    ("https://example.org/my-licence", "other: https://example.org/my-licence", False),
])
def test_licence_class(url, name, ok) -> None:
    assert rs.licence_class(url) == name
    assert rs.licence_ok(url) is ok


OAI_PAGE = """<?xml version="1.0" encoding="UTF-8"?>
<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><ListRecords>
<record><header><identifier>oai:arXiv.org:2607.00001</identifier></header><metadata>
<arXiv xmlns="http://arxiv.org/OAI/arXiv/"><id>2607.00001</id><created>2026-07-02</created>
<title>Fast   Paging for
 Tiered Memory</title><categories>cs.OS cs.DC</categories>
<license>http://creativecommons.org/licenses/by/4.0/</license>
<abstract>We implement and evaluate a pager.</abstract></arXiv></metadata></record>
<record><header><identifier>oai:arXiv.org:2607.00002</identifier></header><metadata>
<arXiv xmlns="http://arxiv.org/OAI/arXiv/"><id>2607.00002</id><created>2026-07-03</created>
<title>A Survey of Schedulers</title><categories>cs.DC</categories>
<license>http://creativecommons.org/licenses/by/4.0/</license><abstract>We review.</abstract></arXiv></metadata></record>
<record><header><identifier>oai:arXiv.org:2607.00003</identifier></header><metadata>
<arXiv xmlns="http://arxiv.org/OAI/arXiv/"><id>2607.00003</id><created>2026-07-04</created>
<title>Closed Paper</title><categories>cs.OS</categories>
<license>http://arxiv.org/licenses/nonexclusive-distrib/1.0/</license><abstract>We measure.</abstract></arXiv>
</metadata></record>
<record><header><identifier>oai:arXiv.org:2607.00004</identifier></header><metadata>
<arXiv xmlns="http://arxiv.org/OAI/arXiv/"><id>2607.00004</id><created>2026-07-05</created>
<title>A Theory of Locks</title><categories>cs.DC</categories>
<license>http://creativecommons.org/licenses/by-sa/4.0/</license><abstract>We prove a bound.</abstract></arXiv>
</metadata></record>
<resumptionToken cursor="0">tok123</resumptionToken>
</ListRecords></OAI-PMH>"""


def test_parse_oai_and_select() -> None:
    recs, tok = rs.parse_oai(OAI_PAGE)
    assert tok == "tok123"
    assert [r["id"] for r in recs] == ["2607.00001", "2607.00002", "2607.00003", "2607.00004"]
    assert recs[0]["title"] == "Fast Paging for Tiered Memory"
    assert recs[0]["primary"] == "cs.OS" and recs[0]["licence"] == "CC BY"
    sel = rs.select(recs, "systems", n=1, reserve=5)
    # survey and non-exclusive dropped; the paper with an experiment cue comes before the newer theory paper
    assert [(r["id"], r["role"]) for r in sel] == [("2607.00001", "sample"), ("2607.00004", "reserve")]
    assert "abstract" not in sel[0]
    summary = rs.licence_summary(recs, sel)["systems"]
    assert summary["harvested"] == {"CC BY": 2, "arXiv non-exclusive": 1, "CC BY-SA": 1}
    assert summary["unclear_chosen"] == 0


def test_harvest_follows_resumption_tokens() -> None:
    last = OAI_PAGE.replace('<resumptionToken cursor="0">tok123</resumptionToken>', "<resumptionToken/>")
    pages = iter([(200, OAI_PAGE), (200, last)])
    urls: list[str] = []

    def fetch(url: str) -> tuple[int, str]:
        urls.append(url)
        return next(pages)
    assert len(rs.harvest("cs.OS", fetch)) == 8
    assert "set=cs%3Acs%3AOS" in urls[0] and "resumptionToken=tok123" in urls[1]


# ------------------------------------------------------------------ HTML -> Markdown
HTML = """<html><head><title>x</title><script>var a = 1;</script></head><body>
<nav class="ltx_TOC">Contents 1 Intro</nav>
<header class="ltx_page_header">arXiv header</header>
<article class="ltx_document">
<h1 class="ltx_title ltx_title_document">Fast Paging for Tiered Memory</h1>
<div class="ltx_authors"><span class="ltx_creator">Ann Author, Some University</span></div>
<div class="ltx_abstract"><h6 class="ltx_title ltx_title_abstract">Abstract</h6>
<p class="ltx_p">We present a pager.</p></div>
<section class="ltx_section"><h2 class="ltx_title ltx_title_section"><span class="ltx_tag">1 </span>Introduction</h2>
<div class="ltx_para"><p class="ltx_p">Tiered memory is common&nbsp;<cite class="ltx_cite">[<a>12</a>]</cite>.
Each page of size <math alttext="4" class="ltx_Math">4</math> KB costs <math alttext="O(n\\log n)">...</math>
time<span class="ltx_note ltx_role_footnote"><sup>1</sup><span class="ltx_note_content">A footnote.</span></span>,
as Figure&nbsp;<a class="ltx_ref">3</a> shows.</p>
<table class="ltx_equation"><tr><td><math alttext="x=y" display="block">x=y</math></td></tr></table>
<p class="ltx_p">where x is a page.</p>
<ul class="ltx_itemize"><li class="ltx_item"><div class="ltx_para"><p class="ltx_p">first point</p></div></li></ul>
</div>
<figure class="ltx_figure"><figcaption>Figure 3: Throughput.</figcaption></figure>
<figure class="ltx_table"><table class="ltx_tabular"><tr><td>1</td></tr></table></figure>
<section class="ltx_paragraph"><h4 class="ltx_title ltx_title_paragraph">Setup.</h4>
<div class="ltx_para"><p class="ltx_p">We use 8 cores.</p></div></section>
</section>
<section class="ltx_bibliography"><h2 class="ltx_title ltx_title_bibliography">References</h2>
<ul class="ltx_biblist"><li class="ltx_bibitem">[12] A. Ref. 2020.</li></ul></section>
<section class="ltx_appendix"><h2 class="ltx_title ltx_title_appendix">Appendix A Proofs</h2>
<div class="ltx_para"><p class="ltx_p">Proof text.</p></div></section>
</article><footer class="ltx_page_footer">Generated by LaTeXML</footer></body></html>"""


def test_html_to_markdown() -> None:
    md = rs.html_to_markdown(HTML)
    assert md.splitlines()[0] == "# Fast Paging for Tiered Memory"
    assert "## Abstract\n\nWe present a pager." in md
    assert "## 1 Introduction" in md
    para = ("Tiered memory is common [12]. Each page of size 4 KB costs [MATH] time, as Figure 3 shows. [MATH] "
            "where x is a page.")
    assert para in md
    assert "- first point" in md
    assert "We use 8 cores." in md and "Setup." not in md
    for gone in ("footnote", "Throughput", "References", "A. Ref", "Proof text", "Ann Author", "LaTeXML",
                 "arXiv header", "var a", "Contents"):
        assert gone not in md, gone


# ------------------------------------------------------------------ CS masking and measuring
def test_xref_masking_only_with_xref() -> None:
    s = "As Figure 3 and Sec. 4.2 show, our cache cuts latency by 35% on 8 cores (code: https://x.org/a1)."
    cs = realism.mask_sentence(s, realism.generic_names, xref=True)
    assert cs.numbers == 2 and cs.text.count("[REF]") == 3
    old = realism.mask_sentence(s, realism.generic_names)
    assert old.numbers > cs.numbers


@pytest.mark.parametrize("s,n", [
    ("Prior bounds [CLRS09, AKS04] are loose.", 1),
    ("This follows from [12, Thm. 3] directly.", 1),
    ("Several systems [3–5] do this.", 1),
    ("Spanners [Bodwin et al., SODA 2018] help, and Smith [2009a] agrees.", 2),
])
def test_cs_citation_styles(s: str, n: int) -> None:
    assert realism.mask_sentence(s, realism.generic_names, xref=True).cites == n


PAPER = """# A Paper

## Abstract

This abstract has many words but it is skipped because abstracts are not body paragraphs at all, so it never counts
toward any of the measures that we compute here for the test.

## 1 Introduction

Caches matter for latency [3]. Our design may reduce misses by 20% on 4 servers, as Figure 2 shows. We evaluate it on
two traces and three machines, and we find that it generally helps when the working set is large relative to memory.

## References

[3] A. B. Cache. 2020.
"""


def test_measure_md_rows() -> None:
    rows = rs.measure_md(PAPER, "p1")
    assert len(rows) == 1
    r = rows[0]
    assert r["paper"] == "p1" and r["sentences"] == 3
    assert r["para_words"] == r["words"]
    assert r["cites"] == pytest.approx(100 / r["words"])
    assert r["numbers"] == pytest.approx(200 / r["words"])       # 20, 4; "Figure 2" is a cross-reference
    assert r["hedges"] == pytest.approx(200 / r["words"])        # may, generally


def test_cliffs_delta() -> None:
    assert rs.cliffs_delta([5, 6], [1, 2]) == 1.0
    assert rs.cliffs_delta([1, 2], [5, 6]) == -1.0
    assert rs.cliffs_delta([1, 2], [1, 2]) == 0.0


def test_pack_roundtrip() -> None:
    rows = [{"paper": "b", **{k: 1.0 for k in rs.CS_PROPS}}, {"paper": "a", **{k: 2.12345 for k in rs.CS_PROPS}}]
    back = rs.unpack_rows(rs.pack_rows(rows))
    assert [r["paper"] for r in back] == ["b", "a"]
    assert back[1]["sent_len"] == 2.123


def test_compare_build(tmp_path: Path) -> None:
    real = [{"paper": f"r{i % 5}", "sent_len": 20 + i % 7, "hedges": i % 3, "cites": 2.0, "numbers": 1.0 + i % 2,
             "para_words": 100 + i} for i in range(60)]
    stats = {"measures": list(rs.CS_PROPS), "subfields": {"systems": {"papers": 5, "paragraphs": 60,
                                                                      "rows": rs.pack_rows(real)}}}
    (tmp_path / "stats-cs.json").write_text(json.dumps(stats))
    (tmp_path / "manifest-cs.json").write_text(json.dumps({"stats": "stats-cs.json", "papers": []}))
    papers = tmp_path / "build" / "papers"
    papers.mkdir(parents=True)
    (papers / "P1.md").write_text(PAPER)
    j, m = rs.run_compare(tmp_path / "manifest-cs.json", papers)
    res = json.loads(j.read_text())
    rows = res["subfields"]["systems"]["rows"]
    assert [r["measure"] for r in rows] == list(rs.CS_PROPS)
    cites = rows[2]
    assert cites["real"]["median"] == 2.0 and cites["n_synth"] == 1
    assert all(r["p_holm"] >= r["p"] for r in rows)
    text = m.read_text()
    assert "## systems" in text and "| measure | KS D | Cliff's delta |" in text
    assert j.parent == tmp_path / "build" / "realism"


def test_cli_realism_command(tmp_path: Path) -> None:
    from paperbuilder import cli
    real = [{"paper": "r", **{k: 1.0 + i for k in rs.CS_PROPS}} for i in range(10)]
    stats = {"measures": list(rs.CS_PROPS), "subfields": {"hci": {"papers": 1, "paragraphs": 10,
                                                                  "rows": rs.pack_rows(real)}}}
    (tmp_path / "stats-cs.json").write_text(json.dumps(stats))
    (tmp_path / "manifest-cs.json").write_text(json.dumps({"stats": "stats-cs.json"}))
    (tmp_path / "papers").mkdir()
    (tmp_path / "papers" / "P1.md").write_text(PAPER)
    out = tmp_path / "out"
    assert cli.main(["realism", "--sample", str(tmp_path / "manifest-cs.json"), "--papers",
                     str(tmp_path / "papers"), "--out", str(out)]) == 0
    assert (out / "realism-cs.md").exists() and (out / "realism-cs.json").exists()


def test_summary_is_skipped_only_before_the_body():
    from paperbuilder import realism
    body = " ".join(["word"] * 30) + "."
    md = f"# Title\n\n## Summary\n\nFirst {body}\n\n## Introduction\n\nSecond {body}\n\n## Summary\n\nThird {body}\n"
    got = [t.split()[0] for _, t in realism.body_paragraphs(md, 100)]
    assert got == ["Second", "Third"]
