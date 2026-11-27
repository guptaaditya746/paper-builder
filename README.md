# paper-builder

**[paper-builder at a glance](docs/overview.md)**: the pipeline, why it is built this way, and the commands.

Build synthetic computer-science papers from questions and their answers.

You write the questions and their answers in one input file. The tool will build a set of invented research papers in which exactly that evidence exists, at known places, and report how well it worked.

Status: all commands work: `lint`, `solve`, `estimate`, `build`, `reverify`, `variant`, `export` and `realism` (see the [overview](docs/overview.md)). The first real builds used Haiku through an OpenAI-compatible gateway; `config.example.yaml` shows how to set the models, including the Anthropic API with a key.

## Install

Needs Python 3.13+ and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
```

## Quickstart

1. Copy the worked example: `cp examples/caching-demo.yaml my-dataset.yaml`
2. Edit the questions and answers.
3. Check the file: `uv run paperbuilder lint my-dataset.yaml`

Lint explains each problem in plain words, says where it is, and suggests a fix:

```
error: questions › q1 › answer › against › approach: "LRUU" is not a known approach. Did you mean "LRU"?
    fix: write "LRU", or add "LRUU" under entities.approach if it is a new approach
```

**Errors** stop the build. **Warnings** do not; for example, a warning tells you about a new name the build will invent details for.

## The input file, in four parts

The full example is `examples/caching-demo.yaml`.

**1. `schema`: what exists in your world.**
- Start from a ready-made schema (`base: systems`; also `algorithms`, `security`, `softeng`, `hci`, each with an example in `examples/cs-<base>.yaml`), then add your own kinds and fields.
- A *kind* is a type of thing, such as approach, workload or measure. Its *fields* are its details, each with a type: text, number, count, fraction, year, a list of choices, or another kind.
- `result` says what one reported number is about, e.g. one approach on one workload under one condition, on one measure.
- `study` (one evaluation in one paper) and `paper` are always there.

**2. `entities`: things you name yourself.** For example `approach: [AdaptiveCache, LRU]`. Anything you don't name is invented. A measure needs a `unit` and `better: lower` or `better: higher`.

**3. `defaults`:** papers per question, difficulty mix, distractors (true facts that look close to the answer), and years. A question can override `papers_per_question`, `difficulty` and `distractors_per_question`.

**4. `questions`:** each has
- `id`: a short name of your choice, unique;
- `text`: the question, written out;
- `about`: what it is about, e.g. `{approach: AdaptiveCache, measure: p99 latency}`;
- `answer`: the answer, starting with an op.

Numbers in answers are read at the precision you write: `-18` means −18 ± 0.5, `-18.50` means −18.50 ± 0.005. Papers report them that way.

The **op** fixes the answer's shape. The built-in ops are compare, best, lookup, trend, list, count, conflict and absent. `docs/ops.md` gives each op's answer shape and a worked example.

In `about`, a kind takes:
- a name: `approach: LRU`;
- field values: `study: {year: 2019}`;
- several names, saying how they combine: `{all: [A, B]}` or `{any: [A, B]}`.

## Example output

[`examples/sample-output/`](examples/sample-output/) holds part of one real build of the caching demo (10 papers, Haiku as writer, verifier and reader):
- the input;
- the questions with their gold answers;
- `report.html`;
- one plan;
- three papers, each as the final text and with its planted spans marked.

That build's main numbers, each with its exact 95% interval:

| Measure | Result |
|---|---|
| Fact recall (planted facts the verifier confirms) | 74/79 = 94% [86, 98] |
| Author claims verified | 6/6 |
| Writer precision (planted spans / all statements the blind reader found) | 83/94 = 88% [80, 94] |
| Contradictions | 0 of 56 judged claims [0, 6.4] |

The one planted overclaim is listed as intended, not as an error.

A 6-page version of the same papers (`pages: 6`, free prose around the same planted facts) is in [examples/sample-output/6-pages/](examples/sample-output/6-pages/). Its main numbers:

- Fact recall: 74/79.
- Words per paper: 5,150 to 5,700.
- Additions found by the blind reader: 1,607, unlabelled.
- Contradictions: 0.
- Real cost: $1.55 in total. That is $1.46 for the build and $0.08 to write P3 again.

## Ready-made schemas

| Name | For |
|---|---|
| systems | caches, storage, servers: latency, throughput, energy |
| algorithms | algorithms on input families and sizes: running time, approximation ratio, memory |
| security | defenses, datasets, threat models: detection rate, false positives, attack success |
| softeng | tools, benchmarks, languages: bugs found, precision, coverage |
| hci | techniques, tasks, participant groups: completion time, error rate, SUS |

## Docs

- `docs/overview.md`: the whole tool on one page, with diagrams
- `docs/ops.md`: the answer types, with examples
- `docs/length.md`: paper length in pages, section word budgets from 250 real CS papers
- `docs/studies.md`, `docs/verifyspans.md`, `docs/contradictions.md`: how claims are checked
- `docs/variants.md`, `docs/export-thesis-seed.md`, `docs/realism.md`: variants, export, realism
- `docs/origin.md`: code copied from paper-factory and thesis-scorer
