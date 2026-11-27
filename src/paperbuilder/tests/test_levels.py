"""levels.py: was each fact and number written at its planned level? (no model calls)"""
from __future__ import annotations

from paperbuilder import levels, packs
from paperbuilder.text import normalize_paper

W = {"entities": {"TR1": {"kind": "trial", "label": "the ZIMOR-3 trial", "alt": ["ZIMOR-3"]},
                  "TR2": {"kind": "trial", "label": "the BRUMON-6 trial", "alt": ["BRUMON-6"]},
                  "T1": {"kind": "treatment", "label": "lifostinib", "alt": []}}}
MD = """# A review

## Introduction

The ZIMOR-3 trial enrolled adults with diabetes over two years. BRUMON-6 found a benefit of lifostinib.

## Results

This trial showed that lifostinib lowered the risk of the main outcome.

| Trial | n | Sites |
|---|---|---|
| ZIMOR-3 | 210 | NR |
| BRUMON-6 | 770 | 223 |

NR = not reported. The second column gives the number of patients randomised. Follow-up was 48 weeks.
"""


def _span(md: str, sentence: str) -> list[int]:
    t = normalize_paper(md).text
    a = t.index(sentence)
    return [a, a + len(sentence)]


def test_fact_levels() -> None:
    f = packs.field("medicine")
    cp = {"placement": [
        {"fact": ["TR1", "finds_benefit", "T1"], "level": "spread", "section": "Results", "intro_section": "Introduction"},
        {"fact": ["TR2", "finds_benefit", "T1"], "level": "paraphrased", "section": "Introduction"},
        {"fact": ["TR2", "finds_no_effect", "T1"], "level": "plain", "section": "Results"}]}
    spans = {"TR1-finds_benefit-T1": [_span(MD, "This trial showed that lifostinib lowered the risk of the main outcome.")],
             "TR2-finds_benefit-T1": [_span(MD, "BRUMON-6 found a benefit of lifostinib.")]}
    got = {r["fact"]: r for r in levels.fact_checks(MD, cp, spans, W, f)}
    assert got["TR1-finds_benefit-T1"]["ok"]                       # named in the intro, finding later by reference
    assert not got["TR2-finds_benefit-T1"]["ok"]                   # the pack's relation words: not paraphrased
    assert "relation words" in got["TR2-finds_benefit-T1"]["why"]
    assert got["TR2-finds_no_effect-T1"]["why"] == "not found by the tagger"


def test_number_levels() -> None:
    rows = [{"id": "a", "label": "the ZIMOR-3 trial: patients randomised (n)", "value": "210", "level": "split",
             "about": {"entity": "TR1", "attr": "patients"}},
            {"id": "b", "label": "the ZIMOR-3 trial: recruiting sites", "value": "NR", "level": "empty",
             "about": {"entity": "TR1", "attr": "sites", "empty": True}},
            {"id": "c", "label": "the ZIMOR-3 trial: follow-up", "value": "48", "level": "text",
             "about": {"entity": "TR1", "attr": "follow_up_weeks"}},
            {"id": "d", "label": "the BRUMON-6 trial: recruiting sites", "value": "223", "level": "text",
             "about": {"entity": "TR2", "attr": "sites"}}]
    got = {r["row"]: r for r in levels.number_checks(MD, rows, W, packs.field("medicine"))}
    assert got["a"]["ok"] and got["b"]["ok"] and got["c"]["ok"]
    assert got["d"]["why"] == "also in a table"
    assert levels.rates(list(got.values()))["text"] == {"planned": 2, "ok": 1, "rate": 0.5}
