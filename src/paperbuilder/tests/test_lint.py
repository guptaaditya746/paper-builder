"""Lint: the worked example passes; hand-made bad inputs are caught with a clear message and a fix."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from paperbuilder import cli, lint
from paperbuilder.schema import read_yaml

EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "caching-demo.yaml"
GOOD = read_yaml(EXAMPLE.read_text(encoding="utf-8"))


def q(d, qid):
    return next(x for x in d["questions"] if x["id"] == qid)


def errors(d) -> list[lint.Problem]:
    return [p for p in lint.lint(d) if p.level == "error"]


def test_example_passes():
    assert [p for p in lint.lint(copy.deepcopy(GOOD)) if p.level != "note"] == []


def test_answer_numbers_are_read_as_half_a_unit():
    notes = {p.where: p.message for p in lint.lint(copy.deepcopy(GOOD)) if p.level == "note"}
    assert notes["questions › q1 › answer › pooled_change › value"].startswith(
        "-18 is read as -18 ± 0.5 (from -18.5 to -17.5): papers report it with 0 decimals")
    d = read_yaml(EXAMPLE.read_text().replace("value: -18,", "value: -18.50,"))
    notes = {p.where: p.message for p in lint.lint(d) if p.level == "note"}
    assert notes["questions › q1 › answer › pooled_change › value"].startswith("-18.50 is read as -18.50 ± 0.005")


def test_cli_exit_codes(tmp_path, capsys):
    assert cli.main(["lint", str(EXAMPLE)]) == 0
    bad = tmp_path / "bad.yaml"
    bad.write_text(EXAMPLE.read_text().replace("op: best", "op: bestt"))
    assert cli.main(["lint", str(bad)]) == 1
    assert 'Did you mean "best"?' in capsys.readouterr().out


def _set(path, value):
    def f(d):
        *head, last = path
        for k in head:
            d = q(d, k) if isinstance(k, str) and k.startswith("q") and isinstance(d, dict) and "questions" in d \
                else d[k]
        d[last] = value
    return f


def _del(path):
    def f(d):
        *head, last = path
        for k in head:
            d = q(d, k) if isinstance(k, str) and k.startswith("q") and "questions" in d else d[k]
        del d[last]
    return f


# (name, change to the good example, where the error is, words the message must contain)
BAD = [
    ("typo in a name", _set(("q1", "answer", "against"), {"approach": "LRUU"}),
     "q1 › answer › against › approach", 'Did you mean "LRU"?'),
    ("typo in a kind", _set(("q2", "about"), {"workloads": "read-heavy trace", "measure": "throughput"}),
     "q2 › about › workloads", 'Did you mean "workload"?'),
    ("typo in a field", _set(("q3", "about"), {"study": {"yaer": 2019}, "measure": "energy per request"}),
     "q3 › about › study", 'no field "yaer". Did you mean "year"?'),
    ("unknown op", _set(("q2", "answer", "op"), "bestt"), "q2 › answer › op", 'Did you mean "best"?'),
    ("missing answer key", _del(("q1", "answer", "pooled_change")), "q1 › answer", 'needs "pooled_change"'),
    ("direction disagrees with studies", _set(("q1", "answer", "direction"), "improves"),
     "q1 › answer › direction", 'the studies give "mixed"'),
    ("more studies than papers", _set(("q1", "answer", "studies"), {"improves": 5, "no_effect": 1}),
     "q1 › answer › studies", "do not fit in 4 papers"),
    ("compare changes nothing", _set(("q1", "answer", "against"), {"approach": "AdaptiveCache"}),
     "q1 › answer › against › approach", "nothing differs"),
    ("compare changes the measure", _set(("q1", "answer", "against"), {"measure": "throughput"}),
     "q1 › answer › against › measure", "cannot change"),
    ("bare list in about", _set(("q1", "about"), {"approach": ["AdaptiveCache", "LRU"], "measure": "p99 latency"}),
     "q1 › about › approach", "{all: [...]}"),
    ("difficulty does not add up", _set(("defaults", "difficulty"), {"explicit": 0.5, "paraphrased": 0.2,
                                                                     "distributed": 0.2, "complex": 0.2}),
     "defaults › difficulty", "add up to 1.1"),
    ("unknown base schema", _set(("schema", "base"), "sytems"), "schema › base", 'Did you mean "systems"?'),
    ("value outside a field range", _set(("entities", "workload"), [{"name": "read-heavy trace", "read_share": 1.4}]),
     "entities › workload › read-heavy trace", "outside its range 0–1"),
    ("name of the wrong kind", _set(("q2", "answer", "item"), "read-heavy trace"),
     "q2 › answer › item", "is a workload, not an approach"),
    ("evidence level on a single study", _set(("q1", "answer", "studies"), {"improves": 1}),
     "q1 › evidence_level", "cannot be evidence-level"),
    ("overclaiming on absent", _set(("q3", "overclaiming_papers"), 1),
     "q3 › overclaiming_papers", "only with compare and best"),
    ("measure without direction", _set(("entities", "measure"), [{"name": "tail latency", "unit": "ms"}]),
     "entities › measure › tail latency", "a measure needs better"),
    ("dataset-wide setting in a question", _set(("q2", "years"), [2015, 2020]), "q2", "move it to defaults › years"),
    ("duplicate id", _set(("q2", "id"), "q1"), "questions › q1", 'the id "q1" is used twice'),
    ("study and paper years differ", _set(("q3", "about"), {"study": {"year": 2019}, "paper": {"year": 2020},
                                                            "measure": "energy per request"}),
     "q3 › about", "study year 2019 and paper year 2020 cannot both hold"),
]


@pytest.mark.parametrize("name,change,where,words", BAD, ids=[b[0] for b in BAD])
def test_bad_input_is_caught(name, change, where, words):
    d = copy.deepcopy(GOOD)
    change(d)
    errs = errors(d)
    hits = [e for e in errs if e.where.endswith(where) and words in str(e)]
    assert hits, f"{name}: expected an error at {where!r} with {words!r}; got:\n" + "\n".join(map(str, errs))


def test_same_question_two_answers():
    d = copy.deepcopy(GOOD)
    twin = copy.deepcopy(q(d, "q2"))
    twin["id"] = "q2b"
    twin["answer"]["item"] = "LRU"
    d["questions"].append(twin)
    assert any("asks the same as q2" in str(e) for e in errors(d))


def test_yaml_problems_are_plain():
    text = EXAMPLE.read_text()
    [p] = lint.lint_text(text.replace("seed: 7", "seed: 7\nseed: 8"))
    assert "appears twice" in p.message
    [p] = lint.lint_text("dataset: x\n  questions: [")
    assert "not valid YAML" in p.message


def test_new_name_is_a_warning_not_an_error():
    d = copy.deepcopy(GOOD)
    q(d, "q2")["answer"]["item"] = "ClockPro"
    ps = lint.lint(d)
    assert not [p for p in ps if p.level == "error"]
    assert any('"ClockPro" is a new approach' in p.message for p in ps)


def test_no_measure_kind_is_one_plain_error():
    """A schema whose result.measure is not a kind gets that error once, not "must name one None" per question."""
    d = copy.deepcopy(GOOD)
    d["schema"] = {"kinds": {"approach": {"fields": {}}, "workload": {"fields": {}}},
                   "result": {"about": ["approach", "workload"], "measure": "metric"}}
    d["entities"].pop("measure")
    errs = errors(d)
    assert any(e.where.endswith("schema › result › measure") for e in errs)
    assert not [e for e in errs if "None" in str(e)]


def test_range_from_scientific_notation():
    d = copy.deepcopy(GOOD)
    d["entities"]["workload"] = [{"name": "read-heavy trace", "requests": 50}]
    assert any("outside its range 100000–1e+07" in str(e) for e in errors(d))


def test_name_pool_files_are_not_ready_made_schemas():
    from paperbuilder.schema import bases
    assert "systems" in bases() and not any(b.endswith(".names") for b in bases())
