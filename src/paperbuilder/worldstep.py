"""World step: solution.json + the input -> world.json (docs/format.md, rules 1-6).

What it adds to the solution, all by code and from the seed alone (random.Random with string seeds):
- Names. Every entity without a name gets an invented one fitting its kind, from the name pools in
  schemas/<base>.names.yaml (documented at its top), else a generic "<Word> <kind>". Solver-made entities also get
  invented values for their missing fields (a condition's cores, a workload's read_share), drawn before the name so
  a name like "16-core server" matches its fields. Values a question filters on (about: {workload: {read_share:
  0.9}}) are never invented for other entities, so no extra result starts to match. Aliases are abbreviations or
  short forms (AdaptiveCache -> AC, CDN edge trace -> CDN trace). No two names or aliases are equal, ignoring case,
  spaces, hyphens and underscores; user-given names come first and are never changed.
- Papers. Every study gets its own paper (year = the study's year, venue from the study's paper constraint or the
  pool). So a paper holds one study, evidence-level answers (e.g. the two studies of a best question) are always in
  different papers, and a paper holds at most one study per question. A question's papers are the papers of every
  study with a result for it (a solver result may serve two questions; then the paper is shared), plus papers
  without studies up to its papers_per_question, with years inside defaults.years; a later step fills those with
  distractors. Papers without studies are never shared. Venues named in a paper constraint or in a question's
  about.paper are kept for the papers that must have them, so no other study starts to match such a question.
- Citations. Papers are ordered by (year, id); a paper cites only papers before it in that order (earlier or same
  year, no cycles), defaults.citations.per_paper of them (capped by what exists), preferring papers of the same
  question. Most citations of a paper with results point at one of its results; of those, a share
  defaults.citations.disagreeing_share disagree, the rest agree; the others are neutral. A conflict question with
  answer.cited: true makes the later of its two papers cite the earlier one, disagreeing with its result (an
  evidence fact of the question); with cited: false the two papers do not cite each other.
- Setup facts: one per field value of every entity except measures (role background, or evidence for a question
  whose about or against picks that entity by this field).

The finished world is checked: formats.validate, formats.recheck and rule_errors must all be empty, else build
raises ValueError.
"""
from __future__ import annotations

import json
import math
import random
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from paperbuilder import facts as F
from paperbuilder import formats, lint
from paperbuilder.names import Namer
from paperbuilder.ops import same_number
from paperbuilder.schema import SCHEMAS, Field, read_yaml
from paperbuilder.text import norm

FORMAT = "paperbuilder.world/1"
RESULT_POINTER_SHARE = 0.7      # share of citations of a paper with results that point at one of its results
SAME_QUESTION_WEIGHT = 3.0      # a paper of the same question is this much likelier to be cited
NAME_TRIES = 60
SLOT = re.compile(r"\{([^{}]+)\}")

GENERIC: dict[str, Any] = {
    "kind_patterns": [{"label": "{W} {kind}", "alt": ["{W}"]}],
    "venues": ["{W} Conference", "Symposium on {W} Systems", "{W} Workshop", "Journal of {W} Computing",
               "International Conference on {W} Engineering", "{W} Systems Letters"],
    "initials": list("ABCDEFGHJKLMNPRSTVWZ"),
    "titles": ["{subject}: An Evaluation of {topic}", "Measuring {measure} in {topic}", "An Empirical Study of {topic}",
               "Revisiting {topic}", "{subject} in Practice", "Towards Better {measure} in {topic}"],
}


# ------------------------------------------------------------------ names
def name_key(name: str) -> str:
    """Names that differ only in case, spaces, hyphens or underscores clash."""
    return re.sub(r"[\s\-_]+", "", norm(str(name)))


def initials(name: str) -> str | None:
    """AdaptiveCache -> AC, SegLRU -> SLRU; None for a name with spaces or fewer than two CamelCase parts."""
    if not re.fullmatch(r"[A-Za-z0-9]+", name):
        return None
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)
    if len(parts) < 2 or "".join(parts) != name:
        return None
    return "".join(p if p.isupper() or p.isdigit() else p[0].upper() for p in parts)


def load_pools(base: str | None) -> dict[str, Any]:
    """The name pools of a ready-made schema, or {} (generic names) when it has none."""
    if not base:
        return {}
    p = SCHEMAS / f"{base}.names.yaml"
    return (read_yaml(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}


def _fmt(v: Any) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _item(x: Any) -> dict[str, str]:
    return {"name": str(x["name"]), "short": str(x.get("short", x["name"]))} if isinstance(x, dict) \
        else {"name": str(x), "short": str(x)}


class Registry:
    """Taken names and aliases: key -> owner entity id."""

    def __init__(self) -> None:
        self.taken: dict[str, str] = {}

    def free(self, name: str | None) -> bool:
        return bool(name) and bool(name_key(name)) and name_key(name) not in self.taken

    def take(self, name: str, owner: str) -> None:
        self.taken[name_key(name)] = owner


class Naming:
    def __init__(self, pools: dict[str, Any], namer: Namer, rng: random.Random, reg: Registry) -> None:
        self.pools, self.namer, self.rng, self.reg = pools, namer, rng, reg
        self.used_parts: dict[tuple[str, str], set[str]] = {}

    def _fill(self, pattern: str, kind: str, fields: dict[str, Any], picks: dict[str, Any],
              parts: dict[str, list[Any]]) -> str | None:
        bad = False

        def one(m: re.Match) -> str:
            nonlocal bad
            slot = m.group(1)
            if slot == "W":
                picks.setdefault("W", self.namer.word())
                return picks["W"]
            if slot == "kind":
                return kind
            if slot.startswith("f:"):
                v = fields.get(slot[2:])
                bad = bad or v is None
                return _fmt(v)
            part, _, attr = slot.partition(".")
            if part not in parts or not parts[part]:
                bad = True
                return ""
            if part not in picks:
                items = [_item(x) for x in parts[part]]
                used = self.used_parts.get((kind, part), set())
                fresh = [x for x in items if x["name"] not in used]
                picks[part] = self.rng.choice(fresh or items)
            return picks[part]["short" if attr == "short" else "name"]
        out = re.sub(r"\s+", " ", SLOT.sub(one, pattern)).strip()
        return None if bad or not out else out

    def invent(self, eid: str, kind: str, fields: dict[str, Any]) -> tuple[str, list[str]]:
        spec = (self.pools.get("kinds") or {}).get(kind) or {}
        parts = spec.get("parts") or {}
        for attempt in range(NAME_TRIES):
            pats = [p for p in spec.get("patterns") or [] if all(f in fields for f in p.get("needs") or [])]
            if attempt >= NAME_TRIES // 2 or not pats:
                pats = GENERIC["kind_patterns"]
            p = self.rng.choice(pats)
            picks: dict[str, Any] = {}
            label = self._fill(p["label"], kind, fields, picks, parts)
            if label is None or not self.reg.free(label):
                continue
            self.reg.take(label, eid)
            for part, x in picks.items():
                if part != "W":
                    self.used_parts.setdefault((kind, part), set()).add(x["name"])
            aliases = []
            for a in p.get("alt") or []:
                a = initials(label) if a == "@initials" else self._fill(a, kind, fields, picks, parts)
                if a and self.reg.free(a):
                    self.reg.take(a, eid)
                    aliases.append(a)
            return label, aliases
        raise ValueError(f"could not find a free name for {eid} after {NAME_TRIES} tries")


def entity_namer(world: dict[str, Any], data: dict[str, Any], seed: int, purpose: str):
    """Naming for entities a later step adds to a finished world (e.g. distractors): the same pools, patterns and
    clash rules as the world step, with every name and alias already in the world (and the input) taken.
    Returns invent(eid, kind, fields) -> (name, aliases); each call takes its names."""
    base = data["schema"].get("base") if isinstance(data["schema"], dict) else data["schema"]
    pools = load_pools(base)
    reg = Registry()
    given: set[str] = set()
    for eid, e in world["entities"].items():
        for n in [e["name"], *e["aliases"]]:
            reg.take(n, eid)
            given.add(n)
    _, ctx = lint.check(data)
    for k, named in (ctx.schema.entities if ctx.schema else {}).items():
        for n in named:
            if reg.free(n):
                reg.take(n, f"input:{n}")
            given.add(n)
    dataset = str(data["dataset"])
    namer = Namer(seed, SimpleNamespace(name=f"world:{dataset}:{purpose}", raw={"names": sorted(given), "pools": pools}))
    return Naming(pools, namer, random.Random(f"{seed}:{dataset}:{purpose}"), reg).invent


# ------------------------------------------------------------------ fields
def invent_value(f: Field, pool: list[Any] | None, avoid: set[str], rng: random.Random,
                 years: tuple[int, int]) -> Any:
    lo, hi = f.range if f.range else (None, None)

    def inside(v: Any) -> bool:
        return lo is None or (isinstance(v, (int, float)) and lo <= v <= hi)
    for _ in range(20):
        if pool:
            opts = [v for v in pool if inside(v) and str(v) not in avoid]
            if not opts:
                return None
            return rng.choice(opts)
        if f.type == "choice":
            opts = [c for c in f.choices if str(c) not in avoid]
            return rng.choice(opts) if opts else None
        if f.type == "year":
            a, b = (int(lo), int(hi)) if lo is not None else years
            v: Any = rng.randint(a, b)
        elif f.type == "fraction":
            v = round(rng.uniform(max(lo or 0, 0.05), min(hi if hi is not None else 1, 0.95)), 2)
        elif f.type in ("count", "number"):
            a = max(lo if lo is not None else 1, 1)
            b = hi if hi is not None and math.isfinite(hi) else a * 1000
            if b <= a:
                b = a + 1
            x = math.exp(rng.uniform(math.log(a), math.log(b)))
            d = max(0, 2 - math.floor(math.log10(x)))
            v = int(round(x, -max(0, math.floor(math.log10(x)) - 1))) if f.type == "count" else round(x, d)
            if not inside(v):
                continue
        else:
            return None          # text and ref fields are only invented from a pool
        if str(v) not in avoid:
            return v
    return None


def filters(data: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """(question id, kind, {field: value}) for every about / against that picks entities by field values."""
    out = []
    for q in data["questions"]:
        sides = [q.get("about") or {}, (q.get("answer") or {}).get("against") or {}]
        for side in sides:
            for k, v in side.items():
                if isinstance(v, dict) and v and not set(v) <= {"all", "any"} and k not in ("study", "paper"):
                    out.append((str(q["id"]), k, v))
    return out


# ------------------------------------------------------------------ helpers
def field_json(f: Field) -> dict[str, Any]:
    d: dict[str, Any] = {"type": f.type}
    if f.range and all(math.isfinite(x) for x in f.range):
        d["range"] = list(f.range)
    if f.choices:
        d["choices"] = list(f.choices)
    if f.ref:
        d["ref"] = f.ref
    return d


def weighted_sample(rng: random.Random, items: list[str], weights: list[float], k: int) -> list[str]:
    items, weights, out = list(items), list(weights), []
    for _ in range(min(k, len(items))):
        i = rng.choices(range(len(items)), weights)[0]
        out.append(items.pop(i))
        weights.pop(i)
    return out


def _papers_per_question(q: dict[str, Any], defaults: dict[str, Any]) -> int:
    return int(q.get("papers_per_question", defaults.get("papers_per_question", 4)))


# ------------------------------------------------------------------ build
def build(solution: dict[str, Any], data: dict[str, Any], seed: int) -> dict[str, Any]:
    problems, ctx = lint.check(data)
    errors = [str(p) for p in problems if p.level == "error"]
    if errors:
        raise ValueError("the input does not pass lint:\n" + "\n".join(errors))
    sch = ctx.schema
    mk = sch.measure_kind
    defaults = ctx.defaults
    years = tuple(defaults["years"])
    cit = {"per_paper": [3, 8], "disagreeing_share": 0.2} | (defaults.get("citations") or {})
    base = data["schema"].get("base") if isinstance(data["schema"], dict) else data["schema"]
    pools = load_pools(base)
    dataset = str(data["dataset"])
    R = lambda purpose: random.Random(f"{seed}:{dataset}:{purpose}")  # noqa: E731
    qs = data["questions"]
    qids = [str(q["id"]) for q in qs]
    qby = {str(q["id"]): q for q in qs}

    # ---- entities: fields, names, aliases
    ents: dict[str, dict[str, Any]] = {}
    for eid, e in solution["entities"].items():
        ents[eid] = {"id": eid, "kind": e["kind"], "name": e["name"], "aliases": [], "fields": dict(e["fields"]),
                     "new": bool(e["new"])}
    flt = filters(data)
    avoid: dict[tuple[str, str], set[str]] = {}
    for _, k, v in flt:
        for fname, fv in v.items():
            avoid.setdefault((k, fname), set()).add(str(fv))
    rng = R("fields")
    for eid, e in ents.items():
        if not e["new"] or e["kind"] == mk:
            continue
        for fname, f in sch.kinds.get(e["kind"], {}).items():
            if fname in e["fields"] or f.type == "ref":
                continue
            pool = ((pools.get("fields") or {}).get(e["kind"]) or {}).get(fname)
            v = invent_value(f, pool, avoid.get((e["kind"], fname), set()), rng, years)
            if v is not None:
                e["fields"][fname] = v

    reg = Registry()
    given = {str(n) for k in sch.entities for n in sch.entities[k]} | {e["name"] for e in ents.values() if e["name"]}
    for eid, e in ents.items():
        if e["name"]:
            reg.take(e["name"], eid)
    for n in sorted(given - {e["name"] for e in ents.values()}):
        reg.take(n, f"input:{n}")
    namer = Namer(seed, SimpleNamespace(name=f"world:{dataset}", raw={"names": sorted(given), "pools": pools}))
    for eid, e in ents.items():           # short forms of user-given names first
        a = initials(e["name"]) if e["name"] and e["kind"] != mk else None
        if a and reg.free(a):
            reg.take(a, eid)
            e["aliases"].append(a)
    naming = Naming(pools, namer, R("names"), reg)
    for eid, e in ents.items():
        if e["name"] is None:
            e["name"], e["aliases"] = naming.invent(eid, e["kind"], e["fields"])

    # ---- papers: one per study, then papers without studies per question
    studies = solution["studies"]
    results = solution["results"]
    res_by_study: dict[str, list[dict[str, Any]]] = {}
    for r in results:
        res_by_study.setdefault(r["study"], []).append(r)
    reserved = {str(s.get("paper", {}).get("venue")).lower() for s in studies.values() if s.get("paper", {}).get("venue")}
    reserved |= {str(q["about"]["paper"]["venue"]).lower() for q in qs
                 if isinstance((q.get("about") or {}).get("paper"), dict) and "venue" in q["about"]["paper"]}
    venue_pool = [str(v) for v in pools.get("venues") or [] if str(v).lower() not in reserved]
    if not venue_pool:
        vr = R("venues")
        venue_pool = [t.replace("{W}", namer.word()) for t in GENERIC["venues"]]
        vr.shuffle(venue_pool)
    papers: dict[str, dict[str, Any]] = {}
    paper_of: dict[str, str] = {}
    prng = R("papers")

    def new_paper(year: int, venue: str | None) -> str:
        pid = f"P{len(papers) + 1}"
        papers[pid] = {"id": pid, "title": "", "authors": [], "year": int(year),
                       "venue": venue or prng.choice(venue_pool), "studies": [], "cites": [], "questions": []}
        return pid

    order_studies = sorted(studies.values(), key=lambda s: (qids.index(s["question"]) if s["question"] in qids
                                                            else len(qids), int(s["id"][1:]) if s["id"][1:].isdigit()
                                                            else 0, s["id"]))
    for s in order_studies:
        want = s.get("paper") or {}
        if "year" in want and int(want["year"]) != int(s["year"]):
            raise ValueError(f"study {s['id']} must be in a paper of {want['year']} but was made for {s['year']}; "
                             "the solver should give the study the paper's year")
        pid = new_paper(s["year"], str(want["venue"]) if want.get("venue") else None)
        papers[pid]["studies"].append(s["id"])
        paper_of[s["id"]] = pid
    q_papers: dict[str, list[str]] = {}
    for q in qs:
        qid = str(q["id"])
        own = [paper_of[r["study"]] for r in results if qid in r["questions"]]
        own += [paper_of[s["id"]] for s in order_studies if s["question"] == qid]
        q_papers[qid] = list(dict.fromkeys(own))
    for q in qs:
        qid = str(q["id"])
        while len(q_papers[qid]) < _papers_per_question(q, defaults):
            q_papers[qid].append(new_paper(prng.randint(*years), None))
    for qid in qids:
        for pid in q_papers[qid]:
            papers[pid]["questions"].append(qid)

    # ---- authors and titles
    arng = R("authors")
    aut = pools.get("authors") or {}
    surnames = [str(x) for x in aut.get("surnames") or []] or [namer.word() for _ in range(40)]
    letters = [str(x) for x in aut.get("initials") or []] or GENERIC["initials"]
    people: list[str] = []
    while len(people) < min(max(8, 2 * len(papers)), len(surnames) * len(letters)):
        given_n = arng.choice(letters) + "." + ((" " + arng.choice(letters) + ".") if arng.random() < 0.25 else "")
        p = f"{given_n} {arng.choice(surnames)}"
        if p not in people:
            people.append(p)
    topics = [str(t) for t in pools.get("topics") or []] or [dataset.replace("-", " ").replace("_", " ")]
    templates = [str(t) for t in pools.get("titles") or []] or GENERIC["titles"]
    trng = R("titles")
    titles: set[str] = set()
    qtopic = {qid: trng.choice(topics) for qid in qids}      # a question's papers share a topic
    for pid, p in papers.items():
        surn: set[str] = set()
        for person in trng.sample(people, len(people)):
            if len(p["authors"]) >= arng.choice((2, 3, 3, 4, 4, 5, 6)):
                break
            if person.split()[-1] not in surn:
                surn.add(person.split()[-1])
                p["authors"].append(person)
        topic = qtopic[p["questions"][0]] if p["questions"] else trng.choice(topics)
        slots: dict[str, str] = {"topic": re.sub(r"(?<![\w'])([a-z])", lambda m: m.group(1).upper(), topic)}
        if p["studies"]:
            rs = res_by_study.get(p["studies"][0], [])
            if rs:
                slots |= {k: ents[v]["name"] for k, v in rs[0]["about"].items() if v in ents}
                if rs[0]["measure"] in ents:
                    slots[mk] = ents[rs[0]["measure"]]["name"]
        else:
            about = qby[p["questions"][0]].get("about") or {} if p["questions"] else {}
            for k, v in about.items():
                if isinstance(v, (str, int, float)) and k in sch.kinds:
                    slots[k] = ents[str(v)]["name"] if str(v) in ents else str(v)
        if sch.result_about and sch.result_about[0] in slots:
            slots["subject"] = slots[sch.result_about[0]]
        if mk in slots:
            slots["measure"] = slots[mk]
        fits = [t for t in templates if all(s in slots for s in SLOT.findall(t))]
        trng.shuffle(fits)
        title = None
        for t in fits:
            cand = SLOT.sub(lambda m: slots[m.group(1)], t)
            cand = cand[:1].upper() + cand[1:]
            if cand not in titles:
                title = cand
                break
        if title is None:
            title = f"{slots['topic'][:1].upper()}{slots['topic'][1:]}: Report {pid[1:]}"
        titles.add(title)
        p["title"] = title

    # ---- citations
    order = sorted(papers, key=lambda pid: (papers[pid]["year"], int(pid[1:])))
    pos = {pid: i for i, pid in enumerate(order)}
    forced: list[tuple[str, str, str, str]] = []           # citing, cited, result id, question
    forbid: set[frozenset[str]] = set()
    for q in qs:
        ans = q.get("answer") or {}
        if ans.get("op") != "conflict" or "cited" not in ans:
            continue
        qid = str(q["id"])
        pair = conflict_pair(qid, ans, results, paper_of)
        if pair is None:
            raise ValueError(f"{qid}: the conflict's two results are not in two different papers")
        (pa, ra), (pb, rb) = sorted(pair, key=lambda x: pos[x[0]])
        if ans["cited"] is True:
            forced.append((pb, pa, ra, qid))
        else:
            forbid.add(frozenset((pa, pb)))
    lo, hi = (int(x) for x in cit["per_paper"])
    links: list[dict[str, Any]] = []                    # citation facts, in citing-paper order
    for pid in order:
        crng = R(f"cite:{pid}")
        must = [(c, r, qid) for a, c, r, qid in forced if a == pid]
        cands = [c for c in order[:pos[pid]] if frozenset((pid, c)) not in forbid and c not in {m[0] for m in must}]
        k = max(0, min(crng.randint(lo, hi), len(cands) + len(must)) - len(must))
        mine = set(papers[pid]["questions"])
        weights = [SAME_QUESTION_WEIGHT if mine & set(papers[c]["questions"]) else 1.0 for c in cands]
        for c, r, qid in must:
            links.append({"paper": pid, "cites": c, "result": r, "stance": "disagrees", "question": qid})
        for c in sorted(weighted_sample(crng, cands, weights, k), key=lambda c: pos[c]):
            rs = [r["id"] for s in papers[c]["studies"] for r in res_by_study.get(s, [])]
            r = crng.choice(rs) if rs and crng.random() < RESULT_POINTER_SHARE else None
            links.append({"paper": pid, "cites": c, "result": r, "stance": "neutral" if r is None else "agrees",
                          "question": None})
    pointing = [x for x in links if x["result"] is not None]
    target = round(float(cit["disagreeing_share"]) * len(pointing))
    free = [x for x in pointing if x["question"] is None]
    for x in R("stance").sample(free, min(len(free), max(0, target - len(forced)))):
        x["stance"] = "disagrees"

    # ---- facts
    facts: list[dict[str, Any]] = []
    for r in results:
        facts.append({"id": r["id"], "kind": "result", "role": "evidence" if r["questions"] else "background",
                      "questions": list(r["questions"]), "study": r["study"], "about": dict(r["about"]),
                      "measure": r["measure"], "value": r["value"], "spread": r["spread"], "unit": r["unit"],
                      "without": r.get("without"),
                      **({"decimals": r["decimals"]} if r.get("decimals") is not None else {})})
    n = 0

    def fid() -> str:
        nonlocal n
        n += 1
        return f"F{n}"
    setup_ev: dict[tuple[str, str], list[str]] = {}
    for qid, k, v in flt:
        for r in results:
            if qid in r["questions"] and k in r["about"]:
                for fname in v:
                    lst = setup_ev.setdefault((r["about"][k], fname), [])
                    if qid not in lst:
                        lst.append(qid)
    for eid, e in ents.items():
        if e["kind"] == mk:
            continue
        for fname, v in e["fields"].items():
            if fname not in sch.kinds.get(e["kind"], {}):
                continue
            qq = setup_ev.get((eid, fname), [])
            facts.append({"id": fid(), "kind": "setup", "role": "evidence" if qq else "background", "questions": qq,
                          "entity": eid, "field": fname, "value": v})
    for x in links:
        q = [x["question"]] if x["question"] else []
        facts.append({"id": fid(), "kind": "citation", "role": "evidence" if q else "background", "questions": q,
                      "paper": x["paper"], "cites": x["cites"], "result": x["result"], "stance": x["stance"]})
        if x["cites"] not in papers[x["paper"]]["cites"]:
            papers[x["paper"]]["cites"].append(x["cites"])

    # gold exact values: each answer as recomputed from the results (the solver's full-precision read-back)
    exact = {str(o["question"]): o.get("recomputed") or {} for o in solution.get("questions", [])}
    world = {
        "format": FORMAT, "dataset": dataset, "seed": int(seed),
        "schema": {"kinds": {k: {fn: field_json(f) for fn, f in fs.items()} for k, fs in sch.kinds.items()},
                   "result_about": list(sch.result_about), "measure_kind": mk},
        "entities": ents,
        "papers": papers,
        "studies": {sid: {"id": sid, "paper": paper_of[sid], "year": int(s["year"]), "runs": int(s["runs"]),
                          "question": s["question"]} for sid, s in studies.items()},
        "facts": facts,
        "questions": [{"id": str(q["id"]), "text": q["text"], "about": q["about"], "answer": q["answer"],
                       "evidence_level": bool(q.get("evidence_level", False)),
                       "overclaiming_papers": int(q.get("overclaiming_papers", 0)),
                       "papers": q_papers[str(q["id"])],
                       "decimals": F.answer_decimals(q["answer"]),
                       "exact": exact.get(str(q["id"]), {}),
                       "facts": [f["id"] for f in facts if str(q["id"]) in f["questions"]]} for q in qs],
    }
    errs = formats.validate(world, "world") + rule_errors(world)
    if errs:
        raise ValueError("the world breaks its rules:\n" + "\n".join(errs))
    diff = formats.recheck(world, data)
    if diff:
        raise ValueError("answers no longer hold in the world: " + json.dumps(diff))
    return world


def conflict_pair(qid: str, ans: dict[str, Any], results: list[dict[str, Any]],
                  paper_of: dict[str, str]) -> list[tuple[str, str]] | None:
    """[(paper, result id)] x2: the results of the conflict question with the two given values, from two papers
    (else its first results from two different papers)."""
    mine = [r for r in results if qid in r["questions"]]
    picked: list[dict[str, Any]] = []
    for v in ans.get("values") or []:
        for r in mine:
            if r not in picked and same_number(v.get("value"), r["value"]) and \
                    all(paper_of[r["study"]] != paper_of[p["study"]] for p in picked):
                picked.append(r)
                break
    if len(picked) < 2:
        picked = []
        for r in mine:
            if all(paper_of[r["study"]] != paper_of[p["study"]] for p in picked):
                picked.append(r)
    if len(picked) < 2:
        return None
    return [(paper_of[r["study"]], r["id"]) for r in picked[:2]]


# ------------------------------------------------------------------ checks
def rule_errors(world: dict[str, Any]) -> list[str]:
    """Rules 2-4 of docs/format.md, name clashes, and paper/citation consistency, in plain words."""
    err = []
    seen: dict[str, str] = {}
    for eid, e in world["entities"].items():
        if not e.get("name"):
            err.append(f"{eid} has no name")
            continue
        for n in [e["name"]] + e["aliases"]:
            k = name_key(n)
            if k in seen and seen[k] != eid:
                err.append(f"name {n!r} of {eid} clashes with a name of {seen[k]}")
            seen.setdefault(k, eid)
    papers = world["papers"]
    for sid, s in world["studies"].items():
        p = papers.get(s["paper"])
        if p is None or sid not in p["studies"]:
            err.append(f"{sid} is not listed in its paper {s['paper']}")
        elif p["year"] != s["year"]:
            err.append(f"{sid} is from {s['year']} but its paper {p['id']} from {p['year']}")
    for pid, p in papers.items():
        qs = [world["studies"][s]["question"] for s in p["studies"] if world["studies"][s]["question"]]
        if len(qs) != len(set(qs)):
            err.append(f"{pid} holds two studies of one question")
        for c in p["cites"]:
            if c not in papers or papers[c]["year"] > p["year"] or c == pid:
                err.append(f"{pid} ({p['year']}) cites {c}, which is not an earlier or same-year paper")
    for f in world["facts"]:
        if f["kind"] == "citation" and f["cites"] not in papers[f["paper"]]["cites"]:
            err.append(f"{f['id']}: {f['paper']} cites {f['cites']} but does not list it")
    return err


def build_file(input_path: str | Path, solution_path: str | Path, out_path: str | Path) -> Path:
    """Read the input file and solution.json, write world.json (out_path is the file, or a folder for it)."""
    data = read_yaml(Path(input_path).read_text(encoding="utf-8"))
    solution = json.loads(Path(solution_path).read_text(encoding="utf-8"))
    world = build(solution, data, int(data["seed"]))
    out = Path(out_path)
    if out.suffix != ".json":
        out = out / "world.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(world, indent=1, ensure_ascii=False), encoding="utf-8")
    return out


__all__ = ["build", "build_file", "rule_errors", "name_key", "initials", "load_pools"]
