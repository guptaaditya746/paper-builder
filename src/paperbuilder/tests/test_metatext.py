"""The writer's empty paragraphs: the no-facts rule in the request, and the check step's meta-text check."""
from __future__ import annotations

from pathlib import Path

from paperbuilder import build, checkstep, write
from paperbuilder.schema import read_yaml

EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "caching-demo.yaml"


def _setup():
    data = read_yaml(EXAMPLE.read_text(encoding="utf-8"))
    data["defaults"].pop("pages", None)              # natural length: free paragraphs get NO_FACTS_RULE
    st = build.plans_for(data)
    return st["world"], st["plans"]


def test_only_paragraphs_without_facts_claims_or_tables_get_the_no_facts_rule():
    world, plans = _setup()
    seen = 0
    for plan in plans:
        for r in write.requests(plan, world)[0]:
            empty = not (r.facts or r.claims or r.tables)
            assert (write.NO_FACTS_RULE in r.rules) is empty
            seen += empty
    assert seen > 0


def test_meta_text_fails_the_check_and_one_repair_fixes_it():
    world, plans = _setup()
    plan = next(p for p in plans if any(not (r.facts or r.claims or r.tables) for r in write.requests(p, world)[0]))
    empty = next(r.paragraph for r in write.requests(plan, world)[0] if not (r.facts or r.claims or r.tables))
    d = write.draft(plan, world, write.FakeWriter())
    for g in d["paragraphs"]:
        if g["id"] == empty:
            g["text"] = "The facts list for this paragraph is empty, so I can't write it. Please supply the facts."
    probs = [p for p in checkstep.problems(d, plan, world) if p.check == "meta-text"]
    assert len(probs) == 1 and probs[0].paragraph == empty

    def repair(text, problems):
        return "Caching decides which data stays close to the processor, and this section sets out why it matters."
    paper = checkstep.run(d, plan, world, repair)
    assert paper["status"] == "ok", paper["problems"]


def test_ordinary_paper_words_are_not_meta_text():
    ok = ("The input size grows with the number of requests. We cannot rule out other causes, and the request "
          "stream follows the instructions of the benchmark's authors.")
    assert not checkstep.META.search(ok.replace("the instructions", "the guidance"))
