# Export to the thesis benchmark (thesis-seed)

```
uv run paperbuilder export runs/caching-demo --to thesis-seed --out <data-dir> [--domain pb_caching_demo]
```

This writes a finished build in the data format of the thesis benchmark (thesis-research-agent `data/`), as a
"paperfactory" domain. That is the format of `data/seed/bench_llm`, `bench_law`, and so on. evqa and thesis-scorer read
it without any change on their side.

`<data-dir>` stands in for the thesis repo's `data/` folder. The export writes two folders:

| Path | What | Read by (thesis repo) |
|---|---|---|
| `seed/<domain>/seed.ttl` | entities and fact rows in RDF | webapp (a domain is listed by this file), datahash |
| `seed/<domain>/paperfactory.json` | manifest: per paper, its title, every span with its verdict, every number with its span | `evqa/seed/pfview.py` (Workbench paper pane, L0) |
| `seed/<domain>/entities.json` | id → {kind, label, alt, attrs}. World entities, plus studies and papers | pfbench, `scoring.pf_gold_file` → scorer `entities` |
| `seed/<domain>/facts.jsonl` | one row per number per paper, and one per placed citation or author claim | pfbench, `evqa/shortcut.py`, scorer `distractors.py` |
| `seed/<domain>/vocab.json` | number labels per kind, relation words | pfbench |
| `seed/<domain>/numspans.json` | span coverage report (no code reads it) | people |
| `seed/<domain>/gold/<qid>.json` | one gold question per world question | `scoring.gold_file` → scorer `GoldFile` |
| `seed/<domain>/papers/<pid>/` | `paper.md` and `checked.json` (the check step's record without the text) | people |
| `dataset/<domain>/<pid>/paper.md` | the paper a QA system reads | `evqa/corpus.py`, datahash |
| `dataset/<domain>/questions/test.jsonl` | qid, question, intent card, type, answerable | `evqa/corpus.py`, `scoring.asked` |

Only papers with `status: ok` are exported. Failed papers are listed in `paperfactory.json` under `failed_papers`.
The export refuses to overwrite a domain folder that it did not write.

## How each paperbuilder idea maps

- **Papers.** The checked paper's `text` becomes `paper.md` without changes, so every offset in the run stays valid.
- **Facts with spans.** Every entry in a checked paper's `numbers` becomes one row in `facts.jsonl`, with the row id
  `<paper>:<fact>:<field>` and its exact span. The value is the digits the paper prints, with the world's sign
  (papers may drop the sign, as in "18% lower"). A fraction printed as a percent (0.9 as "90") is kept as "90" with
  unit "%". Rows by fact kind:
  - result → `what: effect`, with subject = the study, relation `reports`, object = the first `about` entity, and
    `stat` = value or spread. The full setting goes in extra fields: `measure`, `about`, `without`.
  - setup → `what: attr` on the entity.
  - study runs or year → `what: attr` on the study.
  - comparison → `what: effect` with `stat: change`.
  - citation → `what: relation`, with relation `cites_<stance>` from paper to paper and `conflict: true` when the
    stance is disagrees.
  - author claim → `what: relation`, with relation `claims_<op>`.

  Each row also carries `fact` (the world id) and `role`. `role` is claim for evidence, decoy for a distractor, and
  background otherwise.
- **numspans.json.** The check step records every position by code, so no number has an unknown position. The file
  gives the coverage, plus `no_span`: world number facts that no exported paper prints.
- **Entities.** World entities keep their ids, names (`label`) and aliases (`alt`). Studies have no names in
  paperbuilder, so each study becomes the entity "the <year> study in paper <pid>". Papers become entities of kind
  `paper`, so that citation rows name entities.
- **Questions and gold.** Each world question becomes `Q-<prefix>-NN`, in pfbench's gold shape. The original
  question id, `about`, answer, `decimals`, `exact`, papers and facts are kept under `gold.paperbuilder`.

| op | seed type | gold rows |
|---|---|---|
| lookup | lookup | the matching result's value row, plus a spread row when the answer has a spread |
| best | best | one row per candidate result, with `cells.candidate`. `winner` and `margin_over_second` are in `answer` |
| trend | trend | one row per point, with `cells.year`. `direction`, `from` and `to` are in `answer` |
| list | list | `answer.entities` (scored by names), each with its papers |
| conflict | conflict | the two disagreeing results, each with its papers |
| compare | effect | a derived pooled-change row, plus one row per non-zero study count |
| count | lookup | one derived row holding `n` |
| absent | absent | none: `status: not_reported`, with a `why` |

A number that several papers print with the same value is one gold row with all those papers. Different values give
one row per value, as in pfbench.

**Written precision.** A row for a printed fact holds the value as the paper prints it ("12.40" keeps its zero). A
row for a derived number (pooled change, best margin, count) has no paper span. Its id is `<question>:<path>`. Its
`value` is the exact recomputed value. It also keeps `written` (the input's value), `decimals` and `interval` (± half
a unit of the last written decimal).

## What the seed format cannot express

1. **Result settings.** A pfbench effect row is keyed by (subject, relation, object, stat). A paperbuilder result
   also has a workload, a condition, a measure and an ablation (`without`). These are kept as extra fields that
   pfbench ignores. So **do not run `evqa seed pfbench <domain>` without `--dry-run`** on an export. pfbench would
   merge results that differ only in their setting, and it would replace this gold with its own questions. The dry
   run only shows that the files load.
2. **Answers that are not numbers in a paper.** The scorer has no type for compare or count, and it does not score:
   the compare direction, the study counts said in words ("no study worsens"; zero counts get no row), the best
   winner and margin, or the trend direction. These are kept in `answer`, but no score reads them.
3. **The gold interval.** The scorer judges a number at the precision the answer prints, against the gold value.
   Derived rows therefore hold the exact value. For example, an answer of "-18%" or "-18.4%" is right against
   -18.436. An answer that prints more decimals than the input is judged more strictly than paperbuilder's
   interval. For example, "-17.6%" is inside [-18.5, -17.5] but is judged wrong. The scorer has no field for an
   interval.
4. **Study names.** Studies have no names in paperbuilder. A question about "the 2019 study" has no subject in its
   slots, so the scorer does not check which study a claim names.
5. **Distractors.** Distractor facts are exported with role `decoy` (rows and spans) and keep `near_miss_of` and
   `differs_in` in the world. But no near_miss or out_of_scope gold question is made, because paperbuilder has no
   such questions. The scorer's `distractors.pairs` reads relation rows only, so result distractors are not counted.
6. **Verdicts and reader checks.** Verify-step verdicts are kept per span (`paperfactory.json`, `verdict`). Spans
   that failed or are unclear are still exported. Readclaims, contradictions and `report.json` are not exported.
7. **Plugin ops.** An op that has no mapper is left out and listed in `paperfactory.json` `skipped_questions`.
8. **Briefs and the other report files.** There are no `idea_sparse.md` or `experimental_log.md`, so the Workbench
   shows `has_brief: false`. `shortcut.json`, `readback.json` and the `realism_*` files are made by other thesis
   tools, not by this export. Every question has the split `test`.
9. **Units.** Units are field words ("ms", "req/s", "n", "runs"), not the IRIs in evqa's `units.json`. That matches
   paperfactory domains, where the scorer compares bare numbers.

## Checking an export with evqa and the scorer (no model calls)

evqa reads a fixed `data/` folder. Its documented override is `evqa.shortcut.use_data(<data-dir>)`; the shortcut
command's `--data` option calls it. Run these from the thesis repo's venv:

```python
from evqa import shortcut; shortcut.use_data(Path("<data-dir>"))
from evqa import cli, corpus, scoring
from evqa.seed import pfbench, pfview
cli.main(["gold-export", "<domain>", "--out", "gold.json"])   # builds and validates the scorer's GoldFile
cli.main(["seed", "pfbench", "<domain>", "--dry-run"])        # facts.jsonl, entities.json, vocab.json load
pfview.papers("<domain>"); corpus.questions("<domain>")
```

The scorer loads the result with `thesis_scorer.gold.Gold.load("gold.json")`, and `thesis_scorer.text.score_question`
scores a hand-written claim with no model. `thesis-scorer score gold.json answers.jsonl` without `--text` fails with
`KeyError: 'totals'` on every paperfactory gold file, including the thesis repo's own `bench_llm`. For these files only
`--text` applies, and it calls models.

`src/paperbuilder/tests/test_export_thesis_seed.py` checks the format's contract in code. When the thesis repo's
venv is present (`THESIS_REPO`), it also loads an export with evqa itself.
