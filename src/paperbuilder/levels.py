"""Did the paper state each fact at its planned level? Code only, after tagging (25 Nov 2026).

plan.py gives each planted fact a level (plain | paraphrased | spread) and each setup number one (table | text |
split | empty). The writer is asked for it in the brief; this module checks the written paper:

  plain        the tagger found the fact (a span)
  paraphrased  found, and no span holds the pack's relation words for it ("found a benefit of")
  spread       found in a section after its intro section, in a sentence without the subject's name, and the
               subject is named in the intro section (the reference itself is confirmed by a verifier call, not here)
  table        the value is in a table cell (PaperOrchestra's fact_check already checks it)
  text         the value is in a sentence and in no table (fact_check checks it too; repeated here for the rates)
  split        the value is in a table whose header has none of the item's words; the text names the item
  empty        a table row naming the entity shows plan.EMPTY_MARK

Input: paper.md, content_plan.json, the number rows (numbers.json), the tagger's spans (offsets in
normalize_paper(md).text, as in tagged.json), the world and the field. Output: one record per fact or number with
{level, ok, why}; rates() sums them per level.
"""
from __future__ import annotations

import re
from typing import Any

from paperbuilder import plan as plan_
from paperbuilder.packs import Field
from paperbuilder.text import all_names, normalize_paper

WORD = re.compile(r"[a-z][a-z\-]{3,}")


def names(w: dict[str, Any], f: Field, eid: str) -> list[str]:
    """Ways a paper names the entity: label, alt names, the pack's name variants, the label without "the"."""
    out = set(all_names(w, f, eid)) | {re.sub(r"^the\s+", "", w["entities"][eid]["label"])}
    return sorted((x for x in out if x), key=len, reverse=True)


def _named(text: str, ns: list[str]) -> bool:
    low = text.lower()
    return any(re.search(r"(?<!\w)" + re.escape(n.lower()) + r"(?!\w)", low) for n in ns)


def sections(md: str) -> list[tuple[int, str]]:
    """(offset, heading) of every level-2/3 heading, in order; a level-3 heading as "Parent > Child"."""
    out, parent = [], ""
    for m in re.finditer(r"^(#{2,3})\s+(.+)$", md, re.M):
        title = re.sub(r"^\s*(\d+(\.\d+)*\.?)\s*", "", m.group(2)).strip()
        if len(m.group(1)) == 2:
            parent = title
            out.append((m.start(), title))
        else:
            out.append((m.start(), f"{parent} > {title}"))
    return out


def section_at(secs: list[tuple[int, str]], offset: int) -> str:
    cur = ""
    for o, t in secs:
        if o > offset:
            break
        cur = t
    return cur


def _same_section(a: str, b: str) -> bool:
    norm = lambda s: re.sub(r"[^a-z ]", "", s.lower()).strip()  # noqa: E731
    return bool(a and b) and (norm(a) == norm(b) or norm(a).startswith(norm(b)) or norm(b).startswith(norm(a)))


def _raw(md: str, spans: list[list[int]]) -> list[tuple[int, int]]:
    back = normalize_paper(md).back
    return [(back[a], back[b - 1] + 1) for a, b in spans]


def fact_checks(md: str, cp: dict[str, Any], spans: dict[str, list[list[int]]], w: dict[str, Any],
                f: Field) -> list[dict[str, Any]]:
    secs = sections(md)
    order = [t for _, t in secs]
    out = []
    for x in cp["placement"]:
        lv = x.get("level")
        if not lv:
            continue
        s, r, o = x["fact"]
        fid = f"{s}-{r}-{o}"
        raw = _raw(md, spans.get(fid, []))
        rec = {"fact": fid, "level": lv, "ok": False, "why": ""}
        if not raw:
            rec["why"] = "not found by the tagger"
        elif lv == "plain":
            rec["ok"] = True
        elif lv == "paraphrased":
            words = f.rel_words(r).lower()
            hit = [md[a:b] for a, b in raw if words in md[a:b].lower()]
            rec["ok"], rec["why"] = not hit, (f"uses the relation words {words!r}" if hit else "")
        else:   # spread
            intro = x.get("intro_section", "")
            ns = names(w, f, s)
            intro_text = "".join(md[o_:(secs[i + 1][0] if i + 1 < len(secs) else len(md))]
                                 for i, (o_, t) in enumerate(secs) if _same_section(t, intro))
            later = [(a, b) for a, b in raw if _after(order, section_at(secs, a), intro)]
            unnamed = [(a, b) for a, b in later if not _named(md[a:b], ns)]
            if not _named(intro_text, ns):
                rec["why"] = f"subject not named in its intro section {intro!r}"
            elif not later:
                rec["why"] = "finding not stated after the intro section"
            elif not unnamed:
                rec["why"] = "every later statement names the subject"
            else:
                rec["ok"] = True
        out.append(rec)
    return out


def _after(order: list[str], sec: str, intro: str) -> bool:
    i = next((k for k, t in enumerate(order) if _same_section(t, sec)), None)
    j = next((k for k, t in enumerate(order) if _same_section(t, intro)), None)
    return i is not None and j is not None and i > j


def _tables(md: str) -> list[tuple[str, list[str]]]:
    """(header line, body lines) of every Markdown table."""
    out, cur = [], None
    for line in md.splitlines():
        s = line.strip()
        if s.startswith("|"):
            if cur is None:
                cur = (s, [])
                out.append(cur)
            elif not set(s) <= set("|-: "):
                cur[1].append(s)
        else:
            cur = None
    return out


def _has_value(line: str, value: str) -> bool:
    return re.search(r"(?<![\w.])" + re.escape(value) + r"(?![\w])", line) is not None


def number_checks(md: str, rows: list[dict[str, Any]], w: dict[str, Any], f: Field) -> list[dict[str, Any]]:
    tables = _tables(md)
    prose = "\n".join(ln for ln in md.splitlines() if not ln.strip().startswith(("|", "#")))
    out = []
    for r in rows:
        lv = r.get("level")
        if not lv:
            continue
        rec = {"row": r["id"], "level": lv, "ok": False, "why": ""}
        ent = r["about"].get("entity")
        in_tab = [(h, ln) for h, body in tables for ln in body if _has_value(ln, r["value"])]
        if lv == "table":
            rec["ok"] = bool(in_tab)
        elif lv == "text":
            rec["ok"] = _has_value(prose, r["value"]) and not in_tab
            rec["why"] = "" if rec["ok"] else ("also in a table" if in_tab else "not in a sentence")
        elif lv == "split":
            item = r["label"].split(":", 1)[-1]
            words = set(WORD.findall(re.sub(r"\(.*?\)", "", item.lower()))) - {"with", "from", "each", "this"}
            terse = [h for h, _ in in_tab if not any(wd in h.lower() for wd in words)]
            explained = any(wd in prose.lower() for wd in words)
            rec["ok"] = bool(terse) and explained
            rec["why"] = "" if rec["ok"] else ("header names the item" if in_tab and not terse else
                                               "value not in a table" if not in_tab else "item not named in text")
        elif lv == "empty":
            ns = names(w, f, ent) if ent else []
            rec["ok"] = any(_has_value(ln, plan_.EMPTY_MARK) and _named(ln, ns) for _, body in tables for ln in body)
            rec["why"] = "" if rec["ok"] else f"no table row of the entity shows {plan_.EMPTY_MARK}"
        out.append(rec)
    return out


def rates(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per level: how many were planned, how many were realised, and the share."""
    out: dict[str, dict[str, Any]] = {}
    for r in records:
        d = out.setdefault(r["level"], {"planned": 0, "ok": 0})
        d["planned"] += 1
        d["ok"] += bool(r["ok"])
    for d in out.values():
        d["rate"] = round(d["ok"] / d["planned"], 3) if d["planned"] else None
    return out
