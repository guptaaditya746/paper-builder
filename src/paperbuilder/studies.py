"""Study setup facts and titles that fit the studies (world step, after distractors and background).

add(world, data, seed) returns a new world with:
  1 titles   a paper whose title names a setting or measure none of its results use gets a new title from its
             results (a paper can get its first study in the distractor step, after its title was made from a
             question's setting: P8 of the first real build was titled "under the read-heavy trace" while its only
             result was on the Grozos trace).
  2 facts    one fact of kind "study" per study: where it ran (every workload and condition of its results),
             how often (runs), when (year) and what kind of study it is (lab, simulation or deployment). The plan
             places it in the paper's experimental setup, so the writer states the setup instead of inventing it,
             and the checks know the paper's setup.

Study kinds come from defaults.study_kinds (shares); STUDY_KINDS is the default. Same world, input and seed give
the same result. See docs/studies.md.
"""
from __future__ import annotations

import copy
import random
import re
from typing import Any

from paperbuilder import formats
from paperbuilder.text import norm

STUDY_KINDS = {"lab": 0.7, "simulation": 0.2, "deployment": 0.1}
KIND_WORDS = {           # how the plan words each kind for the writer
    "lab": "a lab experiment on a test system, not a production deployment",
    "simulation": "a simulation, not a run on a real system",
    "deployment": "a deployment in a production system",
}
KIND_RX = {              # words that say which kind a study is (checks); first match wins per word
    "lab": r"lab(?:oratory)?\b|testbeds?|test beds?|test (?:system|machine|cluster|server|environment)s?|"
           r"controlled (?:experiment|setting|environment)s?|offline (?:experiment|evaluation)s?",
    "simulation": r"simulat\w*",
    "deployment": r"deploy\w*|production|in the field|live (?:traffic|system|service)s?|real users",
}
SLOT = re.compile(r"\{([^{}]+)\}")


def kinds_in(text: str) -> dict[str, list[str]]:
    """Study kinds the text's words name: kind -> the words found. "not a production deployment" and
    "without deploying" name no kind (a negated kind word is skipped)."""
    out: dict[str, list[str]] = {}
    t = norm(text)
    for kind, rx in KIND_RX.items():
        for m in re.finditer(rf"\b(?:{rx})", t, re.I):
            before = t[max(0, m.start() - 48):m.start()]
            if re.search(r"\b(?:not|no|never|nor|without|instead of|rather than|rather than in)\s+(?:\w+\s+){0,2}$",
                         before, re.I):
                continue
            out.setdefault(kind, []).append(m.group())
    return out


def setting_kinds(world: dict[str, Any]) -> list[str]:
    """Result kinds that make up a study's setting: every result_about kind except the first (the subject)."""
    return list(world["schema"].get("result_about", []))[1:]


def setup_of(world: dict[str, Any], sid: str) -> dict[str, list[str]]:
    """kind -> entity ids the study's results ran on, in first-use order."""
    kinds = setting_kinds(world)
    out: dict[str, list[str]] = {k: [] for k in kinds}
    for f in world["facts"]:
        if f["kind"] == "result" and f.get("study") == sid:
            for k in kinds:
                v = f["about"].get(k)
                if v is not None and v not in out[k]:
                    out[k].append(v)
    return {k: v for k, v in out.items() if v}


def add(world: dict[str, Any], data: dict[str, Any], seed: int) -> dict[str, Any]:
    w = copy.deepcopy(world)
    dataset = str(data["dataset"])
    shares = dict((data.get("defaults") or {}).get("study_kinds") or STUDY_KINDS)
    kinds = [k for k in KIND_WORDS if shares.get(k, 0) > 0]
    kind_of: dict[str, str] = {}
    for sid in w["studies"]:
        if setup_of(w, sid):
            rng = random.Random(f"{seed}:{dataset}:study-kind:{sid}")
            kind_of[sid] = rng.choices(kinds, weights=[shares[k] for k in kinds])[0]
    _retitle(w, data, seed, kind_of)
    n = max([int(f["id"][1:]) for f in w["facts"] if re.fullmatch(r"F\d+", f["id"])] or [0])
    for sid, st in w["studies"].items():
        setting = setup_of(w, sid)
        if not setting:
            continue
        kind = kind_of[sid]
        n += 1
        w["facts"].append({"id": f"F{n}", "kind": "study", "role": "background", "questions": [], "study": sid,
                           "paper": st["paper"], "setting": setting, "runs": st["runs"], "year": st["year"],
                           "study_kind": kind})
    errs = formats.validate(w, "world")
    if errs:
        raise AssertionError(f"studies broke the world: {errs[:5]}")
    return w


# ------------------------------------------------------------------ titles
def _used(world: dict[str, Any], pid: str) -> set[str]:
    sids = set(world["papers"][pid]["studies"])
    out: set[str] = set()
    for f in world["facts"]:
        if f["kind"] == "result" and f.get("study") in sids:
            out |= {str(v) for v in f["about"].values()} | {str(f["measure"])}
    return out


def _named(world: dict[str, Any], title: str) -> set[str]:
    """Entities of result kinds (and measures) whose name or alias the title holds, whole words, case-blind."""
    kinds = set(world["schema"].get("result_about", [])) | {world["schema"]["measure_kind"]}
    t = norm(title).lower()
    out = set()
    for eid, e in world["entities"].items():
        if e["kind"] in kinds and any(n and re.search(rf"(?<!\w){re.escape(norm(n).lower())}(?!\w)", t)
                                      for n in [e["name"], *e.get("aliases", [])]):
            out.add(eid)
    return out


def _fits(w: dict[str, Any], title: str, used: set[str], kinds: set[str]) -> bool:
    """The title names no setting or measure the paper's results do not use, and no study kind its studies are
    not (a paper without studies: no study kind at all)."""
    return _named(w, title) <= used and set(kinds_in(title)) <= kinds


def _retitle(w: dict[str, Any], data: dict[str, Any], seed: int, kind_of: dict[str, str]) -> None:
    from paperbuilder.worldstep import GENERIC, load_pools     # late: worldstep imports much of the package
    base = data["schema"].get("base") if isinstance(data["schema"], dict) else data["schema"]
    pools = load_pools(base)
    dataset = str(data["dataset"])
    topics = [str(t) for t in pools.get("topics") or []] or [dataset.replace("-", " ").replace("_", " ")]
    templates = [str(t) for t in pools.get("titles") or []] or GENERIC["titles"]
    trng = random.Random(f"{seed}:{dataset}:titles")
    qtopic = {str(q["id"]): trng.choice(topics) for q in data["questions"]}   # as worldstep drew them
    taken = {p["title"] for p in w["papers"].values()}
    ents = w["entities"]
    sch = w["schema"]
    for pid, p in w["papers"].items():
        used = _used(w, pid)
        kinds = {kind_of[s] for s in p["studies"] if s in kind_of}
        if (not used and not kinds_in(p["title"])) or _fits(w, p["title"], used, kinds):
            continue
        rs = [f for f in w["facts"] if f["kind"] == "result" and f.get("study") in p["studies"]]
        topic = qtopic[p["questions"][0]] if p["questions"] else topics[0]
        slots = {"topic": re.sub(r"(?<![\w'])([a-z])", lambda m: m.group(1).upper(), topic)}
        if rs:
            r = rs[0]
            slots |= {k: ents[v]["name"] for k, v in r["about"].items() if v in ents}
            slots[sch["measure_kind"]] = slots["measure"] = ents[r["measure"]]["name"]
        if sch.get("result_about") and sch["result_about"][0] in slots:
            slots["subject"] = slots[sch["result_about"][0]]
        fits = [t for t in templates if all(s in slots for s in SLOT.findall(t))]
        random.Random(f"{seed}:{dataset}:retitle:{pid}").shuffle(fits)
        old = p["title"]
        for t in fits:
            cand = SLOT.sub(lambda m: slots[m.group(1)], t)
            cand = cand[:1].upper() + cand[1:]
            if cand not in taken and _fits(w, cand, used or _named(w, cand), kinds):
                p["title"] = cand
                break
        else:
            p["title"] = f"{slots['subject'] if 'subject' in slots else slots['topic']}: Report {pid[1:]}"
        taken.discard(old)
        taken.add(p["title"])
